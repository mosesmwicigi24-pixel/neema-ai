"""Open staff chats with two or more paid Hub orders on one verified phone."""
import asyncio
import json
import logging
from collections import defaultdict

from sqlalchemy import func, or_, select

from app.models.conversation import Conversation, ConvStatus, InterceptMode
from app.models.message import Message
from app.models.person import Identifier, Identity
from app.services import payment_picker, purchase_history


log = logging.getLogger(__name__)
_LOOKUPS = asyncio.Semaphore(4)
_BATCH = 24
_TIMEOUT = 8


def needs_staff():
    """Opening a chat is separate from dealing with its last customer message."""
    last_reply = select(func.max(Message.created_at)).where(
        Message.conversation_id == Conversation.id, Message.direction == "outbound",
        or_(Message.sender == "human_agent", Message.agent_id.is_not(None)),
        or_(Message.media_type.is_(None), Message.media_type != "note"),
    ).correlate(Conversation).scalar_subquery()
    inbound = select(Message.id).where(
        Message.conversation_id == Conversation.id, Message.direction == "inbound", Message.sender == "user",
        or_(last_reply.is_(None), Message.created_at > last_reply),
    ).correlate(Conversation).exists()
    return (Conversation.status == ConvStatus.open, Conversation.intercept_mode == InterceptMode.human, inbound)


async def _phones(db, rows):
    people = {r.person_id for r in rows if r.person_id}
    by_person = defaultdict(set)
    if people:
        identifiers = select(Identifier.person_id, Identifier.value).where(
            Identifier.person_id.in_(people), Identifier.type == "phone", func.lower(Identifier.confidence) == "deterministic",
        )
        identities = select(Identity.person_id, Identity.external_id).where(
            Identity.person_id.in_(people), Identity.channel == "whatsapp", func.lower(Identity.confidence) == "deterministic",
        )
        for person, value in await db.execute(identifiers.union_all(identities)):
            if number := purchase_history.phone_key(value, proven=True):
                by_person[person].add(number)
    result = {}
    for row in rows:
        numbers = set(by_person[row.person_id])
        if row.channel == "whatsapp" and (number := purchase_history.phone_key(row.wa_id, proven=True)):
            numbers.add(number)
        result[row.id] = numbers
    return result


async def _lookup(number, redis, key):
    try:
        async with _LOOKUPS:
            customer, history, truncated, shared = await payment_picker._phone_history(number, allow_masked_echo=True)
    except (payment_picker.LookupUnavailable, payment_picker.LookupForbidden):
        result = {"orders": [], "incomplete": True, "truncated": False}
    else:
        orders = [{"id": o["id"], "order_number": o["order_number"], "created_at": o.get("created_at"),
                   "total": purchase_history._f(o.get("total_amount")), "currency_code": o.get("currency_code"), "kind": "paid"}
                  for o in history.values() if not shared and (customer or o.get("customer_id") is None)
                  and purchase_history.kind_of(o) == "paid"]
        result = {"orders": orders, "incomplete": truncated and len(orders) < 2, "truncated": truncated}
    if redis is not None:
        try:
            ttl = purchase_history.UNAVAILABLE_TTL_S if result["incomplete"] else purchase_history.TTL_S
            await redis.set(key, json.dumps(result, default=str), ex=ttl)
        except Exception:
            log.warning("Could not cache Hub repeat history", exc_info=True)
    return result


async def _history(numbers, redis):
    keys = {number: "inbox:repeat:v1:" + payment_picker.fingerprint(number) for number in sorted(numbers)}
    results = {}
    if redis is not None and keys:
        try:
            for number, value in zip(keys, await redis.mget(list(keys.values())), strict=True):
                if value:
                    cached = json.loads(value)
                    if isinstance(cached, dict) and isinstance(cached.get("orders"), list):
                        results[number] = cached
        except Exception:
            log.warning("Could not read cached Hub repeat history", exc_info=True)
    tasks = {number: asyncio.create_task(_lookup(number, redis, keys[number]))
             for number in [number for number in keys if number not in results][:_BATCH]}
    if tasks:
        try:
            await asyncio.wait(tasks.values(), timeout=_TIMEOUT)
            for number, task in tasks.items():
                if task.done():
                    results[number] = task.result()
        finally:
            for task in tasks.values():
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks.values(), return_exceptions=True)
    return results


async def find(db, redis):
    candidates = select(Conversation.id, Conversation.person_id, Conversation.channel, Conversation.wa_id).where(*needs_staff())
    rows = (await db.execute(candidates)).all()
    phones = await _phones(db, rows)
    numbers = set().union(*phones.values())
    history = await _history(numbers, redis)
    matching_ids = [cid for cid, values in phones.items()
                    if any(len(history.get(number, {}).get("orders", [])) >= 2 for number in values)]
    # Recheck the DB after the Hub calls. A reply or release during the lookup
    # clears the work from this result, even when its purchase evidence is cached.
    current = (await db.execute(candidates.where(Conversation.id.in_(matching_ids)))).all() if matching_ids else []
    current_phones = await _phones(db, current)
    current = [row for row in current if any(len(history.get(number, {}).get("orders", [])) >= 2
                                            for number in current_phones[row.id])]
    incomplete = any(number not in history or history[number]["incomplete"] for number in numbers)
    return [row.id for row in current], len({row.person_id or row.id for row in current}), incomplete


async def purchase_detail(db, redis, conversation):
    phones = await _phones(db, [conversation])
    numbers = phones[conversation.id]
    history = await _history(numbers, redis)
    current = (await db.execute(select(Conversation.id, Conversation.person_id, Conversation.channel, Conversation.wa_id)
                                .where(Conversation.id == conversation.id))).one_or_none()
    verified = (await _phones(db, [current]))[current.id] if current else set()
    matches = [scope for number, scope in history.items() if number in verified and len(scope["orders"]) >= 2]
    if not matches:
        return None
    orders = {o["id"]: o for scope in matches for o in scope["orders"]}
    return {
        "lead_score": None,
        "collected": purchase_history.money(list(orders.values()))["collected"],
        "purchases": [{"hub_id": int(o["id"]), "number": o["order_number"], "at": o["created_at"],
                       "amount": o["total"], "currency": o["currency_code"] or ""} for o in orders.values()],
        "purchases_truncated": (any(scope["truncated"] or scope["incomplete"] for scope in history.values())
                                or numbers != history.keys()),
    }

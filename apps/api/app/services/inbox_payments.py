"""Staff-only evidence for the two inbox views. Never mutates orders or deals."""
import asyncio
import json
import logging
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation

import httpx
from sqlalchemy import String, and_, case, cast, func, or_, select

from app.core.hub_client import _api_headers, settings
from app.models.conversation import Conversation
from app.models.deal import Deal
from app.models.message import Message
from app.models.order_event import OrderEvent

log = logging.getLogger(__name__)
BATCH = 8
PAID_HINTS = ("paid", "settled", "completed")
_SCAN = "inbox:discovery:v1"
_REQUESTED = _SCAN + ":requested"


def approval(order, oid, number):
    """Only positive evidence from the matching Hub detail can enter Paid."""
    if not isinstance(order, dict) or str(order.get("id")) != str(oid) or not number or order.get("order_number") != number:
        raise ValueError("Unmatched Hub order")
    if order.get("payment_status") != "paid" or order.get("status") in {"cancelled", "canceled", "void", "refunded"}:
        return None
    if not isinstance(order.get("payments"), list):
        raise ValueError("Missing Hub evidence")
    settled = [p for p in order["payments"] if p.get("status") == "paid" and not p.get("voided_at")]
    if not settled:
        return None
    times = []
    credited = Decimal(0)
    for p in settled:
        if (str(p.get("order_id")) != str(oid) or p.get("approval_status") != "approved"
                or not p.get("approved_by") or not p.get("approved_at")
                or p.get("refunded_at") or Decimal(str(p.get("refund_amount") or 0)) != 0):
            return None
        # Hub computes counted_amount in the order currency after any FX change.
        credit = Decimal(str(p.get("counted_amount")))
        if not credit.is_finite() or credit <= 0:
            return None
        credited += credit
        at = datetime.fromisoformat(p["approved_at"])
        if at.tzinfo is None:
            raise ValueError("Unzoned approval timestamp")
        times.append(at)
    total = Decimal(str(order.get("total_amount")))
    currency = order.get("currency_code")
    if not total.is_finite() or total <= 0 or not re.fullmatch("[A-Z]{3}", currency or ""):
        raise ValueError("Missing Hub amount")
    if credited < total:
        return None
    return {"at": max(times).isoformat(), "currency": currency, "amount": str(total)}


def _desk_fields(order):
    """Display only, after approval. No raw payment references or customer data."""
    settled = [p for p in order["payments"] if p.get("status") == "paid" and not p.get("voided_at")]
    methods = {"inmpaybill": "I&M Paybill", "mpesa": "M-Pesa", "m-pesa": "M-Pesa",
               "cash": "Cash", "paystack": "Paystack", "flutterwave": "Flutterwave",
               "bank_transfer": "Bank transfer", "card": "Card"}
    labels = [methods.get(str(p.get("payment_method") or "").strip().lower()) for p in settled]
    extra = {}
    credited = sum(Decimal(str(p["counted_amount"])) for p in settled)
    if credited != Decimal(str(order["total_amount"])):
        extra["confirmed_amount"] = str(credited)
    if any(labels):
        extra["methods"] = list(dict.fromkeys(v or "Other" for v in labels))
    items = order.get("items")
    if isinstance(items, list):
        products = []
        for item in items:
            if not isinstance(item, dict):
                continue
            name, variant, qty = item.get("product_name"), item.get("variant_name"), item.get("quantity")
            if isinstance(name, str) and name.strip() and type(qty) is int and qty > 0:
                suffix = f" · {variant.strip()[:48]}" if isinstance(variant, str) and variant.strip() else ""
                products.append(f"{qty} × {name.strip()[:96]}{suffix}")
        if products:
            extra["products"] = products[:20]
            if len(products) > 20:
                extra["products"].append(f"+{len(products) - 20} more")
    state = str(order.get("status") or "").lower()
    states = {"delivered": "Delivered", "completed": "Completed", "dispatched": "Dispatched",
              "shipped": "Shipped", "processing": "Processing", "pending": "Pending",
              "ready": "Ready", "in_production": "In production", "confirmed": "Confirmed"}
    if order.get("dispatched_at") and state not in {"delivered", "completed", "shipped"}:
        state = "dispatched"
    if state in states:
        extra["fulfillment"] = states[state]
    return extra


async def _verify(client, redis, oid, number, verify):
    key = f"inbox:approval:v1:{oid}:{number}"
    if redis is not None:
        try:
            hit = await redis.get(key)
            if hit:
                return json.loads(hit), False
        except Exception:
            log.warning("Inbox approval cache unavailable")
    if not verify:
        return None, True
    try:
        url = f"{settings.hub_api_url.rstrip('/')}/api/v1/admin/orders/{oid}"
        resp = await client.get(url, headers=_api_headers())
        resp.raise_for_status()
        order = resp.json()["order"]
        result = approval(order, oid, number)
        if result:
            result.update(_desk_fields(order))
    except (httpx.HTTPError, KeyError, ValueError, TypeError, AttributeError, InvalidOperation):
        log.warning("Hub approval evidence unavailable")
        return None, True
    if redis is not None:
        try:
            await redis.set(key, json.dumps(result), ex=60)
        except Exception:
            log.warning("Could not cache inbox approval")
    return result, False


# This staff queue requires a completed-payment statement. The agent's
# broader "paid_claim" signal also covers receipts and questions.
_CLAIM = re.compile(
    r"(?:^|[.!\n,;:]\s*|^(?:hi|hello|yes|done|ok(?:ay)?|good morning|thank you)\s+)"
    r"(?:(?:i|we)(?:'ve| have)? (?:already |just |now )?(?:paid|(?:sent|transferred) (?:the |my |our )?"
    r"(?:payment|deposit|balance|money|cash|full amount|(?:kes|ksh|usd) ?\d+))|"
    r"(?:just |already )?paid(?=\s*(?:$|[.!,]|by\b|via\b|for\b|through\b|in\b|"
    r"with\b|the\b|kes\b|ksh\b|usd\b|\d))|"
    r"(?:my |our )?payment (?:is |has been )?(?:done|made|sent|completed|went through)|"
    r"(?:nime|tume)(?:sha)?(?:lipa|tuma (?:pesa|hela|malipo))|j'ai (?:d[ée]j[àa] )?pay[ée]|"
    r"paiement effectu[ée]|(?:j[áa] )?paguei|ya pagu[ée]|he pagado)\b"
)


# A customer may report payment and then ask staff to verify it in the
# same sentence. Only separate a clear request, never a question about
# whether they paid. Keep the original message intact as evidence.
_VERIFY_REQUEST = re.compile(
    r"[,;]\s*(?:(?:can|could|would|will) you (?:please )?(?:check|confirm|verify)"
    r"(?: (?:it|this|(?:the |my )?payment))?|(?:did you receive|have you received)"
    r" (?:it|this|(?:the |my )?payment))\s*\?$"
)
_PAST_ORDER = re.compile(r"\b(?:last|previous|old|earlier) (?:order|purchase|invoice)\b")


def explicit_payment_claim(text):
    if not isinstance(text, str):
        return False
    normalized = re.sub(r"[^\S\n]+", " ", text.strip().lower().replace("’", "'"))
    for clause in re.split(r"(?<=[.!?\n])\s*", normalized):
        clause = _VERIFY_REQUEST.sub("", clause.rstrip())
        if ("?" in clause or _PAST_ORDER.search(clause) or re.search(r"\b(?:if|unless|not|never|nothing|haven't|hasn't|failed|reversed|"
                                       r"refunded|example|hypothetically|sijalipa|pas encore)\b", clause)):
            continue
        if _CLAIM.search(clause):
            return True
    return False


async def _claims(db):
    # Source each row directly from the customer's message, even if the
    # optional timeline write failed. Never infer payment from a deal hold.
    m, c = Message, Conversation
    # Never treat an attachment name, generated image description or receipt
    # OCR as a declaration. A caption written by the sender can qualify.
    source = case((or_(m.media_type.is_(None), m.media_type.in_(("", "text"))), m.text),
                  else_=m.media_caption)
    stmt = (select(m.id, c.id, c.person_id, m.created_at, source)
            .join_from(m, c, m.conversation_id == c.id)
            .where(m.sender == "user", m.direction == "inbound",
                   or_(m.media_type.is_(None), m.media_type != "note"),
                   or_(m.person_id.is_(None), m.person_id == c.person_id),
                   source.op("~*")("paid|payment|sent|transferred|lipa|tuma|pay[ée]|paiement|pagu|pagado")))
    claims = {}
    result = await db.stream(stmt.execution_options(yield_per=256))
    async for mid, cid, pid, at, text in result:
        if explicit_payment_claim(text[:500]):
            claims[mid] = dict(conversation_id=str(cid), person=str(pid or cid),
                               at=at.isoformat(), quote=text[:500], reference=None)
    people = {r["person"] for r in claims.values() if r["person"] != r["conversation_id"] and r["quote"]}
    if people:
        orders = select(OrderEvent.person_id, OrderEvent.hub_order_number).where(
            OrderEvent.person_id.in_(people), OrderEvent.hub_order_number.is_not(None))
        refs = {}
        for pid, number in (await db.execute(orders)).all():
            if number:
                refs.setdefault(str(pid), set()).add(number)
        for row in claims.values():
            text = row["quote"]
            if not text or len(text) >= 500:
                continue
            words = re.findall(r"[A-Z0-9]+(?:[-/][A-Z0-9]+)*", text.upper())
            candidates = [w for w in words if re.match(r"^[A-Z]+[-/]?\d", w)]
            if len(candidates) == 1:
                row["reference"] = next((n for n in refs.get(row["person"], ()) if n.upper() == candidates[0]), None)
    return list(claims.values())


async def _discovery(db, redis):
    """Index eligible Neema order IDs only. A hint can request verification,
    never supply the approval. Missing mirrors include older, completed orders.
    """
    o = OrderEvent
    pairs = (await db.execute(
        select(o.hub_order_id, o.hub_order_number).where(
            o.hub_order_id.is_not(None),
            func.coalesce(o.hub_payment_status, "").notin_(PAID_HINTS)
        ).distinct().order_by(o.hub_order_id)
    )).all()
    candidates, unchecked, incomplete = [], [], False
    if not pairs or redis is None:
        return [], [], bool(pairs)
    # Read in bounded Redis requests. A changed order reference needs a fresh check.
    for offset in range(0, len(pairs), 256):
        group = pairs[offset:offset + 256]
        keys = [f"{_SCAN}:order:{oid}:{number}" for oid, number in group]
        hints = await redis.mget(keys)
        for (oid, number), key, hint in zip(group, keys, hints, strict=True):
            if not number:
                incomplete = True
            elif hint in ("candidate", b"candidate"):
                candidates.append(oid)
            elif hint not in ("negative", b"negative"):
                incomplete = True
                if hint not in ("retry", b"retry"):
                    unchecked.append((oid, number, key))
    return candidates, unchecked, incomplete


async def _discover_batch(redis, maker):
    """Only while requested by the staff payment view. No lifecycle events,
    order writes, customer messages or model calls. One lease across workers.
    """
    if not await redis.get(_REQUESTED) or not await redis.set(_SCAN + ":lease", "1", nx=True, ex=55):
        return
    async with maker() as db:
        _, unchecked, incomplete = await _discovery(db, redis)
    if not unchecked:
        if not incomplete:
            await redis.delete(_REQUESTED)
        return
    # Rotate after each batch so repeated timeouts on the first page cannot
    # starve older or newer orders. Restarting without a cursor is safe.
    cursor = int(await redis.get(_SCAN + ":cursor") or 0)
    batch = sorted(unchecked, key=lambda row: (row[0] <= cursor, row[0]))[:BATCH]
    await redis.set(_SCAN + ":cursor", str(batch[-1][0]), ex=3600)
    # Release the DB session before any HTTP. Negative results expire, and a
    # timeout cannot mark an order unpaid or block the rest of the queue.
    async with httpx.AsyncClient(timeout=5, limits=httpx.Limits(max_connections=4)) as client:
        async def check(oid, number, key):
            evidence, missing = await _verify(client, redis, oid, number, True)
            hint = "retry" if missing else "candidate" if evidence else "negative"
            # A known candidate continues to be checked at the ordinary
            # 60-second freshness limit even when the discovery pass expires.
            await redis.set(key, hint, ex=300 if missing else (7 * 86400 if evidence else 6 * 3600))

        await asyncio.gather(*(check(*row) for row in batch))


async def discovery_loop(redis):
    from app.database import AsyncSessionLocal
    while True:
        await asyncio.sleep(30)
        if redis is None or not settings.hub_api_token or not settings.hub_api_url:
            continue
        try:
            await asyncio.wait_for(_discover_batch(redis, AsyncSessionLocal), timeout=45)
        except Exception:
            log.warning("Payment discovery unavailable, retrying on the next tick")


async def payment_page(db, redis, before, verify):
    # Prefer the exact originating deal. Only a unique, linked channel can
    # stand in for a missing deal. Never join by a customer's name.
    o, c = OrderEvent, Conversation
    deal_id = o.state["deal_id"].astext
    remaining = None
    try:
        extra, unchecked, incomplete = await _discovery(db, redis)
        if verify and incomplete and redis is not None:
            # A passive chat badge must never trigger a Hub scan.
            await redis.set(_REQUESTED, "1", ex=3600)
            remaining = len(unchecked) or None
    except Exception:
        log.warning("Incomplete payment discovery index")
        extra, incomplete = [], True
    candidates = (select(o.hub_order_id).where(
        or_(o.hub_payment_status.in_(PAID_HINTS), o.hub_order_id.in_(extra)),
        o.hub_order_id.is_not(None)).distinct().order_by(o.hub_order_id.desc()).limit(BATCH + 1))
    if before is not None:
        candidates = candidates.where(o.hub_order_id < before)
    ids = list((await db.scalars(candidates)).all())
    rows = (select(o.hub_order_id, o.hub_order_number, c.id, c.person_id)
            .select_from(o).outerjoin(Deal, cast(Deal.id, String) == deal_id)
            .join(c, or_(Deal.conversation_id == c.id,
                         and_(deal_id.is_(None), c.channel == o.channel,
                              or_(and_(o.person_id.is_not(None), c.person_id == o.person_id),
                                  and_(o.person_id.is_(None), c.channel == "whatsapp", c.wa_id == o.wa_id)))))
            .where(o.hub_order_id.in_(ids[:BATCH]),
                   or_(o.person_id.is_(None), o.person_id == c.person_id)).distinct())
    links = {}
    for oid, number, cid, pid in (await db.execute(rows)).all():
        links.setdefault(oid, []).append((number, cid, pid))
    linked = [(oid, *refs[0]) for oid, refs in links.items() if len(refs) == 1]
    items = await _claims(db) if before is None else []
    incomplete |= len(linked) != len(ids[:BATCH])
    async with httpx.AsyncClient(timeout=5, limits=httpx.Limits(max_connections=4)) as client:
        checks = await asyncio.gather(*(_verify(client, redis, oid, num, verify) for oid, num, *_ in linked))
    for (_, number, cid, pid), (evidence, missing) in zip(linked, checks):
        incomplete |= missing
        if evidence:
            items.append(dict(conversation_id=str(cid), person=str(pid or cid), order=number, **evidence))
    return {"items": items, "incomplete": incomplete, "unchecked": remaining,
            "before": ids[BATCH - 1] if len(ids) > BATCH else None}

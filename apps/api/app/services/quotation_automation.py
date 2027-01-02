"""Connect completely specified WhatsApp quotations to Hub sales documents."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging
import re
from uuid import UUID

import httpx
from sqlalchemy import select

from app.core.config import settings
from app.models.conversation import ConvStatus, Conversation, InterceptMode
from app.models.message import Message, MsgDirection

_log = logging.getLogger(__name__)
META = "hub_quotation"
_SKU = r"[A-Za-z0-9][A-Za-z0-9_-]{1,79}"
_QTY = r"[1-9][0-9]{0,3}"
_LINE = rf"(?P<quantity>{_QTY})\s*[x×]\s*(?P<sku>{_SKU})"
_BASKET_LINE = rf"{_QTY}\s*[x×]\s*{_SKU}"
_QUOTE = re.compile(r"^(?:please\s+)?(?:send |make |prepare )?(?:a )?(?:quotation|quote)\s+(?:for\s+)?"
                    rf"(?P<items>{_BASKET_LINE}(?:\s*[,;]\s*{_BASKET_LINE})*)"
                    r"(?:\s+(?P<collection>for collection|for pickup))?[.!]?$", re.IGNORECASE)
_REFERENCE = r"(?P<number>QUO-[0-9]{4}-[0-9]+)\s+rev(?:ision)?\.?\s*(?P<revision>[0-9]{1,6})"
_ACCEPT = re.compile(r"^(?:i|we)\s+(?:accept|confirm|approve)\s+(?:quotation\s+|quote\s+)?" + _REFERENCE + r"[.!]?$", re.IGNORECASE)
_ADD = re.compile(rf"^add {_LINE} (?:to|on) (?:quotation |quote )?{_REFERENCE}[.!]?$", re.IGNORECASE)
_REMOVE = re.compile(rf"^remove (?P<sku>{_SKU}) from (?:quotation |quote )?{_REFERENCE}[.!]?$", re.IGNORECASE)
_EDIT = re.compile(rf"^(?:edit|change) (?P<sku>{_SKU}) to (?P<quantity>[1-9][0-9]{{0,3}})"
                   rf" (?:on|in) (?:quotation |quote )?{_REFERENCE}[.!]?$", re.IGNORECASE)
_TOKEN = re.compile(r"[A-Za-z0-9_-]{32,160}")


@dataclass
class Command:
    operation: str
    lines: list[dict]
    collection: bool = False
    number: str | None = None
    revision: int | None = None
    sku: str | None = None
    quantity: int | None = None


def parse(text: str) -> Command | None:
    text = text.strip()
    if match := _QUOTE.fullmatch(text):
        lines = [{"sku": line["sku"], "quantity": int(line["quantity"])}
                 for line in re.finditer(_LINE, match["items"], re.IGNORECASE)]
        if len(lines) <= 30 and len({line["sku"].casefold() for line in lines}) == len(lines):
            return Command("create", lines, collection=bool(match["collection"]))
    for operation, pattern in (("accept", _ACCEPT), ("add", _ADD), ("remove", _REMOVE), ("edit", _EDIT)):
        if match := pattern.fullmatch(text):
            groups = match.groupdict()
            return Command(operation, [], number=groups["number"].upper(), revision=int(groups["revision"]),
                           sku=groups.get("sku"), quantity=int(groups["quantity"]) if groups.get("quantity") else None)
    return None


def revise(lines: list[dict], command: Command) -> list[dict] | None:
    current = {line["sku"].casefold(): dict(line) for line in lines}
    lookup = command.sku.casefold()
    if command.operation == "add":
        if lookup in current:
            return None
        current[lookup] = {"sku": command.sku, "quantity": command.quantity}
    elif lookup not in current:
        return None
    elif command.operation == "remove":
        current.pop(lookup)
    else:
        current[lookup]["quantity"] = command.quantity
    return list(current.values()) if 0 < len(current) <= 30 else None


async def _hub(client: httpx.AsyncClient, key: str, action: str, payload: dict) -> dict:
    base = settings.hub_api_url.rstrip("/")
    response = await client.request(
        "PUT" if action == "write" else "POST",
        f"{base}/api/v1/admin/neema/quotations/{key}" + ("" if action == "write" else "/" + action),
        headers={"Authorization": f"Bearer {settings.hub_api_token}", "Accept": "application/json"},
        json=payload,
    )
    response.raise_for_status()
    result = response.json()
    if not isinstance(result, dict) or not isinstance(result.get("quotation_id"), int):
        raise ValueError("Hub returned no quotation")
    return result


def _customer_reply(result: dict) -> str | None:
    base = settings.hub_api_url.rstrip("/")
    number = result.get("quote_number")
    token = result.get("quote_token") or ""
    if result.get("status") == "sent" and number and _TOKEN.fullmatch(token):
        return f"Here is quotation {number} (revision {result['revision']}): {base}/quote/{token}"
    pay = result.get("pay_token") or ""
    if result.get("status") == "converted" and result.get("invoice_number") and _TOKEN.fullmatch(pay):
        return f"Thank you for confirming your quotation. Here is invoice {result['invoice_number']}: {base}/pay/{pay}"
    return None


async def try_handle(redis, key: str, command: Command, inbound_ids: list[str]) -> tuple[bool, int | None, bool]:
    """Return handled, Hub quotation for review, and whether delivery was attempted."""
    from app.agent.runtime import _answered_after
    from app.database import AsyncSessionLocal
    from app.services import intent, messaging, outreach_log

    if not settings.hub_api_token or not settings.hub_outlet_id:
        return False, None, False
    # The first rollout uses the Kenyan collection price list. Other markets,
    # delivery and requests needing catalogue interpretation stay with staff.
    if not re.fullmatch(r"254[17][0-9]{8}", key):
        return False, None, False
    try:
        ids = [UUID(value) for value in inbound_ids]
    except (ValueError, TypeError, AttributeError):
        return False, None, False
    async with AsyncSessionLocal() as db:
        conversation = await db.scalar(select(Conversation).where(
            Conversation.channel == "whatsapp", Conversation.external_id == key,
            Conversation.status == ConvStatus.open,
        ).with_for_update())
        if not conversation or not conversation.person_id or conversation.intercept_mode != InterceptMode.ai:
            return False, None, False
        inbound = await db.scalar(select(Message).where(
            Message.conversation_id == conversation.id,
            Message.direction == MsgDirection.inbound,
            Message.created_at > datetime.now(timezone.utc) - timedelta(hours=24),
        ).order_by(Message.created_at.desc(), Message.id.desc()).limit(1))
        # A debounced command can become obsolete while another message arrives.
        # Accept an exact command only when it is still the latest stored inbound,
        # never from an older command, model extraction, or mixed message batch.
        if inbound is None or inbound.id not in ids or parse(inbound.text or "") != command:
            return False, None, False
        prior_attempt = (inbound.raw_meta or {}).get(META)
        if prior_attempt:
            fresh = (datetime.now(timezone.utc) - inbound.created_at) < timedelta(minutes=5)
            return fresh or bool(prior_attempt.get("sent")), prior_attempt.get("hub_quotation_id"), True
        if await intent.opted_out(db, redis, conversation, fail_closed=True):
            return False, None, False
        if await _answered_after(db, key, "whatsapp", inbound_ids):
            return False, None, False
        identity = {"person_id": str(conversation.person_id),
                    "conversation_id": str(conversation.id), "phone": "+" + key}
        quote_key = str(inbound.id)
        known_hub_id = None
        if command.number:
            last_notice = await db.scalar(select(Message).where(
                Message.conversation_id == conversation.id, Message.direction == MsgDirection.outbound,
                Message.raw_meta[META]["number"].astext == command.number,
                Message.waba_msg_id.is_not(None),
                Message.created_at < inbound.created_at,
            ).order_by(Message.created_at.desc(), Message.id.desc()).limit(1))
            notice = (last_notice.raw_meta or {}).get(META, {}) if last_notice is not None else {}
            if (not notice.get("key") or notice.get("person_id") != identity["person_id"]
                    or notice.get("revision") != command.revision):
                return False, None, False
            if notice.get("converted"):
                return command.operation == "accept", None, False
            quote_key = notice["key"]
            known_hub_id = notice.get("quotation_id")
        # The inbound row is the durable claim. A worker crash or uncertain
        # WhatsApp result cannot schedule a second automatic send.
        inbound.raw_meta = {**(inbound.raw_meta or {}), META: {"attempt": True, "key": quote_key}}
        await db.commit()

        try:
            async with httpx.AsyncClient(timeout=12.0) as client:
                if command.operation == "create":
                    result = await _hub(client, quote_key, "write", identity | {
                        "currency": "KES", "outlet_id": settings.hub_outlet_id,
                        "issue": command.collection,
                        "fulfillment": "collection" if command.collection else "requires_review",
                        "items": command.lines,
                    })
                elif command.operation == "accept":
                    result = await _hub(client, quote_key, "accept", identity | {"expected_revision": command.revision})
                else:
                    state = await _hub(client, quote_key, "state", identity)
                    known_hub_id = state["quotation_id"]
                    lines = revise(state.get("items") or [], command)
                    if state.get("revision") != command.revision or state.get("status") != "sent" or not lines:
                        return False, state["quotation_id"], False
                    result = await _hub(client, quote_key, "write", identity | {
                        "expected_revision": command.revision, "currency": state["currency"],
                        "outlet_id": state["outlet_id"], "issue": True, "fulfillment": "collection", "items": lines,
                    })
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            _log.info("Hub quotation requires review for %s: %s", inbound.id, type(exc).__name__)
            return False, known_hub_id, False

        reply = _customer_reply(result)
        inbound.raw_meta = {**inbound.raw_meta, META: {"attempt": True, "key": quote_key,
                            "hub_quotation_id": result["quotation_id"]}}
        await db.commit()
        if not reply:
            if result.get("invoice_status") == "paid":
                return True, None, False
            return False, result["quotation_id"], False
        await db.refresh(conversation)
        if conversation.intercept_mode != InterceptMode.ai or await _answered_after(db, key, "whatsapp", inbound_ids):
            return False, result["quotation_id"], False
        meta = outreach_log.stamp("hub_quotation", outreach_log.ANSWER)
        meta[META] = {"key": quote_key, "number": result.get("quote_number"), "revision": result.get("revision"),
                      "quotation_id": result["quotation_id"], "person_id": identity["person_id"],
                      "converted": result.get("status") == "converted"}
        wamid = None
        stored = False
        try:
            try:
                wamid = await messaging._send_waba(key, reply)
            except messaging.SendOutcomeUnknown:
                wamid, meta["delivery"] = None, {"status": "unknown"}
            await messaging.save_outbound_message(db, redis, key, reply, waba_msg_id=wamid, raw_meta=meta)
            stored = True
        except Exception:
            _log.warning("Hub quotation reply failed for %s", inbound.id, exc_info=True)
        # Hub work succeeded. On an unconfirmed send, alert staff without
        # sending the normal holding acknowledgement as a second message.
        if not wamid or not stored:
            await db.rollback()
            return False, result["quotation_id"], True
        inbound.raw_meta = {**inbound.raw_meta, META: {**inbound.raw_meta[META], "sent": True}}
        await db.commit()
        return True, None, True

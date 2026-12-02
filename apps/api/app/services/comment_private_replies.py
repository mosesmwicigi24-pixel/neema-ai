"""Staff-visible audit of the one Messenger private reply to a Facebook comment."""
import logging
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import UUID

from sqlalchemy import select

from app.models.message import Message, MsgDirection, MsgSender
from app.services.private_reply_choices import KEY as QUOTE_KEY

_log = logging.getLogger("neema.agent")

KEY = "private_comment_reply"
STATUSES = {"sending", "accepted", "failed", "unknown"}


def entry(message) -> dict | None:
    meta = getattr(message, "raw_meta", None)
    record = meta.get(KEY) if isinstance(meta, dict) else None
    if (getattr(message, "channel", None) == "facebook"
            and getattr(message, "direction", None) == MsgDirection.inbound
            and getattr(message, "waba_msg_id", None)
            and isinstance(record, dict) and record.get("status") in STATUSES
            and isinstance(record.get("text"), str)):
        return record
    return None


def _numeric_id(value) -> str:
    value = str(value or "")
    return value if value.isascii() and value.isdecimal() else ""


def staff_view(message) -> dict | None:
    record = entry(message)
    if record is None:
        return None
    status = record["status"]
    page = _numeric_id(record.get("page_id"))
    host = "https://business.facebook.com/latest/inbox/"
    thread_url = page_inbox_url = conversation_id = None
    if status == "accepted" and page:
        page_inbox_url = host + "messenger?" + urlencode({"asset_id": page})
        try:
            verified = record.get("verified_business_thread_url")
            if isinstance(verified, str):
                parsed = urlsplit(verified)
                query = parse_qs(parsed.query)
                if (parsed.scheme == "https" and parsed.netloc == "business.facebook.com"
                        and parsed.path == "/latest/inbox/all" and query.get("asset_id") == [page]
                        and query.get("mailbox_id", [page]) == [page]
                        and query.get("thread_type") == ["FB_MESSAGE"]
                        and len(thread_ids := query.get("selected_item_id", [])) == 1
                        and _numeric_id(thread_ids[0]) and thread_ids[0] != _numeric_id(record.get("recipient_id"))):
                    thread_url = verified
        except ValueError:
            pass
        try:
            conversation_id = str(UUID(str(record.get("messenger_conversation_id"))))
        except ValueError:
            pass
    translation = record.get("translation")
    return {"comment_id": message.waba_msg_id, "text": record["text"],
            "status": "unknown" if status == "sending" else status,
            "translation": translation if translation != record["text"] else None,
            "messenger_conversation_id": conversation_id,
            "thread_url": thread_url, "page_inbox_url": page_inbox_url}


async def _locked_comment(db, external_id: str, comment_id: str):
    return (await db.execute(select(Message).where(
        Message.channel == "facebook", Message.direction == MsgDirection.inbound,
        Message.external_id == external_id, Message.waba_msg_id == comment_id,
    ).with_for_update())).scalar_one_or_none()


async def reserve(external_id: str, comment_id: str, page_id: str, body: str,
                  quote: dict | None = None) -> tuple[bool, str | None]:
    """Write before sending. Any existing attempt keeps a replay from resending.

    An interrupted attempt is shown as unconfirmed. We cannot distinguish a
    crash just before sending from one just after Meta took the request.
    """
    from app.database import AsyncSessionLocal

    async with AsyncSessionLocal() as db, db.begin():
        row = await _locked_comment(db, external_id, comment_id)
        if row is None:
            return False, None
        prior = entry(row)
        if prior is not None:
            return False, prior["status"]
        row.raw_meta = {**(row.raw_meta or {}), KEY: {
            "status": "sending", "page_id": page_id, "text": body,
            "attempted_at": datetime.now(timezone.utc).isoformat(),
            **({QUOTE_KEY: quote} if quote else {}),
        }}
    return True, None


async def mirror_accepted(db, source, record: dict) -> str | None:
    """Store the actual accepted message in the matching Messenger timeline."""
    from app.models.conversation import Conversation
    from app.services.channel import get_or_create_conversation
    from app.services.identity import _select_identity, resolve_or_create_person

    page = _numeric_id(record.get("page_id"))
    recipient = _numeric_id(record.get("recipient_id"))
    mid = record.get("message_id")
    if (record.get("status") != "accepted" or not page or not recipient
            or not isinstance(mid, str) or not 1 <= len(mid) <= 100):
        return None
    sent_at = datetime.fromisoformat(record["attempted_at"])
    if sent_at.tzinfo is None:
        return None

    identity = await _select_identity(db, "messenger", recipient)
    identity_page = str((identity.raw_profile or {}).get("page_id") or "") if identity else ""
    if identity_page and identity_page != page:
        _log.warning("Private reply's Page differs from the Messenger identity for comment %s", source.waba_msg_id)
        return None
    if identity is None:
        identity = await resolve_or_create_person(
            db, "messenger", recipient, raw_profile={"page_id": page},
            source="facebook_private_reply", confidence="deterministic")
    if recipient == source.external_id and source.person_id and identity.person_id != source.person_id:
        _log.warning("Private reply's person differs from the Messenger identity for comment %s", source.waba_msg_id)
        return None

    conv = await get_or_create_conversation(db, "messenger", recipient, person_id=identity.person_id)
    conv = (await db.execute(select(Conversation).where(
        Conversation.id == conv.id).execution_options(populate_existing=True).with_for_update()
    )).scalar_one()
    if conv.person_id != identity.person_id:
        return None
    existing = (await db.execute(select(Message).where(
        Message.conversation_id == conv.id, Message.channel == "messenger",
        Message.waba_msg_id == mid,
    ))).scalar_one_or_none()
    if existing is not None:
        if existing.direction != MsgDirection.outbound or existing.text != record["text"]:
            raise ValueError("Messenger receipt is already attached to a different message")
        return str(conv.id)
    db.add(Message(
        conversation_id=conv.id, person_id=identity.person_id, channel="messenger",
        external_id=recipient, direction=MsgDirection.outbound, sender=MsgSender.ai,
        waba_msg_id=mid, text=record["text"], created_at=sent_at,
        raw_meta=({QUOTE_KEY: {**record[QUOTE_KEY], "page_id": page, "offer": record["text"]}}
                  if record.get(QUOTE_KEY) else None),
    ))
    if not conv.last_message_at or conv.last_message_at <= sent_at:
        conv.last_message_at = sent_at
        conv.last_message_preview = record["text"][:100]
    await db.flush()
    return str(conv.id)


async def finish(external_id: str, comment_id: str, status: str, receipt: dict) -> None:
    from app.database import AsyncSessionLocal

    async with AsyncSessionLocal() as db, db.begin():
        row = await _locked_comment(db, external_id, comment_id)
        if row is None:
            return                     # A deleted comment no longer has an audit to show.
        record = entry(row)
        if record is None or record["status"] != "sending":
            return
        settled = {
            **record, "status": status,
            "recipient_id": receipt.get("recipient_id"),
            "message_id": receipt.get("message_id"),
        }
        if status == "accepted":
            try:
                async with db.begin_nested():
                    conversation_id = await mirror_accepted(db, row, settled)
                if conversation_id:
                    settled["messenger_conversation_id"] = conversation_id
            except Exception:
                _log.warning("Could not mirror accepted reply for comment %s", comment_id, exc_info=True)
        row.raw_meta = {**row.raw_meta, KEY: settled}


async def send_for_comment(channel: str, external_id: str, comment_id: str,
                           page_id: str | None, body: str, *, quote: dict | None = None) -> bool:
    from app.core.config import settings
    from app.services.messaging import SendOutcomeUnknown
    from app.services.meta_send import send_private_reply

    if channel != "facebook":
        await send_private_reply(comment_id, body, page_id=page_id, channel=channel)
        return True
    page_id = page_id or settings.meta_page_id
    if not page_id or not external_id or not comment_id:
        return False
    claimed, prior = await reserve(external_id, comment_id, str(page_id), body, quote)
    if not claimed:
        return prior == "accepted"
    status, receipt = "unknown", {}
    try:
        receipt = await send_private_reply(comment_id, body, page_id=page_id, channel=channel)
        status = "accepted"
        return True
    except SendOutcomeUnknown:
        raise
    except RuntimeError:
        status = "failed"
        raise
    finally:
        try:
            await finish(external_id, comment_id, status, receipt or {})
        except Exception:
            # The durable reservation remains and blocks a repeat after a
            # storage failure. Keep a confirmed provider success truthful.
            _log.warning("Could not save private reply outcome for comment %s", comment_id, exc_info=True)

"""Staff-visible audit of the one Messenger private reply to a Facebook comment."""
import logging
from datetime import datetime, timezone
from urllib.parse import urlencode

from sqlalchemy import select

from app.models.message import Message, MsgDirection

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


def staff_view(message) -> dict | None:
    record = entry(message)
    if record is None:
        return None
    status = record["status"]
    page = str(record.get("page_id") or "")
    recipient = str(record.get("recipient_id") or "")
    url = None
    if status == "accepted" and all(value.isascii() and value.isdecimal() for value in (page, recipient)):
        query = urlencode({"asset_id": page, "mailbox_id": page, "selected_item_id": recipient,
                           "thread_type": "FB_MESSAGE"})
        url = f"https://business.facebook.com/latest/inbox/all?{query}"
    translation = record.get("translation")
    return {"comment_id": message.waba_msg_id, "text": record["text"],
            "status": "unknown" if status == "sending" else status,
            "translation": translation if translation != record["text"] else None,
            "thread_url": url}


async def _locked_comment(db, external_id: str, comment_id: str):
    return (await db.execute(select(Message).where(
        Message.channel == "facebook", Message.direction == MsgDirection.inbound,
        Message.external_id == external_id, Message.waba_msg_id == comment_id,
    ).with_for_update())).scalar_one_or_none()


async def reserve(external_id: str, comment_id: str, page_id: str, body: str) -> tuple[bool, str | None]:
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
        }}
    return True, None


async def finish(external_id: str, comment_id: str, status: str, receipt: dict) -> None:
    from app.database import AsyncSessionLocal

    async with AsyncSessionLocal() as db, db.begin():
        row = await _locked_comment(db, external_id, comment_id)
        if row is None:
            return                     # A deleted comment no longer has an audit to show.
        record = entry(row)
        if record is None or record["status"] != "sending":
            return
        row.raw_meta = {**row.raw_meta, KEY: {
            **record, "status": status,
            "recipient_id": receipt.get("recipient_id"),
            "message_id": receipt.get("message_id"),
        }}


async def send_for_comment(channel: str, external_id: str, comment_id: str,
                           page_id: str | None, body: str) -> bool:
    from app.core.config import settings
    from app.services.messaging import SendOutcomeUnknown
    from app.services.meta_send import send_private_reply

    if channel != "facebook":
        await send_private_reply(comment_id, body, page_id=page_id, channel=channel)
        return True
    page_id = page_id or settings.meta_page_id
    if not page_id or not external_id or not comment_id:
        return False
    claimed, prior = await reserve(external_id, comment_id, str(page_id), body)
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

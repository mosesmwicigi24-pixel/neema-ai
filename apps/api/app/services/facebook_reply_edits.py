"""Mirror edits of outbound Facebook replies by their provider identifiers."""

import json
import logging
import re

import httpx
from sqlalchemy import select, text

from app.core.config import settings
from app.models.message import Message, MsgDirection, MsgSender
from app.services.meta_send import token_for_page


_COMMENT_ID = re.compile(r"[0-9]+(?:_[0-9]+)?\Z")
_log = logging.getLogger(__name__)


async def _lock(db, reply_id: str) -> None:
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                     {"key": f"facebook-reply-edit:{reply_id}"})


def _pending_key(page_id: str, reply_id: str) -> str:
    return f"facebook:reply-edit:{page_id}:{reply_id}"


async def initial_text(db, redis, page_id: str, parent_id: str, reply_id: str, original: str) -> str:
    """An edit may arrive before the POST response has been saved to the inbox."""
    await _lock(db, reply_id)
    if redis is not None:
        try:
            raw = await redis.get(_pending_key(page_id, reply_id))
        except Exception:
            _log.warning("Could not read pending Facebook edit for reply %s", reply_id)
            raw = None
        if raw:
            pending = json.loads(raw)
            if pending["parent"] == parent_id:
                return pending["text"]
    return original


async def _current_text(page_id: str, parent_id: str, reply_id: str) -> str | None:
    token = token_for_page(page_id)
    if not token:
        raise RuntimeError("Facebook Page token is unavailable for reply edit sync")
    async with httpx.AsyncClient(timeout=8.0) as client:
        result = await client.get(f"https://graph.facebook.com/{settings.meta_graph_version}/{reply_id}",
                                  params={"fields": "id,message,from,parent"},
                                  headers={"Authorization": f"Bearer {token}"})
        if result.status_code == 404 or (result.status_code == 400
                and result.json().get("error", {}).get("error_subcode") == 33):
            return None
        result.raise_for_status()
    item = result.json()
    if (str(item.get("id")) != reply_id or str((item.get("from") or {}).get("id")) != page_id
            or str((item.get("parent") or {}).get("id")) != parent_id):
        return None
    return item.get("message") if isinstance(item.get("message"), str) else None


async def capture(db, redis, payload: dict, own_pages: set[str]) -> None:
    if payload.get("object") != "page":
        return
    for entry in payload.get("entry", []):
        page_id = str(entry.get("id") or "")
        if page_id not in own_pages:
            continue
        for change in entry.get("changes", []) or []:
            value = change.get("value") or {}
            if (change.get("field") != "feed" or value.get("item") != "comment"
                    or value.get("verb") not in ("edit", "edited")):
                continue
            sender = str((value.get("from") or {}).get("id") or "")
            parent = str(value.get("parent_id") or "")
            reply_id = str(value.get("comment_id") or "")
            if (sender and sender != page_id) or not _COMMENT_ID.fullmatch(reply_id) \
                    or not _COMMENT_ID.fullmatch(parent) or parent == str(value.get("post_id") or ""):
                continue
            await _apply(db, redis, page_id, parent, reply_id)


async def _apply(db, redis, page_id: str, parent_id: str, reply_id: str) -> None:
    # The send and edit transactions serialize for this provider ID. Read
    # Facebook's current text so a delayed or duplicate webhook cannot undo an edit.
    await _lock(db, reply_id)
    row = (await db.execute(select(Message).where(
        Message.channel == "facebook", Message.waba_msg_id == reply_id,
        Message.direction == MsgDirection.outbound,
        Message.sender.in_((MsgSender.ai, MsgSender.human_agent))))).scalar_one_or_none()
    changed = None
    if row is None or ((row.comment_context or {}).get("reply_to") == parent_id
                       and (row.comment_context or {}).get("page_id") == page_id):
        latest = await _current_text(page_id, parent_id, reply_id)
        if latest is not None:
            if row is None:
                if redis is None:
                    raise RuntimeError("Cannot stage a Facebook reply edit before its inbox row exists")
                await redis.set(_pending_key(page_id, reply_id),
                                json.dumps({"parent": parent_id, "text": latest}), ex=86400)
            elif row.text != latest:
                row.text = latest
                row.translated_text = None
                row.translated_from = None
                changed = (str(row.conversation_id), str(row.id), latest)
    await db.commit()
    if changed and redis is not None:
        from app.services.messaging import _broadcast
        conv_id, message_id, latest = changed
        try:
            await _broadcast(redis, conv_id, {"type": "message_edited", "conversationId": conv_id,
                                             "id": message_id, "text": latest})
        except Exception:
            _log.warning("Facebook edit saved but inbox notification failed for reply %s", reply_id)

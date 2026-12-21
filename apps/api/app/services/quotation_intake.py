"""Durable staff review for formal quotation requests from WhatsApp."""
from datetime import datetime, timedelta, timezone
import json
import logging
import re
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent_action import AgentAction
from app.models.conversation import ConvStatus, Conversation, InterceptMode
from app.models.deal import Deal  # noqa: F401 — register AgentAction's deal foreign key
from app.models.intercept import Intercept, InterceptAction
from app.models.message import Message, MsgDirection
from app.models.person import Person
from app.models.user import User


_log = logging.getLogger(__name__)
KIND = "quotation_review"
# Staff-only work. The action scheduler and its generic Approve button do not
# select this status. Completing this task never sends a message.
PENDING = "quotation_pending"
DONE = "quotation_done"
REASON = "Formal quotation requested — review in Hub"
ACKNOWLEDGEMENT = "Thanks for sending the details. Our team will review your quotation request and get back to you shortly."
_REQUEST = re.compile(
    r"\b(?:send|share|email|prepare|draft|make|create|issue|provide|need|want|get|have|request)\b"
    r"[^.!?\n]{0,60}\b(?:a |the |formal |written )?(?:quotations?|quotes?)\b"
    r"|\b(?:quotations?|quotes?)\s+(?:for|please)\b",
    re.IGNORECASE,
)
_EXISTING = re.compile(
    r"\b(?:my|our|previous|existing|revised|updated|old|this|that)\s+(?:quotations?|quotes?)\b"
    r"|\b(?:do not|don't|never)\s+(?:send|make|prepare|issue|create)\b[^.!?\n]{0,30}\b(?:quotations?|quotes?)\b"
    r"|\b(?:quote|quo)-\d+\b|\b(?:resend|revise|update|change|cancel|pay|accept)\b"
    r"[^.!?\n]{0,40}\b(?:quotations?|quotes?)\b",
    re.IGNORECASE,
)


def is_new_request(text: str) -> bool:
    return bool(_REQUEST.search(text) and not _EXISTING.search(text))


async def record(db: AsyncSession, key: str, text: str, inbound_ids: list[str]) -> tuple[str, str | None] | None:
    """Serialize review creation and reserve at most one acknowledgement."""
    ids = []
    for inbound_id in inbound_ids:
        try:
            ids.append(UUID(inbound_id))
        except (ValueError, TypeError, AttributeError):
            continue
    if not ids:
        return None
    now = datetime.now(timezone.utc)
    conversation = await db.scalar(select(Conversation).where(
        Conversation.channel == "whatsapp", Conversation.external_id == key,
        Conversation.status == ConvStatus.open,
    ).with_for_update())
    if conversation is None or conversation.intercept_mode == InterceptMode.paused:
        return None

    # Use the stored inbound identity, not a timestamp synthesized by a retry.
    inbound = await db.scalar(select(Message).where(
        Message.conversation_id == conversation.id,
        Message.direction == MsgDirection.inbound,
        Message.id.in_(ids),
        Message.created_at > now - timedelta(hours=24),
    ).order_by(Message.created_at.desc()).limit(1))
    if inbound is None:
        return None

    dedupe_key = f"quotation:{inbound.id}"
    existing = await db.scalar(select(AgentAction).where(
        AgentAction.conversation_id == conversation.id, AgentAction.kind == KIND,
        AgentAction.dedupe_key == dedupe_key,
    ).limit(1))
    if existing:
        return str(conversation.id), None

    pending = await db.scalar(select(AgentAction).where(
        AgentAction.conversation_id == conversation.id, AgentAction.kind == KIND,
        AgentAction.status == PENDING,
    ).order_by(AgentAction.created_at.desc()).limit(1).with_for_update())
    if pending:
        if text not in (pending.draft or ""):
            pending.draft = ((pending.draft or "") + "\n\n" + text)[-6000:]
        await db.commit()
        return str(conversation.id), None

    acknowledge = conversation.intercept_mode == InterceptMode.ai
    task = AgentAction(conversation_id=conversation.id, kind=KIND, source="quotation_intake",
                       reason=REASON, status=PENDING, dedupe_key=dedupe_key,
                       due_at=now, draft=text[-6000:])
    db.add(task)
    if acknowledge:
        conversation.intercept_mode = InterceptMode.human
        conversation.assigned_agent_id = None
        conversation.intercept_since = now
        db.add(Intercept(conversation_id=conversation.id, action=InterceptAction.escalated,
                         note=REASON))
    conversation_id = str(conversation.id)
    await db.commit()
    return conversation_id, str(task.id) if acknowledge else None


async def route_whatsapp(redis, key: str, text: str, inbound_ids: list[str]) -> bool:
    from app.database import AsyncSessionLocal
    from app.services import intent, messaging, outreach_log
    from app.agent.runtime import _answered_after
    async with AsyncSessionLocal() as db:
        outcome = await record(db, key, text, inbound_ids)
        if outcome is None:
            return False
        conversation_id, task_id = outcome
        if not task_id:
            return True
        if redis is not None:
            try:
                await redis.publish("ws:channel:agents:all", json.dumps({
                    "event": "notification", "type": "quotation_review",
                    "title": "Quotation needs review", "body": "Open the request in Pending.",
                    "conv_id": conversation_id,
                }))
                await redis.publish(f"ws:channel:{conversation_id}", json.dumps({
                    "type": "intercept_changed", "conversationId": conversation_id,
                    "mode": "human", "assignedAgentId": None,
                    "eventKind": "escalated", "eventReason": REASON,
                }))
            except Exception:
                _log.warning("Quotation review notification failed for task %s", task_id)
        try:
            conversation = await db.scalar(select(Conversation).where(
                Conversation.channel == "whatsapp", Conversation.external_id == key))
            if (conversation is None or conversation.intercept_mode != InterceptMode.human
                    or conversation.assigned_agent_id is not None
                    or await intent.opted_out(db, redis, conversation, fail_closed=True)
                    or await _answered_after(db, key, "whatsapp", inbound_ids)):
                return True
            meta = outreach_log.stamp("quotation_intake", outreach_log.ANSWER, action_id=task_id)
            try:
                wamid = await messaging._send_waba(key, ACKNOWLEDGEMENT)
            except messaging.SendOutcomeUnknown:
                wamid, meta["delivery"] = None, {"status": "unknown"}
            await messaging.save_outbound_message(
                db, redis, key, ACKNOWLEDGEMENT, waba_msg_id=wamid, raw_meta=meta)
        except Exception:
            # The staff request is already durable. A provider timeout or a
            # history write failure must never result in another automatic send.
            _log.warning("Quotation acknowledgement failed for task %s", task_id, exc_info=True)
        return True


async def pending_requests(db: AsyncSession):
    work = (AgentAction.kind == KIND, AgentAction.status == PENDING,
            Conversation.status == ConvStatus.open)
    tasks = select(AgentAction, Conversation).join(
        Conversation, Conversation.id == AgentAction.conversation_id).where(*work)
    count = await db.scalar(select(func.count()).select_from(tasks.subquery()))
    rows = await db.execute(tasks.add_columns(Person.display_name, User.name).outerjoin(
        Person, Person.id == Conversation.person_id,
    ).outerjoin(
        User, User.wa_id == Conversation.wa_id,
    ).order_by(AgentAction.created_at.asc(), AgentAction.id).limit(100))
    return count, rows.all()

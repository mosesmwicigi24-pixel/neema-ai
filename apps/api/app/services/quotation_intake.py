"""Durable staff review for formal quotation requests from customer conversations."""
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
REVIEW_META = "quotation_review_id"
REASONS = {
    "request": "New quotation requested",
    "change": "Quotation changes requested",
    "accept": "Quotation acceptance to verify",
}
ACKNOWLEDGEMENTS = {
    "request": "Thanks for sending the details. Our team will review your quotation request and get back to you shortly.",
    "change": "Thanks for the update. Our team will review the changes you requested for your quotation.",
    "accept": "Thank you. Our team will verify which quotation you accepted and follow up about your invoice.",
}
_REQUEST = re.compile(
    r"\b(?:send|share|email|prepare|draft|make|create|issue|provide|need|want|get|have|request)\b"
    r"[^.!?\n]{0,60}\b(?:a |the |formal |written )?(?:quotations?|quotes?)\b"
    r"|\b(?:quotations?|quotes?)\s+(?:for|please)\b",
    re.IGNORECASE,
)
_QUOTE_REFERENCE = r"\b(?:quotations?|quotes?|quo-\d{4}-\d+)\b"
_CHANGES = re.compile(
    r"\b(?:add|edit|remove|replace|drop|revise|update|change|amend)\b[^.!?\n]{0,100}" + _QUOTE_REFERENCE
    + r"|" + _QUOTE_REFERENCE + r"[^.!?\n]{0,50}\b(?:add|edit|remove|replace|drop|revise|update|change|amend)\b",
    re.IGNORECASE,
)
_ACCEPTANCE = re.compile(
    r"\b(?:i|we)\s+(?:accept|confirm|approve|agree to)\s+(?:the |this |your )?" + _QUOTE_REFERENCE
    + r"|^\s*(?:i |we )?(?:accept|confirm|approve)\s+(?:the |this |your )?" + _QUOTE_REFERENCE,
    re.IGNORECASE,
)
_EXISTING = re.compile(
    r"\b(?:my|our|previous|existing|revised|updated|old|this|that)\s+(?:quotations?|quotes?)\b"
    r"|\b(?:quote|quo)-\d+\b|\b(?:resend|cancel|pay)\b[^.!?\n]{0,40}\b(?:quotations?|quotes?)\b",
    re.IGNORECASE,
)
_NEGATED = re.compile(r"\b(?:do not|don't|never|not yet)\s+(?:send|make|prepare|issue|create|add|edit|"
                      r"remove|replace|revise|update|change|accept|confirm|approve)\b", re.IGNORECASE)


def classify_request(text: str) -> str | None:
    if _NEGATED.search(text):
        return None
    # An acceptance in the same message as a change is still a revision
    # request. It cannot confirm the total of the previous revision.
    if _CHANGES.search(text):
        return "change"
    if _ACCEPTANCE.search(text):
        return "accept"
    if _REQUEST.search(text) and not _EXISTING.search(text):
        return "request"
    return None


def review_draft(value: str | None) -> tuple[str, int | None]:
    try:
        draft = json.loads(value or "")
    except (TypeError, ValueError):
        draft = None
    if isinstance(draft, dict) and isinstance(draft.get("request"), str):
        quote_id = draft.get("hub_quotation_id")
        return draft["request"], quote_id if type(quote_id) is int and quote_id > 0 else None
    return value or "", None


def _review_text(text: str, hub_id: int | None) -> str:
    return json.dumps({"request": text, "hub_quotation_id": hub_id}, ensure_ascii=False) if hub_id else text


async def record(db: AsyncSession, key: str, text: str, inbound_ids: list[str], review: str = "request",
                 hub_id: int | None = None, allow_acknowledgement: bool = True, *,
                 channel: str = "whatsapp") -> tuple[str, str | None] | None:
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
        Conversation.channel == channel, Conversation.external_id == key,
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

    if (inbound.raw_meta or {}).get(REVIEW_META):
        return str(conversation.id), None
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
        old_text, old_id = review_draft(pending.draft)
        if text not in old_text:
            pending.draft = _review_text((old_text + "\n\n" + text)[-6000:], hub_id or old_id)
            # If a change is still pending, a later acceptance cannot clear it.
            if pending.reason != REASONS["change"] or review == "change":
                pending.reason = REASONS[review]
        inbound.raw_meta = {**(inbound.raw_meta or {}), REVIEW_META: str(pending.id)}
        await db.commit()
        return str(conversation.id), None

    acknowledge = conversation.intercept_mode == InterceptMode.ai
    task = AgentAction(conversation_id=conversation.id, kind=KIND, source="quotation_intake",
                       reason=REASONS[review], status=PENDING, dedupe_key=dedupe_key,
                       due_at=now, draft=_review_text(text[-6000:], hub_id))
    db.add(task)
    await db.flush()
    inbound.raw_meta = {**(inbound.raw_meta or {}), REVIEW_META: str(task.id)}
    if acknowledge:
        conversation.intercept_mode = InterceptMode.human
        conversation.assigned_agent_id = None
        conversation.intercept_since = now
        db.add(Intercept(conversation_id=conversation.id, action=InterceptAction.escalated,
                         note=REASONS[review]))
    conversation_id = str(conversation.id)
    await db.commit()
    return conversation_id, str(task.id) if acknowledge and allow_acknowledgement else None


async def route_whatsapp(redis, key: str, text: str, inbound_ids: list[str], review: str,
                         hub_id: int | None = None, allow_acknowledgement: bool = True) -> bool:
    from app.database import AsyncSessionLocal
    from app.services import intent, messaging, outreach_log
    from app.agent.runtime import _answered_after
    async with AsyncSessionLocal() as db:
        outcome = await record(db, key, text, inbound_ids, review, hub_id, allow_acknowledgement)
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
                    "eventKind": "escalated", "eventReason": REASONS[review],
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
            acknowledgement = ACKNOWLEDGEMENTS[review]
            try:
                wamid = await messaging._send_waba(key, acknowledgement)
            except messaging.SendOutcomeUnknown:
                wamid, meta["delivery"] = None, {"status": "unknown"}
            await messaging.save_outbound_message(
                db, redis, key, acknowledgement, waba_msg_id=wamid, raw_meta=meta)
        except Exception:
            # The staff request is already durable. A provider timeout or a
            # history write failure must never result in another automatic send.
            _log.warning("Quotation acknowledgement failed for task %s", task_id, exc_info=True)
        return True


def acknowledgement(review: str, language: str | None = None) -> str:
    translations = {
        "sw": {"request": "Asante kwa maelezo. Timu yetu itakagua ombi lako la nukuu na kukujibu hivi karibuni.",
               "change": "Asante kwa taarifa. Timu yetu itakagua mabadiliko uliyoomba kwenye nukuu yako.",
               "accept": "Asante. Timu yetu itathibitisha nukuu uliyokubali na kukufuatilia kuhusu ankara."},
        "fr": {"request": "Merci pour ces précisions. Notre équipe examinera votre demande de devis et vous répondra sous peu.",
               "change": "Merci pour ces précisions. Notre équipe examinera les modifications demandées sur votre devis.",
               "accept": "Merci. Notre équipe vérifiera le devis accepté et vous recontactera au sujet de la facture."},
        "vi": {"request": "Cảm ơn bạn đã gửi thông tin. Đội ngũ của chúng tôi sẽ xem xét yêu cầu báo giá và sớm phản hồi.",
               "change": "Cảm ơn bạn đã cập nhật. Đội ngũ của chúng tôi sẽ xem xét các thay đổi bạn yêu cầu trong báo giá.",
               "accept": "Cảm ơn bạn. Đội ngũ của chúng tôi sẽ xác nhận báo giá bạn đã chấp thuận và liên hệ về hóa đơn."},
    }
    return translations.get(language, ACKNOWLEDGEMENTS)[review]


async def route_meta(redis, channel: str, key: str, text: str, inbound_ids: list[str], review: str,
                     *, page_id: str | None = None) -> bool:
    """A page ID is neither a verified Hub customer nor purchase consent.

    Reuse the durable Pending workflow, give one acknowledgement, and let a
    colleague verify identity and the actual quotation before a Hub mutation.
    """
    from app.database import AsyncSessionLocal
    from app.services import intent, messaging, outreach_log, customer_state
    from app.services.meta_send import send_to_channel
    from app.agent.runtime import _answered_after
    async with AsyncSessionLocal() as db:
        outcome = await record(db, key, text, inbound_ids, review, channel=channel)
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
                    "eventKind": "escalated", "eventReason": REASONS[review],
                }))
            except Exception:
                _log.warning("Quotation review notification failed for task %s", task_id)
        try:
            conversation = await db.scalar(select(Conversation).where(
                Conversation.channel == channel, Conversation.external_id == key))
            if (conversation is None or conversation.intercept_mode != InterceptMode.human
                    or conversation.assigned_agent_id is not None
                    or await intent.opted_out(db, redis, conversation, fail_closed=True)
                    or await _answered_after(db, key, channel, inbound_ids)):
                return True
            person = await db.get(Person, conversation.person_id) if conversation.person_id else None
            language = customer_state.language_of(person) or customer_state.guess_language(text)
            reply = acknowledgement(review, language)
            meta = outreach_log.stamp("quotation_intake", outreach_log.ANSWER, action_id=task_id)
            try:
                provider_id = await send_to_channel(channel, key, reply, page_id=page_id)
            except messaging.SendOutcomeUnknown:
                provider_id, meta["delivery"] = None, {"status": "unknown"}
            await messaging.save_outbound_channel_message(db, redis, channel, key, reply, raw_meta=meta,
                                                          provider_reply_id=provider_id, page_id=page_id)
        except Exception:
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

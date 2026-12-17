"""Copilot mode — human-held conversations keep BOTH workers working (plan C).

When a human holds a thread, Neema stops talking but never stops working:
  C1 · handoff briefing — a note into the thread the moment a human takes over
  C2 · continuous drafting — every customer message gets a ready suggestion
       (published as the existing `ai_draft_ready` ws event the composer shows)
  C3 · the scribe — a capture-only pass that keeps saving facts (names, sizes,
       parish, role) from the conversation the HUMAN is having
  C4 · take-back — a resolved thread quiet for hours gets a "take it back?" ping

Everything is gated by COPILOT_MODE (default off) and best-effort: copilot
work can never break, delay, or leak into the customer-facing path.
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import func as sa_func, select

from app.core.config import settings

_log = logging.getLogger("neema.copilot")

_bg: set = set()

TAKE_BACK_IDLE_HOURS = 4


def _spawn(coro) -> None:
    task = asyncio.create_task(coro)
    _bg.add(task)
    task.add_done_callback(_bg.discard)


# ── C2 + C3: customer wrote while a human holds the thread ───────────────────


def schedule_human_held(redis, key: str, channel: str, text: str) -> None:
    if not settings.copilot_mode or not (text or "").strip():
        return
    _spawn(_human_held(redis, key, channel, text))


def schedule_account_capture(redis, key: str, text: str, message_id: str) -> None:
    """Use the scribe for WhatsApp accounts handled entirely by staff."""
    if settings.anthropic_api_key and text.strip():
        _spawn(_scribe(redis, key, "whatsapp", text, inbound_ids=[message_id]))


async def _human_held(redis, key: str, channel: str, text: str) -> None:
    from app.database import AsyncSessionLocal
    from app.agent import runtime
    from app.models.conversation import Conversation

    # C2 — the ready draft, into the composer via the existing banner event.
    try:
        async with AsyncSessionLocal() as db:
            conv = await _conv_of(db, key, channel)
            if conv is None:
                return
            draft = (await runtime.run_turn(
                db, redis, wa_id=key, user_text=text, llm=runtime.build_llm(purpose="copilot"),
                channel=channel,
                external_id=(None if channel == "whatsapp" else key),
                read_only=True)).strip()
        if draft and redis is not None:
            from app.services.conversation import remember_draft
            await remember_draft(redis, conv.id, draft)
            await redis.publish(f"ws:channel:{conv.id}", json.dumps({
                "type": "ai_draft_ready", "conversationId": str(conv.id),
                "draft": draft}))
    except Exception as exc:
        _log.info("copilot draft failed for %s: %s", key, exc)

    await _scribe(redis, key, channel, text)


async def _scribe(redis, key: str, channel: str, text: str, *, inbound_ids=None) -> None:
    from app.database import AsyncSessionLocal
    from app.agent import runtime
    from app.core.whatsapp_recipient import account_id

    try:
        async with AsyncSessionLocal() as db:
            await runtime.run_turn(
                db, redis, wa_id=key, user_text=text, llm=runtime.build_llm(purpose="copilot"),
                channel=channel,
                external_id=(None if channel == "whatsapp" else key),
                scribe_only=True, inbound_ids=inbound_ids)
        if channel == "whatsapp" and account_id(key):
            return
        async with AsyncSessionLocal() as db2:
            from app.services.deals import scribe_update
            await scribe_update(db2, key, channel, reply="", inbound_text=text)
    except Exception as exc:
        _log.info("copilot scribe failed on %s (%s)", channel, type(exc).__name__)


async def _conv_of(db, key: str, channel: str):
    from app.models.conversation import Conversation
    if channel == "whatsapp":
        return (await db.execute(select(Conversation).where(
            Conversation.wa_id == key))).scalar_one_or_none()
    return (await db.execute(select(Conversation).where(
        Conversation.channel == channel,
        Conversation.external_id == key))).scalar_one_or_none()


# ── C1: the handoff briefing ─────────────────────────────────────────────────


def schedule_briefing(redis, conv_id) -> None:
    if not settings.copilot_mode:
        return
    _spawn(_briefing(redis, conv_id))


# Every handoff briefing carries this heading. It is also how the thread
# finds the previous one to supersede — a thread keeps exactly one.
BRIEF_HEADING = "🤝 Handoff briefing"

# KEY POINTS ONLY (owner, 2026-11-03: the briefing was "too big … I just need
# key points … highly summarised, just to help someone understand what is
# happening"; 2026-11-04: "more precise and brief"). Four short labelled lines
# at most; the chat itself is right below it.
BRIEF_ASK = (
    "[HANDOFF BRIEFING — a colleague is taking this conversation over. Write FOR "
    "THEM, not the customer. PRECISE AND BRIEF: at most 4 lines, each at most "
    "12 words, facts only, no headings, no bold, nothing the chat already "
    "shows. Use exactly these labels:\n"
    "Status: <the items, total, and cart / order / payment state>\n"
    "Next: <what the colleague must do or settle now>\n"
    "Avoid: <ONLY if something must not be said or repeated — else skip this line>\n"
    "Say: <one opening line for the colleague>]")
BRIEF_LABELS = ("Status", "Next", "Avoid", "Say")
BRIEF_MAX_LINES = 4
BRIEF_LINE_WORDS = 14


def tight_briefing(text: str) -> str:
    """The model's briefing held to the key-points shape, whatever it wrote:
    markdown stripped, the labelled lines first, at most BRIEF_MAX_LINES of
    at most BRIEF_LINE_WORDS words. '' when nothing usable is left."""
    import re as _re
    from app.services.call_transcribe import clip_words
    lines = []
    for raw in (text or "").splitlines():
        t = _re.sub(r"[*_#`>]+", "", raw).strip(" -•\t")
        if not t or t.lower().startswith(("handoff briefing", "briefing")):
            continue
        lines.append(t)
    labelled = [t for t in lines if t.split(":", 1)[0].strip().title() in BRIEF_LABELS]
    picked = labelled or lines
    return "\n".join(clip_words(t, BRIEF_LINE_WORDS) for t in picked[:BRIEF_MAX_LINES])


async def _briefing(redis, conv_id) -> None:
    from app.database import AsyncSessionLocal
    from app.agent import runtime
    from app.models.conversation import Conversation
    from app.models.message import Message, MsgDirection, MsgSender
    try:
        # One briefing per takeover, whoever schedules it: rapid re-clicks and
        # racing tabs collapse into a single note (and a single model turn).
        if redis is not None:
            try:
                if not await redis.set(f"copilot:briefed:{conv_id}", "1",
                                       nx=True, ex=900):
                    return
            except Exception:
                pass
        async with AsyncSessionLocal() as db:
            conv = await db.get(Conversation, conv_id)
            if conv is None:
                return

            # ── One briefing per thread, and only when there is something new
            # to brief ON. A thread that is picked up, auto-released after 45
            # idle minutes and picked up again used to stack a fresh note every
            # cycle: John Nyaga's thread carried three near-identical briefings
            # (2026-08-19), each a full model turn, each pushing the actual
            # conversation further off screen. If the customer has said nothing
            # since the last briefing, that briefing is still true — keep it and
            # spend nothing.
            prev = (await db.execute(
                select(Message)
                .where(Message.conversation_id == conv.id,
                       Message.media_type == "note",
                       Message.text.like(f"{BRIEF_HEADING}%"))
                .order_by(Message.created_at.desc()).limit(1)
            )).scalars().first()
            if prev is not None and prev.created_at is not None:
                fresh = (await db.execute(
                    select(sa_func.count()).select_from(Message)
                    .where(Message.conversation_id == conv.id,
                           Message.direction == MsgDirection.inbound,
                           Message.created_at > prev.created_at)
                )).scalar() or 0
                if not fresh:
                    return

            key = conv.wa_id if conv.channel == "whatsapp" else conv.external_id
            brief = (await runtime.run_turn(
                db, redis, wa_id=key,
                user_text=BRIEF_ASK,
                llm=runtime.build_llm(purpose="copilot"), channel=conv.channel,
                external_id=(None if conv.channel == "whatsapp" else conv.external_id),
                read_only=True)).strip()
            brief = tight_briefing(brief)
            if not brief:
                return
            # The new note SUPERSEDES the old ones: a briefing is a snapshot of
            # where the sale stands, and a stale snapshot beside a fresh one is
            # worse than none — the reader has to work out which is current.
            for stale in (await db.execute(
                select(Message).where(Message.conversation_id == conv.id,
                                      Message.media_type == "note",
                                      Message.text.like(f"{BRIEF_HEADING}%"))
            )).scalars().all():
                await db.delete(stale)
            db.add(Message(
                channel=conv.channel, wa_id=conv.wa_id,
                external_id=getattr(conv, "external_id", None),
                person_id=conv.person_id, conversation_id=conv.id,
                direction=MsgDirection.outbound, sender=MsgSender.human_agent,
                text=f"{BRIEF_HEADING}\n\n{brief}", media_type="note",
            ))
            await db.commit()
    except Exception as exc:
        _log.info("briefing failed for %s: %s", conv_id, exc)


# ── C4: take it back? ────────────────────────────────────────────────────────


async def take_back_scan(db, redis) -> int:
    """Human-held threads quiet for hours → one polite ping per day."""
    if not settings.copilot_mode or redis is None:
        return 0
    from app.models.conversation import Conversation, InterceptMode, ConvStatus
    cutoff = datetime.now(timezone.utc) - timedelta(hours=TAKE_BACK_IDLE_HOURS)
    convs = (await db.execute(select(Conversation).where(
        Conversation.intercept_mode == InterceptMode.human,
        Conversation.status == ConvStatus.open,
        Conversation.last_message_at < cutoff,
    ).limit(20))).scalars().all()
    n = 0
    for c in convs:
        try:
            fresh = await redis.set(f"takeback:{c.id}", "1", nx=True, ex=86400)
            if not fresh:
                continue
            await redis.publish("ws:channel:agents:all", json.dumps({
                "event": "notification", "type": "take_back",
                "title": "🤝 Take this back?",
                "body": (f"{getattr(c, 'contact_name', None) or c.wa_id or c.external_id}: "
                         f"quiet for {TAKE_BACK_IDLE_HOURS}h in human mode — release "
                         "to Neema so nothing slips."),
                "conv_id": str(c.id), "wa_id": c.wa_id or c.external_id}))
            n += 1
        except Exception:
            continue
    return n

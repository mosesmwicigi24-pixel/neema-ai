"""Self-healing sweep for Meta DMs that never got their auto-reply.

Neema's auto-replies are fire-and-forget background tasks (schedule_meta_reply).
If the container is replaced mid-flight — which happens on EVERY deploy — or the
LLM/Graph call errors transiently, that reply is lost silently and the
customer's message just sits there unanswered (the "Munakaa wapi" case). No
customer should ever be left hanging on a sales channel.

This periodic sweep finds Meta DM conversations whose LATEST message is an
unanswered inbound — AI mode, not paused, old enough that the normal path had
its chance, young enough to still be worth answering — and generates + sends the
reply through the same pipeline. Idempotent: a per-conversation redis lock plus a
fresh "is the last message still inbound?" recheck prevent double-replies, and
the reply it sends becomes the new latest message so the next tick skips it.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, func, and_, or_

from app.core.whatsapp_recipient import ACCOUNT_ID_PATTERN

from app.database import AsyncSessionLocal
from app.models.conversation import Conversation, InterceptMode
from app.models.message import Message, MsgDirection, MsgSender

_log = logging.getLogger("neema.agent")

_META_DM = ("messenger", "instagram")
# The sweep's channels: Meta DMs, and WhatsApp (owner, 2026-10-27). A thread
# in Neema's hands is never "unread" in the inbox — so a reply she lost (a
# deploy mid-turn, a transient error) must be found HERE and answered, or
# after three attempts handed to a person, on every channel she answers.
_SWEPT = _META_DM + ("whatsapp",)

# What runtime._send_hold_line stamps on the welcome-and-contacts line it
# sends when a turn fails. That line is not an answer: the customer's message
# is still waiting, so every "latest message" read here looks past it. Rows
# sent before the stamp existed are not recognised — they predate the sweep's
# 23 h window anyway.
HOLD_LINE_KIND = "hold_line"
HOLD_LINE_META = {"v": 1, "kind": HOLD_LINE_KIND}


def _can_count_as_reply():
    from app.services.welcome_contact import not_contact_followup

    return and_(func.coalesce(Message.raw_meta["kind"].astext, "") != HOLD_LINE_KIND,
                not_contact_followup())


def _answerable_turn(text: str | None, media_type: str | None, media_url: str | None,
                     meta: dict | None = None):
    """What the sweep should send for a last-inbound message: (text, media).
    Returns (None, None) when there's nothing to answer — a bare attachment
    placeholder like "[video]"/"[file]" with no words and no image, or a kind
    that never wakes Neema (a reaction, a sticker, a deleted message: stored
    as words like "🙏 (reacted to your message)", which read as a question)."""
    from app.services.inbound_kinds import _NO_WAKE_KINDS
    if isinstance(meta, dict) and meta.get("kind") in _NO_WAKE_KINDS:
        return None, None
    t = (text or "").strip()
    if media_type == "image" and media_url:
        caption = "" if t.startswith("[") else t
        return caption, {"type": "image", "url": media_url, "caption": caption}
    if t and not t.startswith("["):
        # A polite closer ("thanks", "I'll get back to you", "God bless") is not
        # a hanging question — rescuing it restarts the politeness ping-pong
        # the closer gate exists to end.
        from app.agent.cooling import silence_decision
        from app.agent.runtime import is_closer
        if is_closer(t) or silence_decision(t):          # pass 6b: the gate's silence is final
            return None, None
        return t, None
    return None, None


async def _page_id_for(db, channel: str, ext: str) -> str | None:
    """The Page a contact belongs to (PSIDs are page-scoped) — stashed on the
    identity's raw_profile by the webhook — so a multi-page reply uses the right
    token. None → the default meta_page_token."""
    from app.models.person import Identity
    ident = (await db.execute(select(Identity).where(
        Identity.channel == channel, Identity.external_id == ext))).scalar_one_or_none()
    return (getattr(ident, "raw_profile", None) or {}).get("page_id") if ident else None


async def _unanswered_dms(since, until, limit: int):
    """Meta DM conversations (never comment threads) still in AI mode whose LATEST
    message is an inbound the customer is waiting on, created in (since, until)."""
    async with AsyncSessionLocal() as db:
        latest = (
            select(Message.conversation_id, func.max(Message.created_at).label("m"))
            .where(Message.channel.in_(_META_DM), _can_count_as_reply())
            .group_by(Message.conversation_id).subquery()
        )
        q = (
            select(Message, Conversation)
            .join(latest, and_(Message.conversation_id == latest.c.conversation_id,
                               Message.created_at == latest.c.m))
            .join(Conversation, Conversation.id == Message.conversation_id)
            .where(
                Message.direction == MsgDirection.inbound,
                Message.comment_context.is_(None),
                Message.created_at < since,
                Message.created_at > until,
                Conversation.intercept_mode == InterceptMode.ai,
            )
            .order_by(Message.created_at.desc()).limit(limit)
        )
        return (await db.execute(q)).all()


# ── Cross-channel continuation ───────────────────────────────────────────────
# The window shut on THIS channel, but the person may have another door open —
# same identity spine, different conversation. Continuing there beats flagging
# a human: the customer hears back in minutes, on a channel they used within
# the last day, instead of waiting for someone to notice a flag.


async def _compose_bridge(db, redis, dest_conv, src_channel: str,
                          question: str) -> str:
    """Neema's own voice on the DESTINATION thread, bridging the stranded
    question across — read-only turn, so composing can never double-send."""
    from app.agent import runtime
    key = dest_conv.wa_id if dest_conv.channel == "whatsapp" else dest_conv.external_id
    src_label = {"messenger": "Messenger", "instagram": "Instagram",
                 "facebook": "Facebook"}.get(src_channel, src_channel)
    text = (
        f"[CROSS-CHANNEL CONTINUATION — not a customer message. On {src_label} "
        f'they asked: "{(question or "").strip()[:300]}" — and that channel can '
        "no longer be replied to. Compose the ONE warm message to send them "
        f"HERE instead: briefly bridge (you're picking their {src_label} "
        "question up here), then answer it or move it one step forward. Never "
        "mention windows, policies or systems — just continue the conversation.]"
    )
    reply = await runtime.run_turn(
        db, redis, wa_id=key, user_text=text, llm=runtime.build_llm(purpose="bridge"),
        channel=dest_conv.channel,
        external_id=(None if dest_conv.channel == "whatsapp" else dest_conv.external_id),
        read_only=True)
    return (reply or "").strip()


async def _try_continue_elsewhere(redis, conv, msg):
    """Continue a window-closed question on the same person's open channel.

    Returns True (continued — don't escalate), False (no door open — escalate),
    or "deferred" (a door exists but it's quiet hours in Nairobi; a Neema-
    initiated send waits for morning, and the row stays queued until then)."""
    if getattr(conv, "person_id", None) is None:
        return False
    async with AsyncSessionLocal() as db:
        sibs = (await db.execute(select(Conversation).where(
            Conversation.person_id == conv.person_id,
            Conversation.id != conv.id,
            # Never barge into a thread a human is working.
            Conversation.intercept_mode == InterceptMode.ai,
        ))).scalars().all()
        if not sibs:
            return False

        from app.services.hub_events import is_quiet_hours
        if is_quiet_hours(datetime.now(timezone.utc)):
            return "deferred"

        from app.services.conversation import messaging_window
        # WhatsApp first (the most-answered channel here), then most recent.
        sibs.sort(key=lambda s: (s.channel != "whatsapp",
                                 -(s.last_message_at.timestamp()
                                   if s.last_message_at else 0)))
        for sib in sibs:
            try:
                win = await messaging_window(db, sib)
            except Exception:
                continue
            if win.get("mode") != "open":
                continue
            # A Neema-initiated message on another channel is unprompted
            # there: the opt-out rule applies (W1, 2026-11-06).
            from app.services.intent import opted_out as _opted_out
            if await _opted_out(db, redis, sib, fail_closed=True):
                _log.info("cross-channel: %s asked not to be messaged — not continued", sib.channel)
                return False
            text = await _compose_bridge(db, redis, sib, conv.channel, msg.text)
            if not text:
                return False
            from app.services.actions import HeldByRules, _send
            try:
                await _send(db, redis, sib, text)
            except HeldByRules as exc:
                _log.info("cross-channel: bridge text held by the rules (%s) — escalating instead", exc)
                return False
            # Explain the source thread to any human reading it — and this note
            # becomes its latest (outbound) message, so the sweep de-queues it.
            db.add(Message(
                channel=conv.channel, wa_id=conv.wa_id,
                external_id=getattr(conv, "external_id", None),
                person_id=conv.person_id, conversation_id=conv.id,
                direction=MsgDirection.outbound, sender=MsgSender.human_agent,
                text=(f"↪ The reply window closed here — Neema continued this "
                      f"conversation on {sib.channel} "
                      f"({sib.wa_id or sib.external_id})."),
                media_type="note",
            ))
            await db.commit()
            _log.info("cross-channel: %s question continued on %s (%s)",
                      conv.channel, sib.channel, sib.wa_id or sib.external_id)
            return True
    return False


async def _already_escalated_since(conv_id, inbound_at) -> bool:
    """True when this conversation was already handed to a human AFTER the
    customer's message — so the alert has been raised and judged once."""
    if inbound_at is None:
        return False
    from app.database import AsyncSessionLocal
    from app.models.intercept import Intercept, InterceptAction
    from sqlalchemy import func as _f
    try:
        async with AsyncSessionLocal() as db:
            n = (await db.execute(
                select(_f.count()).select_from(Intercept).where(
                    Intercept.conversation_id == conv_id,
                    Intercept.action.in_((InterceptAction.flag,
                                          InterceptAction.escalated)),
                    Intercept.created_at >= inbound_at,
                )
            )).scalar_one()
        return bool(n)
    except Exception:
        return False          # never let the guard itself block an escalation


_ESCALATED_TTL_S = 2 * 86400       # outlives the sweep's 23 h window, like the strike counter


def _escalated_key(msg_id) -> str:
    return f"agent:missed:escalated:{msg_id}"


async def _claim_escalation(redis, msg, conv) -> bool:
    """True exactly once per unanswered customer message: the first caller
    claims `agent:missed:escalated:{msg.id}` and escalates; every later pass
    on that message is refused. If redis cannot answer, the database decides
    instead — a flag already written since that message means it was raised."""
    try:
        return bool(await redis.set(_escalated_key(msg.id), "1", nx=True, ex=_ESCALATED_TTL_S))
    except Exception as exc:
        _log.warning("missed-reply: escalation claim for message %s failed (%s) — "
                     "checking the flags instead", msg.id, exc)
        return not await _already_escalated_since(conv.id, msg.created_at)


async def _unclaim_escalation(redis, msg_id) -> None:
    """The escalation did not land — drop the claim so the next pass retries it."""
    try:
        await redis.delete(_escalated_key(msg_id))
    except Exception as exc:
        _log.warning("missed-reply: could not drop the escalation claim for message %s "
                     "(%s) — it will not be re-flagged until the claim expires", msg_id, exc)


async def _ring_team(redis, conv, ext: str, said: str | None, channel: str) -> None:
    """The team HEARS of an escalated message: one `draft_ready` bell to every
    agent (web and Android ring it), the way a comment hand-off rings (#255) —
    no draft card, since there is no draft to approve. Body = the customer's
    own words first, then why. Called once per message: it rides the same
    once-per-message claim as the flag. Best-effort, logged on failure."""
    try:
        words = " ".join((said or "").split())[:140]
        why = f"Neema's replies keep failing to send on {channel}"
        body = (f"\u201c{words}\u201d \u2014 {why}" if words else why)[:200]
        await redis.publish("ws:channel:agents:all", json.dumps({
            "event": "notification", "type": "draft_ready",
            "title": f"{channel.title()} customer is waiting for you",
            "body": body, "conv_id": str(conv.id), "wa_id": ext,
        }))
    except Exception as exc:
        _log.warning("missed-reply: escalation bell not sent for %s/%s: %s", channel, ext, exc)


async def escalate_window_closed(redis=None, *, window_h: int = 23,
                                 reachable_d: int = 7, limit: int = 20) -> int:
    """A DM whose Meta 24-hour window shut with the customer still unanswered:
    FIRST try to continue on another channel the same person has open (the
    identity spine knows their WhatsApp) — the customer hears back in minutes.
    Only when every door is shut, hand a human the thread (Meta gives human
    agents a 7-day window). Past 7 days even a human is locked out, so we
    stop there rather than flag something nobody can action.

    Escalation routes the thread out of AI mode, so the sweep skips it next
    tick. But a human who reads it and hands it BACK to Neema would be flagged
    all over again on the next pass — the same alert re-firing every few hours
    on a thread they have already judged. So it also refuses to flag anything
    already flagged since that customer message: one escalation per unanswered
    message, not one per release."""
    from app.agent.runtime import escalate_to_human
    now = datetime.now(timezone.utc)
    rows = await _unanswered_dms(now - timedelta(hours=window_h),
                                 now - timedelta(days=reachable_d), limit)
    n = 0
    for msg, conv in rows:
        text, media = _answerable_turn(msg.text, msg.media_type, msg.media_url)
        if text is None and media is None:
            continue                       # a bare sticker/file — nothing to answer
        if await _already_escalated_since(conv.id, msg.created_at):
            continue                       # a human has already seen this one
        # The limb: same person, different door. Best-effort — any failure
        # falls straight through to the human escalation it replaces.
        try:
            moved = await _try_continue_elsewhere(redis, conv, msg)
        except Exception as exc:
            _log.warning("cross-channel continuation failed for %s: %s",
                         conv.id, exc)
            moved = False
        if moved == "deferred":
            continue                       # quiet hours — stays queued for morning
        if moved:
            n += 1
            continue
        if await escalate_to_human(
            conv.channel, msg.external_id,
            "Customer is waiting and Meta's 24-hour window has closed — Neema can't "
            "reply. Please respond from here (human agents get a 7-day window).",
        ):
            n += 1
    if n:
        _log.info("window-closed sweep: handed %d unanswered DM(s) to a human", n)
    return n


async def sweep_missed_replies(redis, *, min_age_s: int = 90, max_age_h: int = 23,
                               limit: int = 20) -> int:
    """Answer Meta DMs whose latest message is an unanswered inbound. Returns the
    number of replies actually delivered this pass. Best-effort per conversation.

    max_age_h defaults to 23h ON PURPOSE: Meta's Messenger Platform only allows a
    message within 24h of the customer's last message ('standard messaging'
    window). Beyond that, a send is rejected with error (#10) — so there's no
    point generating a reply we can't deliver. 23h leaves a margin under the
    boundary. Older backlog can only be reached by a human within the 7-day
    HUMAN_AGENT-tag window, or once the customer messages again.

    Attempts are BOUNDED per stuck message (cost-surprise probe, 2026-08-18):
    when the model turn succeeds but delivery keeps failing for a reason that
    is not the 24h window (dead page token, blocked sender, Graph policy), the
    thread's latest message stays inbound — so before this bound, the sweep
    regenerated a fully-billed reply every ~5 minutes for up to 23 hours
    (~276 model turns) for ONE undeliverable thread. Three strikes, then the
    thread goes to a human with the reason, which also removes it from the
    sweep's query for good.

    While the AI account itself is down (out of credit, key rejected, model
    rejected, the daily ceiling) no turn can succeed on ANY thread, so the
    sweep stands down instead of burning every waiting customer's three
    strikes in fifteen minutes and handing them to a person with the wrong
    reason ("check the page connection"). The first completed turn after the
    fix clears that state, and the next pass answers what is still waiting."""
    from app.agent.runtime import _run_and_send_meta, _is_paused, escalate_to_human, silenced_since
    from app.services.agent_health import ai_down

    down = await ai_down(redis)
    if down:
        _log.info("missed-reply sweep standing down: the AI account is down (%s)", down)
        return 0

    now = datetime.now(timezone.utc)
    young = now - timedelta(seconds=min_age_s)      # give the normal path its chance
    old = now - timedelta(hours=max_age_h)          # don't resurrect ancient threads

    async with AsyncSessionLocal() as db:
        latest = (
            select(Message.conversation_id, func.max(Message.created_at).label("m"))
            .where(Message.channel.in_(_SWEPT), _can_count_as_reply())
            .group_by(Message.conversation_id).subquery()
        )
        # Match the recipient priority below. Account-only WhatsApp messages
        # already enter the staff inbox through wa_native, without an AI turn.
        # Filter before LIMIT so they cannot crowd out eligible threads.
        whatsapp_recipient = func.coalesce(
            func.nullif(Conversation.wa_id, ""), func.nullif(Message.wa_id, ""),
            Message.external_id, "",
        )
        q = (
            select(Message, Conversation)
            .join(latest, and_(Message.conversation_id == latest.c.conversation_id,
                               Message.created_at == latest.c.m))
            .join(Conversation, Conversation.id == Message.conversation_id)
            .where(
                Message.direction == MsgDirection.inbound,
                Message.comment_context.is_(None),     # DMs only, never comment threads
                Message.created_at < young,
                Message.created_at > old,
                Conversation.intercept_mode == InterceptMode.ai,
                or_(Conversation.channel != "whatsapp",
                    ~whatsapp_recipient.regexp_match(f"^{ACCOUNT_ID_PATTERN}$")),
            )
            .order_by(Message.created_at.desc()).limit(limit)
        )
        rows = (await db.execute(q)).all()

    sent = 0
    for msg, conv in rows:
        channel = conv.channel
        # A WhatsApp thread is keyed on the number; older rows carry no external id.
        ext = (conv.wa_id or msg.wa_id or msg.external_id) if channel == "whatsapp" else msg.external_id
        if not ext or str(ext).startswith("web_"):      # web chat is a live session, not a DM
            continue
        text, media = _answerable_turn(msg.text, msg.media_type, msg.media_url,
                                       getattr(msg, "raw_meta", None))
        if text is None and media is None:
            continue
        # One worker, one attempt per conversation per window — no double-sends.
        try:
            if redis is not None and not await redis.set(
                    f"agent:missed:lock:{channel}:{ext}", "1", nx=True, ex=300):
                continue
        except Exception:
            pass
        if await _is_paused(redis, channel, ext):
            continue
        # A turn on this thread is still composing (a slow voice note, a photo
        # check, the model loop): not a miss — leave it (audit, 2026-11-05).
        from app.agent.runtime import in_flight
        if await in_flight(redis, channel, ext):
            continue
        # Pacing holds a cooled thread's chat to answer it together, later —
        # answering it now would undo the slow lane.
        from app.agent.cooling import on_slow_lane
        if await on_slow_lane(redis, channel, ext):
            continue
        # Deliberate silence is not a miss: the turn ran and chose to say
        # nothing (a closer, a held acknowledgement, the guard's pause, an
        # echo). Re-running it composed the same silence, fully billed, up to
        # three times per thread (cost audit, 2026-09-26).
        try:
            _quiet = await silenced_since(redis, channel, ext)
            _at = msg.created_at
            if _quiet is not None and _at is not None:
                if _at.tzinfo is None:
                    _at = _at.replace(tzinfo=timezone.utc)
                if _quiet >= _at:
                    continue
        except Exception:
            pass
        # Fresh recheck: has an outbound landed since we queried? (normal path or
        # a human just replied) — if so, leave it alone.
        async with AsyncSessionLocal() as db2:
            where = ((Message.conversation_id == conv.id) if channel == "whatsapp"
                     else and_(Message.channel == channel, Message.external_id == ext))
            still = (await db2.execute(
                select(Message.direction).where(where, _can_count_as_reply())
                .order_by(Message.created_at.desc()).limit(1))).scalar_one_or_none()
            if still != MsgDirection.inbound:
                continue
            page_id = await _page_id_for(db2, channel, ext) if channel in _META_DM else None
        # Three strikes per stuck message, counted on the message id so a NEW
        # inbound naturally earns fresh attempts. No redis → no counter → the
        # 300s lock still paces attempts (fail-open, like every guard here).
        tries = 1
        if redis is not None:
            try:
                tries = int(await redis.incr(f"agent:missed:tries:{msg.id}"))
                if tries == 1:
                    await redis.expire(f"agent:missed:tries:{msg.id}", 2 * 86400)
            except Exception:
                tries = 1
        if tries > 3:
            # ONCE per unanswered customer message (owner, 2026-10-10): each
            # time the thread came back to AI the same burnt message was
            # flagged again — 1,524 flags on 111 threads, ~14 each, burying
            # the real holds. A NEW inbound has a new id, so it earns one.
            if not await _claim_escalation(redis, msg, conv):
                _log.info("missed-reply: message %s on %s/%s already escalated — "
                          "not flagging it again", msg.id, channel, ext)
                continue
            if not await escalate_to_human(
                    channel, ext,
                    "Neema composed a reply 3 times but delivery keeps failing on "
                    f"{channel} — please answer from here and check the "
                    f"{'WhatsApp number' if channel == 'whatsapp' else 'page'} connection."):
                await _unclaim_escalation(redis, msg.id)
                continue
            await _ring_team(redis, conv, ext, msg.text, channel)
            _log.warning("missed-reply gave up after 3 attempts for %s/%s — "
                         "handed to a human", channel, ext)
            continue
        went = False
        try:
            if channel == "whatsapp":
                from app.agent.runtime import _run_and_send
                went = await _run_and_send(redis, ext, text or "", media, hold_line=False)
            else:
                went = await _run_and_send_meta(redis, channel, ext, text or "",
                                                page_id=page_id, media=media,
                                                hold_line=False)
            if went:
                sent += 1                       # count only messages that truly went out
        except Exception as exc:
            _log.warning("missed-reply send failed for %s/%s: %s", channel, ext, exc)
        if not went:
            down = await ai_down(redis)
            if down:
                # The account failed, not this thread: give the strike back
                # and stop — every other row would fail the same way.
                try:
                    if redis is not None:
                        await redis.decr(f"agent:missed:tries:{msg.id}")
                except Exception:
                    pass
                _log.info("missed-reply sweep stopped mid-pass: the AI account is down (%s)",
                          down)
                break
    if sent:
        _log.info("missed-reply sweep answered %d unattended DM(s)", sent)
    return sent

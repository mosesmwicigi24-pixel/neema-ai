import logging
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from datetime import datetime, timezone
from app.models.conversation import Conversation, InterceptMode
from app.models.message import Message, MsgDirection, MsgSender
from app.models.intercept import Intercept, InterceptAction
from app.models.agent import Agent
from app.core.whatsapp_recipient import account_id, recipient_field
from app.services.messaging import (_send_waba, _broadcast, SendOutcomeUnknown,
                                    meta_delivery_metadata, normalize_provider_message_id,
                                    legacy_provider_message_id)
from app.services.meta_send import send_to_channel, META_CHANNELS


# ── Super-admin override ─────────────────────────────────────────────────────
# A chat someone picked up and never released used to stay stuck with them.
# The SUPER ADMIN — and only the super admin — may attend to any chat: taking
# it over moves it to them, says so in the timeline ("… took over from
# Evelyn") and tells the team. Everyone else, admins included, asks the holder
# to release it or asks the super admin (owner, 2026-11-04).
TAKEOVER_PREFIX = "Took over from "


def can_override(agent) -> bool:
    """May act on a chat another person holds: the super admin only."""
    return bool(getattr(agent, "is_superuser", False))


def _held_detail(owner_name: str) -> str:
    return (f"{owner_name} has this chat. Ask them to release it, "
            f"or ask the super admin to take it over.")


async def _refuse_if_held_by_other(db, conv, agent) -> None:
    """A chat someone else holds is theirs until they release it or the super
    admin takes it over."""
    if held_by_other(conv, agent) and not can_override(agent):
        owner = await db.get(Agent, conv.assigned_agent_id)
        from fastapi import HTTPException
        raise HTTPException(status_code=409,
                            detail=_held_detail(owner.name if owner else "Another agent"))


def held_by_other(conv, agent) -> bool:
    held = getattr(conv, "assigned_agent_id", None)
    return (getattr(conv, "intercept_mode", None) == InterceptMode.human
            and held is not None and str(held) != str(agent.id))


async def _takeover_if_needed(db, conv_id, conv, agent, redis) -> None:
    """Before the super admin sends into a chat someone else holds, it
    becomes theirs — with the note and the notification — so the reply is
    never anonymous and the old holder's lock gives way."""
    if held_by_other(conv, agent) and can_override(agent):
        await intercept_conversation(db, conv_id, agent, redis)


async def intercept_conversation(
    db: AsyncSession,
    conv_id: str,
    agent: Agent,
    redis=None,
) -> dict:
    result = await db.execute(select(Conversation).where(Conversation.id == conv_id))
    conv = result.scalar_one_or_none()
    if not conv:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Conversation not found")

    # ── Ownership lock (only the super admin may take it over) ───────────────
    taken_from = None
    if held_by_other(conv, agent):
        owner = await db.get(Agent, conv.assigned_agent_id)
        owner_name = owner.name if owner else "another agent"
        if not can_override(agent):
            from fastapi import HTTPException
            raise HTTPException(
                status_code=409,
                detail=_held_detail(owner_name),
            )
        taken_from = owner_name

    # Idempotent for the OWNER: re-clicking Intercept (a double-tap, a retry
    # after a slow network) must not write a duplicate "picked up" timeline
    # row or ping every agent again. One click, one claim, one notification.
    if (conv.intercept_mode == InterceptMode.human
            and conv.assigned_agent_id == agent.id):
        return {
            "id": str(conv.id),
            "intercept_mode": "human",
            "assigned_agent_id": str(agent.id),
            "already": True,
        }

    conv.intercept_mode    = InterceptMode.human
    conv.assigned_agent_id = agent.id
    conv.intercept_since   = datetime.now(timezone.utc)

    # Record the intercept action so it appears in the activity timeline
    log = Intercept(
        conversation_id=conv.id,
        agent_id=agent.id,
        action=InterceptAction.intercept,
        # The agent's name for the timeline label — or, on a takeover, whom it
        # was taken from ("Took over from Evelyn").
        note=(TAKEOVER_PREFIX + taken_from) if taken_from else agent.name,
    )
    db.add(log)
    await db.commit()

    if redis:
        try:
            await redis.delete(f"context:{conv.wa_id}")
        except Exception:
            pass
        event = {
            "type":              "intercept_changed",
            "conversationId":    str(conv.id),
            "mode":              "human",
            "assignedAgentId":   str(agent.id),
            "assignedAgentName": agent.name,
            "eventKind":         "intercept",
            "eventAgentName":    agent.name,
        }
        if taken_from:
            event["takenFrom"] = taken_from
        await _broadcast(redis, str(conv.id), event)
        await _broadcast(redis, "agents:all", {
            "event":          "notification",
            "type":           "intercept",
            "title":          (f"🙋 {agent.name} took over from {taken_from}" if taken_from
                               else f"🙋 {agent.name} picked up"),
            "body":           f"Conversation with {conv.wa_id} is now being handled by {agent.name}",
            "conversationId": str(conv.id),
        })

    out = {"ok": True, "mode": "human", "assigned_to": str(agent.id)}
    if taken_from:
        out["taken_over_from"] = taken_from
    return out


async def pause_conversation(
    db: AsyncSession,
    conv_id: str,
    agent: Agent,
    redis=None,
) -> dict:
    """Hold ALL replies on this conversation — Neema stays silent until someone
    resumes (Resume = release back to AI). Idempotent: a double-tap journals
    one pause, notifies once. The dashboard's Pause button used to call
    release() — handing the thread back to the AI, the opposite of pausing —
    because this endpoint simply didn't exist (2026-08-19)."""
    result = await db.execute(select(Conversation).where(Conversation.id == conv_id))
    conv = result.scalar_one_or_none()
    if not conv:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Conversation not found")

    # Same ownership lock as intercept: another person's live conversation
    # can't be paused out from under them — except by the super admin.
    await _refuse_if_held_by_other(db, conv, agent)

    if conv.intercept_mode == InterceptMode.paused:
        return {"id": str(conv.id), "intercept_mode": "paused", "already": True}

    conv.intercept_mode = InterceptMode.paused
    db.add(Intercept(
        conversation_id=conv.id,
        agent_id=agent.id,
        action=InterceptAction.pause,
        note=agent.name,
    ))
    await db.commit()

    if redis:
        try:
            await redis.delete(f"context:{conv.wa_id}")
        except Exception:
            pass
        await _broadcast(redis, str(conv.id), {
            "type":           "intercept_changed",
            "conversationId": str(conv.id),
            "mode":           "paused",
            "eventKind":      "pause",
            "eventAgentName": agent.name,
        })
    return {"id": str(conv.id), "intercept_mode": "paused",
            "assigned_agent_id": (str(conv.assigned_agent_id)
                                  if conv.assigned_agent_id else None)}


async def release_conversation(
    db: AsyncSession,
    conv_id: str,
    agent: Agent,
    redis=None,
) -> dict:
    result = await db.execute(select(Conversation).where(Conversation.id == conv_id))
    conv = result.scalar_one_or_none()
    if not conv:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Conversation not found")

    # Idempotent: a double-tapped Release (or a retry) on a conversation
    # already back with the AI must not journal a second "Released to AI"
    # row or notify the team twice. One click, one release.
    if conv.intercept_mode == InterceptMode.ai:
        return {"id": str(conv.id), "intercept_mode": "ai",
                "assigned_agent_id": None, "already": True}

    # Releasing someone else's chat is the super admin's override; anyone else
    # asks the holder (the dashboard only ever offered it to them).
    await _refuse_if_held_by_other(db, conv, agent)

    conv.intercept_mode    = InterceptMode.ai
    conv.assigned_agent_id = None
    conv.intercept_since   = None

    log = Intercept(
        conversation_id=conv.id,
        agent_id=agent.id,
        action=InterceptAction.release,
        note=agent.name,
    )
    db.add(log)
    await db.commit()

    if redis:
        try:
            await redis.delete(f"context:{conv.wa_id}")
        except Exception:
            pass
        await _broadcast(redis, str(conv.id), {
            "type":            "intercept_changed",
            "conversationId":  str(conv.id),
            "mode":            "ai",
            "assignedAgentId": None,
            "eventKind":       "release",
            "eventAgentName":  agent.name,
        })
        await _broadcast(redis, "agents:all", {
            "event":          "notification",
            "type":           "system",
            "title":          "↩ Released to Neema",
            "body":           f"{agent.name} released conversation with {conv.wa_id} back to Neema",
            "conversationId": str(conv.id),
        })

    return {"ok": True, "mode": "ai"}


async def transfer_conversation(
    db: AsyncSession,
    conv_id: str,
    agent: Agent,
    target_agent_id: str,
    redis=None,
) -> dict:
    result = await db.execute(select(Conversation).where(Conversation.id == conv_id)
                              .with_for_update().execution_options(populate_existing=True))
    conv = result.scalar_one_or_none()
    if not conv:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Conversation not found")

    target_result = await db.execute(
        select(Agent).where(Agent.id == target_agent_id)
    )
    target_agent = target_result.scalar_one_or_none()

    # Handing on someone else's chat is the super admin's override too.
    await _refuse_if_held_by_other(db, conv, agent)

    # The assignment and the hold are one transition. The row and broadcast
    # must agree even when the conversation came directly from the AI queue.
    paused_on_assignment = conv.intercept_mode != InterceptMode.human
    if paused_on_assignment:
        conv.intercept_mode = InterceptMode.human
        conv.intercept_since = datetime.now(timezone.utc)
    conv.assigned_agent_id = target_agent_id
    log = Intercept(
        conversation_id=conv.id,
        agent_id=agent.id,
        action=InterceptAction.transfer,
        # Store "from → to" in the note so the timeline can display it
        note=f"{agent.name} → {target_agent.name if target_agent else target_agent_id}",
    )
    db.add(log)
    await db.commit()

    # The customer is NOT told about a transfer (owner, 2026-11-04: "the
    # customer should not know you have been transferred, unless the person
    # serving the customer finds it worth noting"). The team sees it in the
    # timeline; the new person says so themselves if it helps.

    if redis:
        if paused_on_assignment:
            try:
                await redis.delete(f"context:{conv.wa_id}")
            except Exception:
                logging.getLogger(__name__).warning("Could not clear reply context after assignment", exc_info=True)
        await _broadcast(redis, str(conv.id), {
            "type":              "intercept_changed",
            "conversationId":    str(conv.id),
            "mode":              "human",
            "assignedAgentId":   target_agent_id,
            "assignedAgentName": target_agent.name if target_agent else None,
            "eventKind":         "transfer",
            "eventAgentName":    target_agent.name if target_agent else None,
            "eventNote":         log.note,
        })

    return {"ok": True, "transferred_to": target_agent_id}


async def record_escalation(
    db: AsyncSession,
    conv_id: str,
    reason: str,
    redis=None,
) -> None:
    """
    Write an `escalated` Intercept row (no agent — AI-triggered).
    Also write a follow-up `flag` row to mark the conversation Needs Attention.
    Called from messaging when the AI cannot satisfy the customer.

    Intercept rows are timestamped 1 second after the most recent inbound
    message so they always sort below it in the conversation thread.
    """
    from sqlalchemy import select as _select
    from app.models.message import Message as _Message, MsgDirection as _MsgDir
    from datetime import timedelta

    # Find the timestamp of the most recent inbound message for this conv
    msg_result = await db.execute(
        _select(_Message)
        .where(
            _Message.conversation_id == conv_id,
            _Message.direction == _MsgDir.inbound,
        )
        .order_by(_Message.created_at.desc())
        .limit(1)
    )
    last_inbound = msg_result.scalar_one_or_none()

    # Pin the intercept row 1s after the triggering inbound message so it
    # always renders below it in the thread regardless of clock skew.
    anchor = (
        last_inbound.created_at + timedelta(seconds=1)
        if last_inbound and last_inbound.created_at
        else datetime.now(timezone.utc)
    )

    esc_log = Intercept(
        conversation_id=conv_id,
        agent_id=None,
        action=InterceptAction.escalated,
        note=reason,
        created_at=anchor,
    )
    db.add(esc_log)

    flag_log = Intercept(
        conversation_id=conv_id,
        agent_id=None,
        action=InterceptAction.flag,
        created_at=anchor + timedelta(milliseconds=1),
    )
    db.add(flag_log)

    await db.commit()

    if redis:
        # Broadcast to the conversation thread so the escalation pill appears inline
        await _broadcast(redis, str(conv_id), {
            "type":           "intercept_changed",
            "conversationId": str(conv_id),
            "eventKind":      "escalated",
            "eventReason":    reason,
        })
        # Broadcast to agents:all so the notification bell receives it
        await _broadcast(redis, "agents:all", {
            "event":          "notification",
            "type":           "intercept",
            "title":          "🤖 Neema escalated",
            "body":           reason,
            "conversationId": str(conv_id),
        })


async def _latest_inbound(db: AsyncSession, conv_id) -> Message | None:
    return (await db.execute(
        select(Message)
        .where(Message.conversation_id == conv_id, Message.direction == MsgDirection.inbound)
        .order_by(Message.created_at.desc()).limit(1)
    )).scalar_one_or_none()


# ── Meta / WhatsApp messaging windows ────────────────────────────────────────
# Both platforms shut free-form replies 24h after the customer's last message.
# Messenger/Instagram then allow a HUMAN AGENT (a real person, never the AI) a
# further 7 days under the HUMAN_AGENT tag. WhatsApp has no equivalent — outside
# 24h only an approved template may go out.
WINDOW_HOURS = 24
HUMAN_AGENT_DAYS = 7


async def messaging_window(db: AsyncSession, conv: Conversation) -> dict:
    """What a human may send on this conversation right now.

    mode:
      "open"        — inside 24h, free-form is fine
      "human_agent" — 24h gone, but a person may still reply for 7 days (Meta DMs)
      "closed"      — nothing free-form will be accepted; template or wait
      "n/a"         — comment threads / web chat: no window applies
    """
    from datetime import timedelta
    channel = conv.channel or "whatsapp"
    if channel == "facebook":                 # public comment edge — no DM window
        return {"mode": "n/a", "channel": channel}
    if channel == "tiktok":
        from app.services import tiktok_native
        if not await tiktok_native.native_live(db):
            # ManyChat-relay era: no push API at all — nothing the inbox
            # composes can be delivered from here.
            return {"mode": "closed", "channel": channel,
                    "reason": "TikTok has no send API — reply from ManyChat Live Chat "
                              "(or the TikTok app); Neema answers inside the ManyChat flow."}
        # Native era: TikTok gives 48h from the customer's last message —
        # then only they can reopen the thread (no templates, no human-agent
        # extension like Meta's).
        last = await _latest_inbound(db, conv.id)
        last_at = getattr(last, "created_at", None)
        if last_at is None:
            return {"mode": "closed", "channel": channel, "last_inbound_at": None,
                    "expires_at": None, "reason": "no inbound message yet"}
        if last_at.tzinfo is None:
            last_at = last_at.replace(tzinfo=timezone.utc)
        from datetime import timedelta as _td
        expires = last_at + _td(hours=48)
        open_now = datetime.now(timezone.utc) < expires
        return {"mode": "open" if open_now else "closed", "channel": channel,
                "last_inbound_at": last_at.isoformat(), "expires_at": expires.isoformat(),
                "reason": "" if open_now else
                          "TikTok's 48h window closed — the customer must message first."}

    last = await _latest_inbound(db, conv.id)
    last_at = getattr(last, "created_at", None)
    if last_at is not None and last_at.tzinfo is None:
        last_at = last_at.replace(tzinfo=timezone.utc)
    if channel == "whatsapp" and not conv.wa_id and account_id(conv.external_id):
        from app.services.call_log import last_inbound_whatsapp_call
        called_at = await last_inbound_whatsapp_call(db, conv.external_id)
        if called_at and (last_at is None or called_at > last_at):
            last_at = called_at
    if last_at is None:
        # Never heard from them: WhatsApp needs a template, Meta needs an opt-in.
        return {"mode": "closed", "channel": channel, "last_inbound_at": None,
                "expires_at": None, "reason": "no inbound message yet"}
    now = datetime.now(timezone.utc)
    expires = last_at + timedelta(hours=WINDOW_HOURS)
    human_until = last_at + timedelta(days=HUMAN_AGENT_DAYS)
    is_meta_dm = channel in ("messenger", "instagram")

    # The 7-day human-agent lane exists only once Meta has APPROVED the app
    # for the HUMAN_AGENT tag (App Review). Promising it before then produced
    # a banner that said "you can still reply" over a send that always failed
    # with (#100) — the UI must tell the truth the flag knows.
    from app.core.config import settings
    approval = settings.meta_human_agent_approved
    refused = False
    if is_meta_dm and expires <= now < human_until and approval:
        from app.services.meta_send import shared_human_agent_refused, page_of_contact
        page_id = await page_of_contact(channel, conv.external_id or conv.wa_id)
        refused = await shared_human_agent_refused(page_id)
        approval = approval and not refused
    if now < expires:
        mode = "open"
    elif is_meta_dm and now < human_until and approval:
        mode = "human_agent"
    else:
        mode = "closed"

    pending = (mode == "closed" and is_meta_dm and now < human_until
               and not approval)
    return {
        "mode": mode,
        "channel": channel,
        "last_inbound_at": last_at.isoformat(),
        "expires_at": expires.isoformat(),
        "human_agent_until": human_until.isoformat() if is_meta_dm else None,
        "reason": (
            "" if mode == "open" else
            "24h window closed — sending as a human agent (Meta allows 7 days)"
            if mode == "human_agent" else
            ("24h window closed — Meta refused this Page's Human Agent request. "
             "Verify the app's Human Agent approval before retrying.")
            if refused else
            ("24h window closed — Meta hasn't yet approved this app for the "
             "Human Agent allowance (App Review). Until approval, only the "
             "customer's next message reopens the thread.")
            if pending else
            "Outside the messaging window — an approved template is the only way in"
        ),
    }


async def _deliver_agent_reply(db: AsyncSession, conv: Conversation, text: str,
                               quoted: "Message | None" = None) -> str | None:
    """Send a human reply on the conversation's channel, raising on failure.
    Returns the sent message's wamid (WhatsApp only) so the outbound row can
    carry it and be reply-quotable by the customer later.

    A Facebook/Instagram COMMENT conversation must reply on the COMMENT edge —
    the commenter may have no open DM thread, and a Send-API DM to them 400s
    (that was the 500). FB comments live on their own `facebook` channel; IG
    comments carry `comment_context`. Everything else (Messenger/IG DMs,
    WhatsApp) uses the normal transport.

    `quoted` is the message being replied to: on WhatsApp we pass its platform id
    as the native reply context so the customer sees the quote."""
    channel = conv.channel or "whatsapp"
    target = await _comment_target(db, conv, quoted)
    if target is not None:
        comment_id, page_id = target
        from app.services.meta_send import reply_to_comment
        # Instagram replies on a different edge (/replies) than Facebook
        # (/comments) — pass the channel or an IG comment reply 400s.
        page = {"page_id": page_id} if page_id else {}
        provider_id = await reply_to_comment(comment_id, text, channel=channel, **page)
        # WHICH comment this answered, for the caller's record (a transient
        # mark on the loaded row; never a column)
        try:
            conv._replied_comment_id = comment_id
            conv._replied_comment_page = page_id
        except Exception:
            pass
        return provider_id
    context_wamid = None
    if channel not in META_CHANNELS and quoted is not None:
        context_wamid = getattr(quoted, "waba_msg_id", None)   # customer's wamid, if we have it
    win = await messaging_window(db, conv)
    # Past 24h a Meta DM only goes out under the HUMAN_AGENT tag. This path is
    # human-only by definition, so claiming it is honest — and it's the whole
    # difference between "can't reply for 6 more days" and answering now.
    page = {}
    if channel in ("messenger", "instagram"):
        if win.get("mode") not in ("open", "human_agent"):
            raise RuntimeError(win.get("reason") or "The Meta messaging window is closed")
        from app.services.meta_send import page_of_contact
        page_id = await page_of_contact(channel, conv.external_id or conv.wa_id)
        conv._sent_meta_page_id = page_id
        page = {"page_id": page_id} if page_id else {}
    return await send_to_channel(channel, conv.external_id or conv.wa_id, text,
                                 context_wamid=context_wamid,
                                 human_agent=(win.get("mode") == "human_agent"), **page)


async def _comment_target(db: AsyncSession, conv: Conversation,
                          quoted: "Message | None" = None) -> "tuple[str, str | None] | None":
    """(comment id, page id) when a colleague's send on this conversation must go
    under a COMMENT rather than into a DM — the rule `_deliver_agent_reply`
    has applied to text since the original comment 500; photos follow it too
    (2026-12-07). None means the normal transport (a DM, WhatsApp)."""
    channel = conv.channel or "whatsapp"
    latest_in = await _latest_inbound(db, conv.id)
    has_ctx = bool(getattr(latest_in, "comment_context", None))
    comment_id = getattr(latest_in, "waba_msg_id", None) if latest_in else None
    # THE COMMENT THE COLLEAGUE CHOSE (fourth review): when they replied to a
    # particular comment in the thread, the public reply goes under THAT one
    # — not under whatever the person wrote last — and that one is resolved.
    if quoted is not None and getattr(quoted, "waba_msg_id", None) \
            and str(getattr(getattr(quoted, "direction", None), "value",
                            getattr(quoted, "direction", ""))) == "inbound" \
            and (channel == "facebook" or getattr(quoted, "comment_context", None)):
        comment_id = quoted.waba_msg_id
    win = await messaging_window(db, conv)
    dm_possible = win.get("mode") in ("open", "human_agent")
    # DM FIRST (the Mukami fix, 2026-08-19): a MESSENGER/IG thread that was
    # opened by a comment funnel carries comment_context on its mirrored
    # inbound — the old `has_ctx → comment edge` rule sent the human's typed
    # reply to the PUBLIC comment on the post instead of into the DM they were
    # typing in, and the thread showed nothing. When a DM window is open, the
    # DM is the door. The comment edge remains for the `facebook` channel
    # (which IS the comment thread) and for commenters with no DM open at all
    # (a Send-API DM to them 400s — the original 500 this guard fixed).
    # Messenger is a private channel even if the customer's first contact was
    # a public post. Closing its DM window must never send the typed reply publicly.
    is_comment = (channel == "facebook") or (channel == "instagram" and has_ctx and not dm_possible)
    if not (is_comment and comment_id):
        return None
    source = quoted if quoted is not None and getattr(quoted, "waba_msg_id", None) == comment_id else latest_in
    page_id = (getattr(source, "comment_context", None) or {}).get("page_id")
    return str(comment_id), page_id


_REPLY_ID_TTL = 600


async def _claim_reply_id(redis, conv_id, client_msg_id):
    """None (no id, or no Redis — send as before), the Redis key this request
    now owns, or — for a repeat — the first request's result (a dict). A
    repeat that arrives while the first is still sending gets a 409."""
    if not client_msg_id or redis is None:
        return None
    key = f"reply:once:{conv_id}:{str(client_msg_id)[:80]}"
    try:
        if await redis.set(key, "pending", nx=True, ex=_REPLY_ID_TTL):
            return key
        prior = await redis.get(key)
    except Exception:
        return None     # Redis down: fail open, send as before
    if isinstance(prior, bytes):
        prior = prior.decode()
    if prior and prior != "pending":
        import json
        try:
            return json.loads(prior)
        except ValueError:
            pass
    from fastapi import HTTPException
    raise HTTPException(status_code=409, detail="That message is already being sent")


async def _release_reply_id(redis, key):
    """Delivery failed: the same id may try again."""
    if key and redis is not None:
        try:
            await redis.delete(key)
        except Exception:
            pass


async def _remember_reply_id(redis, key, result: dict):
    if key and redis is not None:
        import json
        try:
            await redis.set(key, json.dumps(result), ex=_REPLY_ID_TTL)
        except Exception:
            pass


# The last AI draft offered to a person on this thread (generate-draft, the
# copilot banner). A send that matches it word for word is Neema's text, not
# the team's — marked on the row so the house voice never learns her own words
# back as "how the team speaks" (owner, 2026-10-30).
DRAFT_KEY = "draft:last:{}"
DRAFT_TTL = 24 * 3600


def _same_words(a: str, b: str) -> bool:
    return " ".join((a or "").split()) == " ".join((b or "").split())


async def remember_draft(redis, conv_id, draft: str) -> None:
    """Best-effort: a draft that can't be remembered is only unmarked."""
    if redis is None or not (draft or "").strip():
        return
    try:
        await redis.set(DRAFT_KEY.format(conv_id), draft, ex=DRAFT_TTL)
    except Exception:
        pass


async def _draft_origin(redis, conv_id, sent: str) -> str | None:
    """'unchanged' / 'edited' when a draft was offered on this thread, else
    None. The draft is used once: the next message is the person's own."""
    if redis is None:
        return None
    try:
        key = DRAFT_KEY.format(conv_id)
        draft = await redis.get(key)
        if draft is None:
            return None
        await redis.delete(key)
        draft = draft.decode() if isinstance(draft, bytes) else str(draft)
        return "unchanged" if _same_words(draft, sent) else "edited"
    except Exception:
        return None


async def send_agent_reply(
    db: AsyncSession,
    conv_id: str,
    agent: Agent,
    text: str,
    redis=None,
    reply_to_id: str | None = None,
    original_text: str | None = None,
    original_lang: str | None = None,
    client_msg_id: str | None = None,
) -> dict:
    result = await db.execute(select(Conversation).where(Conversation.id == conv_id))
    conv = result.scalar_one_or_none()
    if not conv:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Conversation not found")

    if conv.channel == "sms":
        from fastapi import HTTPException
        raise HTTPException(status_code=400,
                            detail="SMS is receive-only — Neema cannot send SMS. "
                                   "Reach this customer on WhatsApp or by phone.")

    # Resolve the quoted message (for native WhatsApp reply-context + thread render).
    quoted = None
    if reply_to_id:
        quoted = (await db.execute(
            select(Message).where(Message.id == reply_to_id,
                                  Message.conversation_id == conv.id))).scalar_one_or_none()

    # ── Ownership lock ────────────────────────────────────────────────────────
    # Only the holder may reply — or the super admin, whose reply takes the
    # chat over first (noted in the timeline, the team told).
    await _refuse_if_held_by_other(db, conv, agent)
    await _takeover_if_needed(db, conv_id, conv, agent, redis)

    # One send per request id. A client that retries after a lost answer, or
    # a double tap, sends the same client_msg_id: the second request gets the
    # first one's result instead of a second copy to the customer.
    idem = await _claim_reply_id(redis, conv.id, client_msg_id)
    if isinstance(idem, dict):
        return idem

    # Deliver first; only persist the outbound if it actually went out. A send
    # failure returns a clean error (not a 500) so the inbox can surface it.
    unknown = False
    try:
        wamid = await _deliver_agent_reply(db, conv, text, quoted=quoted)
    except SendOutcomeUnknown:
        # The provider may have accepted it; persist an unconfirmed attempt and
        # retain the request id rather than encouraging a duplicate.
        unknown = True
        wamid = None
    except Exception as exc:
        await _release_reply_id(redis, idem)
        import logging
        logging.getLogger("neema.inbox").warning(
            "agent reply delivery failed for conv %s (%s): %s",
            conv.id, conv.channel, exc)
        # A HUMAN's failed send is a delivery failure too — it must reach
        # /api/health and the hourly self-check with its real kind (a dead
        # page token looked like a once-an-hour blip because only AI-turn
        # sends were counted, 2026-08-19).
        try:
            from app.services.agent_health import record_turn_failure
            await record_turn_failure(redis, conv.wa_id or conv.external_id or "?", exc)
        except Exception:
            pass
        from app.services.messaging import WhatsAppSendError
        why = exc.for_staff() if isinstance(exc, WhatsAppSendError) else str(exc)[:200]
        return {"ok": False, "error": f"Couldn't send the reply: {why}"}

    # It went out — the mirror of the failure above. A human's send proves a
    # rejected page/WABA token is alive again just as well as an AI turn does.
    try:
        from app.services.agent_health import record_turn_success
        if not unknown:
            await record_turn_success(redis)
    except Exception:
        pass
    # A colleague has spoken (audit §7, 2026-11-05): whatever the team owed
    # this customer is now theirs to judge — the open availability check is
    # closed, and Neema's pending sales nudges on this thread are withdrawn
    # so a person's answer is never followed by an automated one.
    try:
        from app.services.deals import clear_team_check
        from app.services.actions import withdraw_routine
        if not unknown:
            await clear_team_check(db, conv.id, by=f"agent:{agent.id}")
            await withdraw_routine(db, conv.id, why="a colleague replied")
    except Exception as exc:
        import logging
        logging.getLogger("neema.inbox").info("post-reply housekeeping skipped: %s", exc)

    q_sender = None
    if quoted is not None:
        q_sender = quoted.sender.value if hasattr(quoted.sender, "value") else str(quoted.sender)
    # What the person typed (the English original under a translation) is what
    # is compared with the draft they were offered.
    origin = await _draft_origin(redis, conv.id, (original_text or "").strip() or text)
    _replied = getattr(conv, "_replied_comment_id", None)
    _replied = str(_replied) if isinstance(_replied, (str, int)) and _replied else None
    _page = getattr(conv, "_replied_comment_page", None) if _replied else None
    comment_context = {"reply_to": _replied} if _replied else None
    if comment_context and _page:
        comment_context["page_id"] = _page
    wamid = normalize_provider_message_id(wamid)
    raw_meta = {"from_ai_draft": origin} if origin else {}
    if conv.channel in ("messenger", "instagram") and not _replied:
        raw_meta = meta_delivery_metadata(getattr(conv, "_sent_meta_page_id", None), wamid, raw_meta)
    elif wamid and not legacy_provider_message_id(wamid):
        raw_meta["provider_message_id"] = wamid
    if unknown:
        raw_meta["delivery"] = {"status": "unknown"}
    msg = Message(
        wa_id=conv.wa_id,
        external_id=conv.external_id,
        conversation_id=conv.id,
        person_id=conv.person_id,
        channel=conv.channel or "whatsapp",
        direction=MsgDirection.outbound,
        sender=MsgSender.human_agent,
        text=text,
        agent_id=agent.id,
        waba_msg_id=legacy_provider_message_id(wamid),
        reply_to_id=(quoted.id if quoted is not None else None),
        reply_to_text=((quoted.text or "")[:200] if quoted is not None else None),
        reply_to_sender=q_sender,
        # Reply-box translate toggle: `text` above is what the customer got
        # (their language); this keeps the human's English original so the
        # thread's gray reading-glass line renders under the sent bubble.
        translated_text=((original_text or "").strip() or None),
        translated_from=((original_lang or "").strip()[:24] or None),
        raw_meta=raw_meta or None,
        # A public reply names the comment it answers, as Neema's own do —
        # the thread shows it under that comment, and that comment (only
        # that one) stops waiting for an answer (services/comment_catchup).
        comment_context=comment_context,
    )
    if _replied:
        try:
            from app.services import comment_catchup
            await comment_catchup.staff_replied(redis, conv.channel or "", conv.external_id or "",
                                                _replied)
        except Exception:
            pass
    # It went out. From here nothing may report a failed send: a DB hiccup
    # answered as an error made the agent press Send again and the customer
    # got the message twice. A record that won't save is logged loudly and
    # answered as sent-but-unsaved.
    saved = True
    try:
        if conv.channel == "facebook" and _replied and _page and wamid:
            from app.services.facebook_reply_edits import initial_text
            corrected = await initial_text(db, redis, _page, _replied, wamid, text)
            if corrected != text:
                text = msg.text = corrected
                msg.translated_text = msg.translated_from = None
        db.add(msg)
        conv.last_message_at = datetime.now(timezone.utc)
        conv.last_message_preview = text[:100]
        await db.commit()
        await db.refresh(msg)
    except Exception as exc:
        saved = False
        import logging
        logging.getLogger("neema.inbox").error(
            "agent reply DELIVERED but not saved for conv %s (wamid %s): %s",
            conv.id, wamid, exc)
        try:
            await db.rollback()
        except Exception:
            pass

    reply_to = None
    if quoted is not None:
        reply_to = {"id": str(quoted.id), "text": msg.reply_to_text, "sender": q_sender}

    if redis:
        await _broadcast(redis, str(conv.id), {
            "type": "new_message",
            "conversationId": str(conv.id),
            # The saved row's id and its sender's name: the console matches the
            # live event to the message the send itself returned, instead of
            # drawing a second, nameless "AGENT" bubble (owner, 2026-10-27).
            "id": (str(msg.id) if saved and msg.id else None),
            "agentName": getattr(agent, "name", None),
            "sender": "human_agent",
            "text": text,
            "replyTo": reply_to,
            "translation": ((original_text or "").strip() or None),
            "translatedFrom": ((original_lang or "").strip() or None),
        })

    result = {
        "id": str(msg.id) if saved and msg.id else None,
        "direction": "outbound",
        "sender": "human_agent",
        "text": text,
        "reply_to": reply_to,
        "created_at": (msg.created_at.isoformat() if saved and msg.created_at
                       else datetime.now(timezone.utc).isoformat()),
    }
    if not saved:
        result["saved"] = False
    if raw_meta.get("delivery"):
        result["delivery"] = raw_meta["delivery"]
    await _remember_reply_id(redis, idem, result)
    return result


async def approve_draft(
    db: AsyncSession,
    conv_id: str,
    agent: Agent,
    text: str | None = None,
    redis=None,
) -> dict:
    result = await db.execute(select(Conversation).where(Conversation.id == conv_id))
    conv = result.scalar_one_or_none()
    if not conv:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Conversation not found")

    dr = await db.execute(
        select(Intercept)
        .where(Intercept.conversation_id == conv_id)
        .where(Intercept.ai_reply_held.isnot(None))
        .order_by(Intercept.created_at.desc())
        .limit(1)
    )
    intercept = dr.scalar_one_or_none()
    original = intercept.ai_reply_held if intercept else ""
    if not text:
        text = original
    # ONE TAP, ONE MESSAGE (audit H13, 2026-11-23): a double tap sent the
    # draft twice. The same draft for the same chat is sent once.
    if redis is not None:
        try:
            import hashlib as _hl
            _once = "approve:once:%s:%s" % (conv_id, _hl.sha1((text or "").encode()).hexdigest()[:16])
            if not await redis.set(_once, "1", nx=True, ex=60):
                from fastapi import HTTPException
                raise HTTPException(status_code=409, detail="that draft is already being sent — check the thread")
        except Exception as _exc:
            if _exc.__class__.__name__ == "HTTPException":
                raise

    # Learning loop (plan D1): an edited draft is a lesson — the diff between
    # what Neema wrote and what the human actually sent feeds the weekly
    # distillation of rule proposals.
    if original and text and text.strip() != original.strip():
        try:
            from app.models.agent_feedback import AgentFeedback
            db.add(AgentFeedback(conversation_id=conv.id,
                                 draft=original, sent=text))
        except Exception:
            pass

    if not text:
        from fastapi import HTTPException
        raise HTTPException(status_code=422, detail="No draft text found to approve")

    # A human read this draft and chose to send it — that makes it a human
    # agent's reply, entitled to Meta's 7-day HUMAN_AGENT window just like a
    # typed one. Before this, approving a held draft on a thread older than a
    # day failed with (#10) while the very same words, typed by hand, went out.
    win = await messaging_window(db, conv)
    page_id = None
    if conv.channel in ("messenger", "instagram"):
        if win.get("mode") not in ("open", "human_agent"):
            from fastapi import HTTPException
            raise HTTPException(status_code=409, detail=win.get("reason") or "The Meta messaging window is closed")
        from app.services.meta_send import page_of_contact
        page_id = await page_of_contact(conv.channel, conv.external_id or conv.wa_id)
    unknown = False
    try:
        wamid = await send_to_channel(conv.channel or "whatsapp", conv.external_id or conv.wa_id, text,
                                      human_agent=(win.get("mode") == "human_agent"),
                                      **({"page_id": page_id} if page_id else {}))
    except SendOutcomeUnknown:
        unknown = True
        wamid = None
    except Exception as exc:
        from fastapi import HTTPException
        raise HTTPException(status_code=502, detail=f"Couldn't send the approved reply: {str(exc)[:180]}") from exc
    wamid = normalize_provider_message_id(wamid)
    raw_meta = (meta_delivery_metadata(page_id, wamid) if conv.channel in ("messenger", "instagram") else {})
    if unknown:
        raw_meta["delivery"] = {"status": "unknown"}

    msg = Message(
        wa_id=conv.wa_id,
        external_id=conv.external_id,
        conversation_id=conv.id,
        person_id=conv.person_id,
        channel=conv.channel or "whatsapp",
        direction=MsgDirection.outbound,
        sender=MsgSender.ai,
        text=text,
        agent_id=agent.id,
        waba_msg_id=legacy_provider_message_id(wamid),
        raw_meta=raw_meta or None,
    )
    db.add(msg)

    log = Intercept(
        conversation_id=conv.id,
        agent_id=agent.id,
        action=InterceptAction.approve_draft,
        agent_reply_sent=text,
    )
    db.add(log)

    conv.last_message_at = datetime.now(timezone.utc)
    conv.last_message_preview = text[:100]

    await db.commit()
    await db.refresh(msg)

    if redis:
        await _broadcast(redis, str(conv.id), {
            "type": "new_message",
            "conversationId": str(conv.id),
            "sender": "ai",
            "text": text,
        })

    return {
        "id": str(msg.id),
        "direction": "outbound",
        "sender": "ai",
        "text": text,
        "created_at": msg.created_at.isoformat() if msg.created_at else None,
        "delivery": raw_meta.get("delivery"),
    }


# ── Media ──────────────────────────────────────────────────────────────────────

async def send_agent_media(
    db: AsyncSession,
    conv_id: str,
    agent: Agent,
    media_url: str,
    media_type: str,
    caption: str | None,
    filename: str | None,
    redis=None,
) -> dict:
    """Send an image / document / video / audio to the customer via WABA.

    `media_url` is stored unsigned (a client may hand back a link it was
    given, signature and all); the send to Meta signs it with the long
    lifetime, the response with the dashboard one (core/media_urls)."""
    from app.core.media_urls import canonical_media_url, sign_media_url
    media_url = canonical_media_url(media_url)
    result = await db.execute(select(Conversation).where(Conversation.id == conv_id))
    conv = result.scalar_one_or_none()
    if not conv:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Conversation not found")

    channel = conv.channel or "whatsapp"
    if channel == "sms":
        from fastapi import HTTPException
        raise HTTPException(status_code=400,
                            detail="SMS is receive-only — Neema cannot send SMS.")
    # Photos follow the same rule as text: the holder, or the super admin
    # (whose send takes the chat over first).
    await _refuse_if_held_by_other(db, conv, agent)
    await _takeover_if_needed(db, conv_id, conv, agent, redis)
    from fastapi import HTTPException
    comment_context = None
    raw_meta = None
    provider_id = None
    try:
        target = await _comment_target(db, conv) if channel in META_CHANNELS else None
        if target is not None:
            # A COMMENT thread (owner, 2026-12-07: "upload-media → 500" on a
            # photo sent in a Facebook comment thread). The commenter may have
            # no DM open, and a Send-API DM to them is refused — the same 500
            # text replies were cured of. The photo goes under the comment,
            # as text does; only a photo can.
            if media_type != "image":
                raise HTTPException(
                    status_code=400,
                    detail="Only a photo can go under a comment. Send this file in a "
                           "Messenger or WhatsApp chat instead.")
            comment_id, page_id = target
            from app.services.meta_send import reply_to_comment_with_photo
            await reply_to_comment_with_photo(comment_id, media_url, caption, page_id=page_id,
                                              channel=channel)
            comment_context = {"reply_to": comment_id, **({"page_id": page_id} if page_id else {})}
        elif channel in META_CHANNELS:
            # Messenger / Instagram / Facebook DM — send via the Meta Send API
            # (attachment by URL), acting as the page that owns this contact.
            from app.services.meta_send import send_meta_media, page_of_contact, MetaCaptionFailure
            recipient = conv.external_id or conv.wa_id
            page_id = await page_of_contact(channel, recipient)
            # Past 24h the attachment needs the HUMAN_AGENT tag exactly like text —
            # this is a person sending, so claiming it is honest (the banner already
            # promises "you can still reply as a human agent"; the photo must keep
            # that promise too).
            win = await messaging_window(db, conv)
            if win.get("mode") not in ("open", "human_agent"):
                raise HTTPException(status_code=409, detail=win.get("reason") or "The Meta messaging window is closed")
            try:
                provider_id = await send_meta_media(recipient, media_type, media_url, caption, page_id=page_id,
                                                   human_agent=(win.get("mode") == "human_agent"))
                raw_meta = meta_delivery_metadata(page_id, provider_id)
            except MetaCaptionFailure as exc:
                provider_id = exc.provider_id
                raw_meta = meta_delivery_metadata(page_id, provider_id)
                raw_meta["caption_delivery"] = {"status": "unknown" if exc.caption_unknown else "failed"}
                raw_meta["attempted_caption"] = caption
                caption = None  # Do not display the unsent text as part of an accepted photo.
            except SendOutcomeUnknown:
                raw_meta = meta_delivery_metadata(page_id, None)
                if caption:
                    raw_meta["caption_delivery"] = {"status": "failed"}
                    raw_meta["attempted_caption"] = caption
                    caption = None
        else:
            recipient = conv.wa_id or conv.external_id
            await _send_waba_media(recipient, media_type, media_url, caption, filename)
    except HTTPException:
        raise
    except Exception as exc:
        # A refused send is the provider's answer, not a crash: the inbox shows
        # why (it read "upload-media → 500: Internal Server Error"), and the
        # failure is counted like a colleague's failed text.
        import logging
        logging.getLogger("neema.inbox").warning(
            "agent media delivery failed for conv %s (%s): %s", conv.id, channel, exc)
        try:
            from app.services.agent_health import record_turn_failure
            await record_turn_failure(redis, conv.wa_id or conv.external_id or "?", exc)
        except Exception:
            pass
        raise HTTPException(status_code=502, detail=f"Couldn't send the {media_type}: {str(exc)[:200]}")

    preview = caption or filename or f"[{media_type}]"
    msg = Message(
        wa_id=conv.wa_id,
        external_id=conv.external_id,
        conversation_id=conv.id,
        person_id=conv.person_id,
        channel=conv.channel or "whatsapp",
        direction=MsgDirection.outbound,
        sender=MsgSender.human_agent,
        text=preview,
        media_type=media_type,
        media_url=media_url,
        agent_id=agent.id,
        comment_context=comment_context,
        waba_msg_id=legacy_provider_message_id(provider_id),
        raw_meta=raw_meta,
    )
    db.add(msg)
    conv.last_message_at = datetime.now(timezone.utc)
    conv.last_message_preview = preview[:100]
    await db.commit()
    await db.refresh(msg)

    if redis:
        await _broadcast(redis, str(conv.id), {
            "type": "new_message",
            "conversationId": str(conv.id),
            "sender": "human_agent",
            "text": preview,
            "mediaType": media_type,
            "mediaUrl": media_url,
        })

    return {
        "id": str(msg.id),
        "direction": "outbound",
        "sender": "human_agent",
        "media_type": media_type,
        "media_url": sign_media_url(media_url),
        "text": caption,
        "created_at": msg.created_at.isoformat() if msg.created_at else None,
        "meta": raw_meta,
    }


async def _send_waba_media(
    wa_id: str,
    media_type: str,
    media_url: str,
    caption: str | None,
    filename: str | None,
) -> None:
    """Send a media message via the WhatsApp Business API using a public link URL."""
    import httpx, logging
    from app.core.config import settings

    url = (
        f"https://graph.facebook.com/{settings.waba_api_version}"
        f"/{settings.waba_phone_number_id}/messages"
    )

    from app.core.media_urls import sign_for_meta
    media_obj: dict = {"link": sign_for_meta(media_url)}
    if caption:
        media_obj["caption"] = caption
    if filename and media_type == "document":
        media_obj["filename"] = filename

    payload = {
        "messaging_product": "whatsapp",
        **recipient_field(wa_id),
        "type": media_type,
        media_type: media_obj,
    }

    async with httpx.AsyncClient() as client:
        resp = await client.post(
            url,
            headers={"Authorization": f"Bearer {settings.waba_token}"},
            json=payload,
            timeout=30.0,
        )
        if not resp.is_success:
            logging.error(f"WABA media error {resp.status_code}: {resp.text}")
            resp.raise_for_status()

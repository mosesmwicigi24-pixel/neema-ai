from uuid import UUID
from pydantic import BaseModel, Field, PositiveInt

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile, File, Form
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, func, delete, or_, null, tuple_
from app.core import money
from app.core.config import settings
from app.core.media_urls import sign_media_url
from app.core.permissions import permissions_of, requires
from app.database import get_db
from app.models.conversation import Conversation, InterceptMode
from app.models.message import Message
from app.models.agent import Agent
from app.models.user import User
from app.models.person import Person, Identity
from app.models.call import Call  # noqa: F401 — register the mapper at boot
from app.models.client_crash import ClientCrash
from app.models.push_device import PushDevice
from app.models.parish import Parish  # noqa: F401 — Person.parish_id FK needs the table registered
from app.models.demand_signal import DemandSignal  # noqa: F401 — register at boot
from app.models.intercept import Intercept, InterceptAction
from app.schemas.conversation import ConversationListItem, InterceptRequest
from app.services.conversation import (
    intercept_conversation, release_conversation,
    transfer_conversation, send_agent_reply, approve_draft, send_agent_media,
    TAKEOVER_PREFIX,
)
from app.services import translate as translate_svc
from app.services.inbound_kinds import public_meta
from app.services import comment_private_replies, voice_notes
import jwt
import logging
from app.core.security import decode_token
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials

router = APIRouter()
_log = logging.getLogger("neema.admin")

# Most recent messages returned when a chat is opened. The inbox renders every
# message into the DOM (no virtualisation), and the thread query was unbounded,
# so one long-running customer could freeze the tab. 500 is far above a normal
# sales conversation — an agent never notices the ceiling, but the pathological
# case can no longer hang the page.
THREAD_LIMIT = 500


def _parse_before(before: str | None):
    """ISO timestamp → aware datetime, or None on anything unparseable — a bad
    cursor must degrade to 'first page', never to a 500."""
    if not before:
        return None
    try:
        from datetime import datetime
        return datetime.fromisoformat(str(before).replace("Z", "+00:00"))
    except Exception:
        return None


def _shape_messages_into(thread: list, msgs, agent_name_map: dict, private_replies=None) -> None:
    """One message row → one thread item (shared by page one and older pages).
    Quoted messages resolve within the same fetched page — an older page's
    quote of a still-older message falls back to its cached text, no join."""
    from app.services.payment_reports import staff_marked
    _by_id = {str(m.id): m for m in msgs}
    for m in msgs:
        _q = _by_id.get(str(m.reply_to_id)) if getattr(m, "reply_to_id", None) else None
        private = (private_replies or {}).get(str(m.id))
        thread.append({
            **({"private_reply": private} if private else {}),
            "id":            str(m.id),
            "type":          "message",
            "direction":     m.direction,
            "sender":        m.sender,
            "text":          m.text,
            "translation":     translate_svc.translation_for(m),
            "translated_from": getattr(m, "translated_from", None),
            # A voice note's transcription (services/voice_notes): the status,
            # the spoken language, and — when it failed or heard nothing — why.
            "transcript_status": getattr(m, "transcript_status", None),
            "transcript_lang":   getattr(m, "transcript_lang", None),
            "transcript_note":   voice_notes.note_for(m),
            "isNote":        m.media_type == "note",
            "agent_name":    agent_name_map.get(str(m.agent_id)) if m.agent_id else None,
            "created_at":    m.created_at.isoformat() if m.created_at else None,
            "media_type":    m.media_type if m.media_type != "note" else None,
            "media_id":      m.media_id,
            # Signed at read time — the row keeps the unsigned URL (core/media_urls).
            "media_url":     sign_media_url(m.media_url),
            "media_caption": m.media_caption,
            "mime_type":     m.mime_type,
            "filename":      m.filename,
            "comment_context": m.comment_context,
            # What a non-plain message IS (location, contact, reaction, call
            # permission, unsupported + Meta's error …) — minus the redacted
            # payload copy, which stays in the database.
            "staff_payment_report": staff_marked(m),
            "meta": public_meta(getattr(m, "raw_meta", None)),
            "reply_to": ({"id": str(m.reply_to_id), "text": m.reply_to_text,
                          "sender": m.reply_to_sender,
                          "media_type": (_q.media_type if _q and _q.media_type != "note" else None),
                          "media_url": (sign_media_url(_q.media_url)
                                        if _q and _q.media_type != "note" else None)}
                         if getattr(m, "reply_to_id", None) else None),
        })

async def _private_replies_for_page(db, agent, conv_id, msgs) -> tuple[dict, list]:
    from app.models.message import MsgDirection, MsgSender

    sources = {m.waba_msg_id: m for m in msgs if comment_private_replies.entry(m)}
    anchors = {}
    for m in msgs:
        context = getattr(m, "comment_context", None) or {}
        if (getattr(m, "channel", None) == "facebook" and m.direction == MsgDirection.outbound
                and m.sender == MsgSender.ai and context.get("reply_to")):
            anchors[str(m.id)] = context["reply_to"]
    missing = set(anchors.values()) - {m.waba_msg_id for m in msgs
                                      if getattr(m, "channel", None) == "facebook"
                                      and m.direction == MsgDirection.inbound}
    if not sources and not missing:
        return {}, []
    if "view_conversations" not in await permissions_of(db, agent):
        return {}, []
    if missing:
        rows = (await db.execute(select(Message).where(
            Message.conversation_id == conv_id, Message.channel == "facebook",
            Message.direction == MsgDirection.inbound, Message.waba_msg_id.in_(missing),
            Message.raw_meta[comment_private_replies.KEY].isnot(None),
        ))).scalars().all()
        sources.update({row.waba_msg_id: row for row in rows if comment_private_replies.entry(row)})
    views = {cid: comment_private_replies.staff_view(m) for cid, m in sources.items()}
    result = {str(m.id): views[cid] for cid, m in sources.items()}
    result.update({mid: views[cid] for mid, cid in anchors.items() if cid in views})
    return result, list(sources.values())


bearer = HTTPBearer()


async def get_current_agent(
    credentials: HTTPAuthorizationCredentials = Depends(bearer),
    db: AsyncSession = Depends(get_db),
):
    try:
        payload = decode_token(credentials.credentials)
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except Exception:
        raise HTTPException(status_code=401, detail="Invalid token")
    # Only an access token opens the API. A refresh token lives 30 days and
    # exists to mint access tokens at /auth/refresh — accepted here, a leaked
    # one would be a month-long pass.
    if payload.get("type") != "access":
        raise HTTPException(status_code=401, detail="Invalid token")

    result = await db.execute(select(Agent).where(Agent.id == payload["sub"]))
    agent = result.scalar_one_or_none()
    if not agent:
        raise HTTPException(status_code=404, detail="Agent not found")
    return agent


# ── Conversations ─────────────────────────────────────────

@router.get("/conversations/resolve")
async def resolve_conversation(
    key: str = "",
    ref: str = "",
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Resolve a hub deep link to ONE conversation.

    The hub links to a chat by the customer's PHONE — the only key it has.
    That matches WhatsApp threads directly, but a Meta customer's thread is
    keyed by PSID and their phone may exist nowhere in identities (it was
    captured during ordering and lives on the order record). So resolution
    walks the strongest chain available:

      1. conversations.wa_id / external_id == the digits         (WhatsApp)
      2. ref (hub order number) -> order_events.person_id -> that person's
         identities -> their conversations                        (Meta orders)
      3. order_events.wa_id == digits -> person -> conversations  (phone-keyed
         order but PSID-keyed thread)
      4. identities.external_id == digits -> person -> conversations

    Preference within a person's threads: WhatsApp first, then most recent.
    Returns {"conversation_id": <id>|null} — the caller toasts on null.
    """
    from app.models.order_event import OrderEvent
    from app.models.person import Identity

    digits = "".join(ch for ch in (key or "") if ch.isdigit())

    async def by_external(ids: list[str]):
        if not ids:
            return None
        q = (select(Conversation)
             .where(or_(Conversation.wa_id.in_(ids), Conversation.external_id.in_(ids))))
        convs = (await db.execute(q)).scalars().all()
        if not convs:
            return None
        convs.sort(key=lambda c: (c.channel != "whatsapp",
                                  -(c.last_message_at.timestamp() if c.last_message_at else 0)))
        return convs[0]

    # 1. direct thread key
    if digits:
        conv = await by_external([digits])
        if conv:
            return {"conversation_id": conv.id}

    async def person_conversation(person_id):
        if not person_id:
            return None
        idents = (await db.execute(
            select(Identity.external_id).where(Identity.person_id == person_id)
        )).scalars().all()
        return await by_external(list({*idents}))

    # 2 + 3. the order knows the person even when identities don't know the phone
    clauses = []
    if ref:
        clauses.append(OrderEvent.hub_order_number == ref)
    if digits:
        clauses.append(OrderEvent.wa_id == digits)
    if clauses:
        events = (await db.execute(
            select(OrderEvent.person_id, OrderEvent.wa_id)
            .where(or_(*clauses))
            .order_by(OrderEvent.created_at.desc())
            .limit(5)
        )).all()
        for person_id, ev_wa in events:
            conv = await person_conversation(person_id) or await by_external([ev_wa] if ev_wa else [])
            if conv:
                return {"conversation_id": conv.id}

    # 4. the phone as a known identity
    if digits:
        pid = (await db.execute(
            select(Identity.person_id).where(Identity.external_id == digits).limit(1)
        )).scalar_one_or_none()
        conv = await person_conversation(pid)
        if conv:
            return {"conversation_id": conv.id}

    # 5. the phone as an IDENTIFIER — the designed home for captured phones
    # (capture_contact stores '+<digits>' with source=messenger_capture). This
    # is what makes the PLAIN phone link find a Meta customer with no order
    # ref: identifier -> person -> PSID identities -> thread. Stored values
    # carry a leading '+'; links send bare digits — match both spellings.
    if digits:
        from app.models.person import Identifier
        pid = (await db.execute(
            select(Identifier.person_id).where(
                Identifier.type == "phone",
                Identifier.value.in_([digits, f"+{digits}"]),
            ).limit(1)
        )).scalar_one_or_none()
        conv = await person_conversation(pid)
        if conv:
            return {"conversation_id": conv.id}

    return {"conversation_id": None}


@router.get("/conversations")
async def list_conversations(
    mode: str | None = None,
    limit: int | None = None,
    cursor: str | None = None,
    tab: str | None = None,
    channel: str | None = None,
    tag: str | None = None,
    q: str | None = None,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
    queue: str = "all", owner: str = "all", request: Request = None,
):
    """The inbox, one page of PEOPLE at a time.

    With `limit`: {"items": [...conversation rows...], "next_cursor": str|null}.
    Items are every thread of the people on the page, so the per-person
    collapse is complete; pass next_cursor back to continue.

    Without `limit`: the legacy full array, kept for Reports (which aggregates
    over a date range and still needs every row) and for any browser holding a
    cached older bundle. The inbox itself no longer asks for it.
    """
    repeat_work = (tab or "").lower() == "repeat_work"
    if repeat_work or (tab or "").lower() == "returning":
        if not {"view_conversations", "view_orders"} <= await permissions_of(db, agent):
            raise HTTPException(status_code=403, detail="Inbox and order access required")
        if limit is None:
            raise HTTPException(status_code=400, detail="Returning requires a paged inbox")
    if limit is None:
        return await _conversation_rows(db, mode=mode)
    if not 1 <= limit <= 200:
        raise HTTPException(status_code=400, detail="limit must be 1-200")

    conditions = _inbox_conditions(
        agent_id=agent.id if agent else None,
        tab="all" if repeat_work else tab, channel=channel, mode=mode, tag=tag, q=q, owner=owner, queue=queue,
    )
    if repeat_work:
        from app.services import repeat_inbox
        ids, _, _ = await repeat_inbox.find(db, getattr(request.app.state, "redis", None) if request else None)
        conditions.extend([Conversation.id.in_(ids), *repeat_inbox.needs_staff()])
    keys, nxt = await _inbox_page(db, limit=limit, cursor=cursor, conditions=conditions)
    ids = await _conversations_for_rows(db, keys, conditions if repeat_work or queue != "all" or owner != "all" else ())
    return {"items": await _conversation_rows(db, conv_ids=ids), "next_cursor": nxt}


@router.get("/conversations/repeat-work")
async def repeat_work_summary(request: Request, db: AsyncSession = Depends(get_db),
                              agent: Agent = Depends(get_current_agent)):
    from app.services import repeat_inbox
    if not {"view_conversations", "view_orders"} <= await permissions_of(db, agent):
        raise HTTPException(status_code=403, detail="Inbox and order access required")
    _, count, incomplete = await repeat_inbox.find(db, getattr(request.app.state, "redis", None))
    return {"count": count, "incomplete": incomplete}


@router.get("/conversations/pending-quotations")
async def list_pending_quotations(db: AsyncSession = Depends(get_db),
                                  agent: Agent = Depends(get_current_agent)):
    from app.services import quotation_intake
    if not {"view_conversations", "view_orders"} <= await permissions_of(db, agent):
        raise HTTPException(status_code=403, detail="Inbox and order access required")
    count, rows = await quotation_intake.pending_requests(db)
    return {"count": count, "items": [{
        "id": str(task.id),
        "conversation_id": str(conversation.id),
        "channel": conversation.channel,
        "request": quote_text,
        "hub_quotation_id": quote_id,
        "reason": task.reason,
        "requested_at": task.created_at.isoformat(),
        "name": person_name or user_name or "Customer",
    } for task, conversation, person_name, user_name in rows
       for quote_text, quote_id in [quotation_intake.review_draft(task.draft)]]}


@router.post("/conversations/pending-quotations/{task_id}/complete")
async def complete_pending_quotation(task_id: UUID, db: AsyncSession = Depends(get_db),
                                     agent: Agent = Depends(get_current_agent)):
    from app.models.agent_action import AgentAction
    from app.services import quotation_intake
    if not {"view_conversations", "view_orders", "manage_orders"} <= await permissions_of(db, agent):
        raise HTTPException(status_code=403, detail="Inbox and order management access required")
    task = await db.scalar(select(AgentAction).where(
        AgentAction.id == task_id, AgentAction.kind == quotation_intake.KIND,
    ).with_for_update())
    if task is None:
        raise HTTPException(status_code=404, detail="Quotation request not found")
    if task.status == quotation_intake.PENDING:
        task.status = quotation_intake.DONE
        await db.commit()
    return {"ok": True}


@router.get("/conversations/{conv_id}/repeat-purchases")
async def repeat_work_purchases(conv_id: UUID, request: Request, db: AsyncSession = Depends(get_db),
                                agent: Agent = Depends(get_current_agent)):
    from app.services import repeat_inbox
    if not {"view_conversations", "view_orders"} <= await permissions_of(db, agent):
        raise HTTPException(status_code=403, detail="Inbox and order access required")
    conversation = await db.get(Conversation, conv_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return await repeat_inbox.purchase_detail(db, getattr(request.app.state, "redis", None), conversation)


@router.get("/reports/recovery")
async def report_recovery(
    days: int = 30,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """What Neema's follow-ups achieved (owner, 2026-10-29): per job, messages
    sent in the last `days`, how many customers wrote back within 72 hours and
    how many then ordered (or, for payment reminders, paid). Counts only."""
    from app.services import recovery_results
    return await recovery_results.results(db, days)


@router.get("/reports/segments")
async def report_segments(
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Customers by market (the geography decision, confirmed kept apart
    from inferred), by language and by channel — counts only
    (services/segments; the directive of 2026-11-09, Phase 4)."""
    from app.services import segments
    return await segments.report(db)


@router.get("/reports/unanswered")
async def report_unanswered(
    min_age_h: int = 24,
    format: str = "json",
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Neema's threads whose customer's LAST message never got an answer
    (owner, 2026-10-27). Since Unread counts only threads a person holds,
    these read as handled — a one-off list for someone to follow up.

    Only real asks: a reaction, a sticker, a "thanks"/"okay", a bare
    attachment placeholder are left out (the same test the missed-reply sweep
    uses). Younger than `min_age_h` (default a day) is still the sweep's to
    answer. Staff notes count as handling (a recorded "did not reply —
    spam" is a decision). Newest first: the most recent waits are the ones
    still worth a message. format=csv downloads it (export_reports)."""
    from datetime import datetime, timedelta, timezone
    from app.core.permissions import require_permission
    from app.models.person import Person
    from app.services.reply_sweeper import _answerable_turn
    fmt = (format or "json").lower()
    await require_permission(db, agent, "export_reports" if fmt == "csv" else "view_reports",
                             "You need reports access to see this list")
    min_age_h = max(1, min(int(min_age_h or 24), 24 * 365))
    cutoff = datetime.now(timezone.utc) - timedelta(hours=min_age_h)

    latest = (
        select(Message.conversation_id.label("cid"), func.max(Message.created_at).label("at"))
        .where(Message.conversation_id.isnot(None))
        .group_by(Message.conversation_id)
        .subquery()
    )
    rows = (await db.execute(
        select(Message, Conversation, Person.display_name)
        .join(latest, (latest.c.cid == Message.conversation_id) & (latest.c.at == Message.created_at))
        .join(Conversation, Conversation.id == Message.conversation_id)
        .outerjoin(Person, Person.id == Conversation.person_id)
        .where(Conversation.intercept_mode == InterceptMode.ai)
        .where(Message.direction == "inbound")
        .where(Message.created_at < cutoff)
        .order_by(Message.created_at.desc())
    )).all()

    now = datetime.now(timezone.utc)
    items = []
    for m, c, person_name in rows:
        text, media = _answerable_turn(m.text, m.media_type, m.media_url, m.raw_meta)
        if text is None and media is None:
            continue
        at = m.created_at if m.created_at.tzinfo else m.created_at.replace(tzinfo=timezone.utc)
        items.append({
            "conversation_id": str(c.id),
            "name": person_name or m.name or "",
            "channel": c.channel,
            "contact": c.wa_id or c.external_id or "",
            "said": (m.text or ("[photo]" if media else ""))[:500],
            "at": at.isoformat(),
            "days_waiting": (now - at).days,
        })
    if fmt == "csv":
        import csv
        import io
        from fastapi.responses import Response
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["name", "channel", "contact", "their last message", "sent (UTC)", "days waiting",
                    "conversation id"])
        for it in items:
            w.writerow([it["name"], it["channel"], it["contact"], it["said"], it["at"][:16].replace("T", " "),
                        it["days_waiting"], it["conversation_id"]])
        return Response(buf.getvalue(), media_type="text/csv; charset=utf-8", headers={
            "Content-Disposition": 'attachment; filename="neema-unanswered.csv"'})
    return {"count": len(items), "min_age_h": min_age_h, "items": items}


_PHOTO_VERDICTS = ("ours", "close", "refer", "not_product", "unknown")


@router.get("/reports/photo-checks")
async def report_photo_checks(
    days: int = 7,
    verdict: str = "",
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Every customer photo the photo check judged (owner, 2026-10-29), newest
    first: what it decided, why, and the owner's mark. In shadow mode this is
    the list the owner marks right / wrong before referrals go live."""
    from datetime import datetime, timedelta, timezone
    from app.core.config import settings
    from app.core.permissions import require_permission
    from app.models.photo_check import PhotoCheck
    await require_permission(db, agent, "view_reports", "You need reports access to see this list")
    days = max(1, min(int(days or 7), 90))
    since = datetime.now(timezone.utc) - timedelta(days=days)
    q = (select(PhotoCheck, Message.media_url, Person.display_name)
         .outerjoin(Message, Message.id == PhotoCheck.message_id)
         .outerjoin(Conversation, Conversation.id == PhotoCheck.conversation_id)
         .outerjoin(Person, Person.id == Conversation.person_id)
         .where(PhotoCheck.created_at >= since))
    if verdict in _PHOTO_VERDICTS:
        q = q.where(PhotoCheck.verdict == verdict)
    rows = (await db.execute(q.order_by(PhotoCheck.created_at.desc()).limit(500))).all()
    counts = {v: 0 for v in _PHOTO_VERDICTS}
    for v, n in (await db.execute(
            select(PhotoCheck.verdict, func.count()).where(PhotoCheck.created_at >= since)
            .group_by(PhotoCheck.verdict))).all():
        counts[v] = n
    marked = dict((await db.execute(
        select(PhotoCheck.owner_mark, func.count()).where(
            PhotoCheck.created_at >= since, PhotoCheck.owner_mark.isnot(None))
        .group_by(PhotoCheck.owner_mark))).all())
    items = []
    for pc, msg_url, person_name in rows:
        at = pc.created_at if pc.created_at.tzinfo else pc.created_at.replace(tzinfo=timezone.utc)
        items.append({
            "id": str(pc.id),
            "conversation_id": str(pc.conversation_id) if pc.conversation_id else None,
            "name": person_name or "",
            "channel": pc.channel,
            "contact": pc.contact,
            "photo_url": sign_media_url(msg_url or pc.media_url),
            "verdict": pc.verdict,
            "reasons": list(pc.reasons or []),
            "product": pc.product,
            "product_slug": pc.product_slug,
            "match": pc.match,
            "ai_made": pc.ai_made,
            "extra_embroidery": pc.extra_embroidery,
            "mode": pc.mode,
            "acted": bool(pc.acted),
            "owner_mark": pc.owner_mark,
            "owner_note": pc.owner_note,
            "at": at.isoformat(),
        })
    return {"mode": (settings.photo_check_mode or "off"), "days": days, "counts": counts,
            "marked": {"right": marked.get("right", 0), "wrong": marked.get("wrong", 0)},
            "items": items}


@router.post("/reports/photo-checks/{check_id}/mark")
async def mark_photo_check(
    check_id: UUID,
    body: dict,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """The owner's mark on one check: "right", "wrong", or null to clear it,
    with an optional note ("this is our Ornate Chasuble")."""
    from datetime import datetime, timezone
    from app.core.permissions import require_permission
    from app.models.photo_check import PhotoCheck
    await require_permission(db, agent, "view_reports", "You need reports access to mark this")
    mark = body.get("mark")
    if mark not in ("right", "wrong", None):
        raise HTTPException(status_code=422, detail="mark must be right, wrong or null")
    pc = await db.get(PhotoCheck, check_id)
    if pc is None:
        raise HTTPException(status_code=404, detail="Photo check not found")
    pc.owner_mark = mark
    if "note" in body:
        pc.owner_note = (str(body.get("note") or "").strip()[:1000]) or None
    pc.marked_by = agent.id if mark else None
    pc.marked_at = datetime.now(timezone.utc) if mark else None
    await db.commit()
    return {"ok": True, "id": str(pc.id), "owner_mark": pc.owner_mark, "owner_note": pc.owner_note}


@router.get("/reports/pacing")
async def report_pacing(
    days: int = 7,
    decision: str = "",
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """What the conversation budget and the bot shield WOULD have done
    (owner, 2026-11-04), newest first — record-only until the owner has
    marked the list right or wrong."""
    from datetime import datetime, timedelta, timezone
    from app.agent.conversation_budget import DECISIONS
    from app.core.config import settings
    from app.core.permissions import require_permission
    from app.models.pacing_event import PacingEvent
    await require_permission(db, agent, "view_reports", "You need reports access to see this list")
    days = max(1, min(int(days or 7), 90))
    since = datetime.now(timezone.utc) - timedelta(days=days)
    q = (select(PacingEvent, Person.display_name)
         .outerjoin(Conversation, Conversation.id == PacingEvent.conversation_id)
         .outerjoin(Person, Person.id == Conversation.person_id)
         .where(PacingEvent.created_at >= since))
    if decision in DECISIONS:
        q = q.where(PacingEvent.decision == decision)
    rows = (await db.execute(q.order_by(PacingEvent.created_at.desc()).limit(500))).all()
    counts = {d: 0 for d in DECISIONS}
    for d, n in (await db.execute(
            select(PacingEvent.decision, func.count()).where(PacingEvent.created_at >= since)
            .group_by(PacingEvent.decision))).all():
        counts[d] = n
    marked = dict((await db.execute(
        select(PacingEvent.owner_mark, func.count()).where(
            PacingEvent.created_at >= since, PacingEvent.owner_mark.isnot(None))
        .group_by(PacingEvent.owner_mark))).all())
    items = []
    for ev, person_name in rows:
        at = ev.created_at if ev.created_at.tzinfo else ev.created_at.replace(tzinfo=timezone.utc)
        items.append({
            "id": str(ev.id),
            "conversation_id": str(ev.conversation_id) if ev.conversation_id else None,
            "name": person_name or "", "channel": ev.channel, "contact": ev.contact,
            "decision": ev.decision, "label": DECISIONS.get(ev.decision, ev.decision),
            "reasons": list(ev.reasons or []),
            "turns": ev.turns, "progress": ev.progress, "budget": ev.budget,
            "bot_score": ev.bot_score, "mode": ev.mode,
            "owner_mark": ev.owner_mark, "owner_note": ev.owner_note, "at": at.isoformat(),
        })
    return {"mode": (settings.pacing_budget_mode or "off"), "days": days, "counts": counts,
            "labels": DECISIONS,
            "marked": {"right": marked.get("right", 0), "wrong": marked.get("wrong", 0)},
            "items": items}


@router.post("/reports/pacing/{event_id}/mark")
async def mark_pacing_event(
    event_id: UUID,
    body: dict,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """The owner's mark on one pacing decision: "right", "wrong" or null."""
    from datetime import datetime, timezone
    from app.core.permissions import require_permission
    from app.models.pacing_event import PacingEvent
    await require_permission(db, agent, "view_reports", "You need reports access to mark this")
    mark = body.get("mark")
    if mark not in ("right", "wrong", None):
        raise HTTPException(status_code=422, detail="mark must be right, wrong or null")
    ev = await db.get(PacingEvent, event_id)
    if ev is None:
        raise HTTPException(status_code=404, detail="Pacing event not found")
    ev.owner_mark = mark
    if "note" in body:
        ev.owner_note = (str(body.get("note") or "").strip()[:1000]) or None
    ev.marked_by = agent.id if mark else None
    ev.marked_at = datetime.now(timezone.utc) if mark else None
    await db.commit()
    return {"ok": True, "id": str(ev.id), "owner_mark": ev.owner_mark, "owner_note": ev.owner_note}


@router.get("/conversations/payment-review")
async def inbox_payment_review(
    request: Request, before: int | None = None, verify: bool = False,
    db: AsyncSession = Depends(get_db), agent: Agent = Depends(get_current_agent),
):
    from app.core.permissions import permissions_of
    from app.services.inbox_payments import payment_page

    if not {"view_conversations", "view_orders"} <= await permissions_of(db, agent):
        raise HTTPException(status_code=403, detail="Inbox and order access required")
    page = await payment_page(db, getattr(request.app.state, "redis", None), before, verify)
    ids = {UUID(r["conversation_id"]) for r in page["items"]}
    profiles = {str(c["id"]): c for c in await _conversation_rows(db, conv_ids=list(ids))}
    visible = []
    for row in page["items"]:
        profile = profiles.get(row["conversation_id"])
        if profile:
            visible.append({**row, **{k: profile.get(k) for k in ("channel", "name", "avatar_url", "country_iso")}})
    return {**page, "items": visible}


class StaffPaymentReportRequest(BaseModel):
    marked: bool


@router.post("/conversations/payment-review/{message_id}/report")
async def mark_staff_payment_report(message_id: UUID, body: StaffPaymentReportRequest,
                                    db: AsyncSession = Depends(get_db),
                                    agent: Agent = Depends(get_current_agent)):
    from app.core.permissions import permissions_of
    from app.services.payment_reports import staff_report

    if not {"view_conversations", "view_orders", "manage_orders"} <= await permissions_of(db, agent):
        raise HTTPException(status_code=403, detail="Order management access required")
    result = await staff_report(db, message_id, agent.id, marked=body.marked)
    if result is None:
        raise HTTPException(status_code=409, detail="Report unavailable or already linked to an order")
    return {"marked": result}


class PaymentLookupRequest(BaseModel):
    reference: str = Field(default="", max_length=64)
    receipt: str = Field(default="", max_length=255)


@router.post("/conversations/payment-review/{message_id}/transactions")
async def payment_transactions(message_id: UUID, body: PaymentLookupRequest,
                               db: AsyncSession = Depends(get_db), agent: Agent = Depends(get_current_agent)):
    from app.services import payment_picker
    from app.services.inbox_payments import _claims

    if not {"view_conversations", "view_orders", "manage_orders"} <= await permissions_of(db, agent):
        raise HTTPException(status_code=403, detail="Order management access required")
    claims = await _claims(db, message_id)
    if len(claims) != 1:
        raise HTTPException(status_code=404, detail="Payment report unavailable")
    try:
        phone = await payment_picker.claim_phone(db, claims[0])
        result = await payment_picker.lookup(phone, body.reference, body.receipt)
        payment_picker.prioritize_report_orders(result, claims[0])
    except payment_picker.LookupForbidden as exc:
        raise HTTPException(status_code=403, detail="hub_receipt_lookup_forbidden") from exc
    except payment_picker.LookupUnavailable as exc:
        raise HTTPException(status_code=503, detail="Hub transaction lookup unavailable") from exc
    return {key: value for key, value in result.items() if not key.startswith("_")}


class PaymentLinkRequest(PaymentLookupRequest):
    order_id: PositiveInt | None
    previous: PositiveInt | None = None
    from_picker: bool = False
    link_version: str | None = Field(default=None, max_length=48)


@router.post("/conversations/payment-review/{message_id}/link")
async def link_payment_report(message_id: UUID, body: PaymentLinkRequest,
                              db: AsyncSession = Depends(get_db), agent: Agent = Depends(get_current_agent)):
    from app.services.inbox_payments import link_claim
    from app.services.payment_picker import LookupBlocked, LookupForbidden, LookupUnavailable
    if not {"view_conversations", "view_orders", "manage_orders"} <= await permissions_of(db, agent):
        raise HTTPException(status_code=403, detail="Order management access required")
    try:
        linked = await link_claim(db, message_id, body.order_id, agent.id, body.previous,
                                  from_picker=body.from_picker, reference=body.reference, receipt=body.receipt,
                                  link_version=body.link_version)
    except LookupForbidden as exc:
        raise HTTPException(status_code=403, detail="hub_receipt_lookup_forbidden") from exc
    except LookupUnavailable as exc:
        raise HTTPException(status_code=503, detail="Hub transaction lookup unavailable") from exc
    except LookupBlocked as exc:
        raise HTTPException(status_code=409, detail=exc.state) from exc
    if not linked:
        raise HTTPException(status_code=409, detail="Report or order changed. Refresh and check the link.")
    return {"ok": True}


@router.get("/conversations/summary")
async def conversations_summary(
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Every inbox badge, counted by the database over ALL conversations.

    These were counted in the browser over the list it held. Once the list is
    paged, that is a count of one page — so they come from here instead, in
    the same units as before:

      unread              inbox ROWS with an unread message (Unread tab)
      unread_chats        the same, overall and per channel — the chips
                          (owner, 2026-11-04: "5 chats not opened → 5")
      human / yours       human-held; human-held by me (Human, Yours, "N live")
      unread_messages     unread MESSAGE totals, overall and per channel —
                          what older apps' chips still show
      tags                every tag in use, not just those on loaded rows
    """
    from sqlalchemy import or_
    from app.models.conversation import InterceptMode
    from app.models.user import User

    unread_ids = _unread_conv_ids().subquery()

    # Unread CHATS per channel — what the channel chips show (owner,
    # 2026-11-04: "if there are 5 chats that are not open, it should say 5").
    # "all" counts inbox ROWS: a person's WhatsApp and Messenger threads are
    # one row there, so one chat.
    from sqlalchemy import String, cast
    row_key = func.coalesce(cast(Conversation.person_id, String), cast(Conversation.id, String))
    chat_rows = (await db.execute(
        select(Conversation.channel, func.count(func.distinct(row_key)))
        .where(Conversation.id.in_(select(unread_ids.c.conversation_id)))
        .group_by(Conversation.channel))).all()
    chats_by_channel = {ch: int(n) for ch, n in chat_rows if ch}
    chats_all = (await db.execute(
        select(func.count(func.distinct(row_key)))
        .where(Conversation.id.in_(select(unread_ids.c.conversation_id))))).scalar() or 0

    human_n, yours_n = (await db.execute(select(
        func.count().filter(Conversation.intercept_mode == InterceptMode.human),
        func.count().filter(
            (Conversation.intercept_mode == InterceptMode.human)
            & (Conversation.assigned_agent_id == (agent.id if agent else None))
        ),
    ))).one()

    # Unread message totals per channel, same definition as the row's `unread`.
    last_out = (
        select(Message.conversation_id.label("cid"), func.max(Message.created_at).label("last_out"))
        .where(Message.direction == "outbound")
        .where(or_(Message.media_type.is_(None), Message.media_type != "note"))
        .group_by(Message.conversation_id)
        .subquery()
    )
    per_channel = (await db.execute(
        select(Conversation.channel, func.count(Message.id))
        .select_from(Message)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(_PERSON_HELD)
        .outerjoin(last_out, last_out.c.cid == Message.conversation_id)
        .where(Message.direction == "inbound")
        .where(_after_seen(last_out.c.last_out))
        .group_by(Conversation.channel)
    )).all()
    by_channel = {ch: int(n) for ch, n in per_channel if ch}

    # Only customers who HAVE a conversation: the filter narrows conversations,
    # so a tag worn only by someone who never messaged would offer an empty list.
    tag_rows = (await db.execute(
        select(func.jsonb_array_elements_text(User.state["tags"]).label("t"))
        .where(func.jsonb_typeof(User.state["tags"]) == "array")
        .where(User.wa_id.in_(select(Conversation.wa_id).where(Conversation.wa_id.isnot(None))))
        .distinct()
    )).scalars().all()

    counts = func.count(func.distinct(row_key))
    allowed = {"view_conversations", "view_orders"} <= await permissions_of(db, agent)
    total, needs, due, attention, held, mine, team, returning = (await db.execute(select(
        counts,
        counts.filter(*_inbox_conditions(agent_id=agent.id, queue="needs")),
        counts.filter(*_inbox_conditions(agent_id=agent.id, queue="due")),
        # A person can qualify on two different channels. Count the union by row.
        counts.filter(*_inbox_conditions(agent_id=agent.id, queue="attention")),
        counts.filter(*_inbox_conditions(agent_id=agent.id, owner="human")),
        counts.filter(*_inbox_conditions(agent_id=agent.id, owner="yours")),
        counts.filter(*_inbox_conditions(agent_id=agent.id, owner="team")),
        counts.filter(_returning_customer()) if allowed else null(),
    ))).one()
    return {
        "returning": returning,
        "total": int(total), "needs": int(needs), "due": int(due), "attention": int(attention),
        "unread":          int(chats_all),
        # Keep the legacy thread counts. A linked person can have two holders.
        "owners": {"human": int(held), "yours": int(mine), "team": int(team)},
        "human":           int(human_n),
        "yours":           int(yours_n),
        "unread_messages": {"all": sum(by_channel.values()), **by_channel},
        "unread_chats":    {"all": int(chats_all), **chats_by_channel},
        "tags":            sorted({t for t in tag_rows if t}, key=str.lower),
    }


@router.post("/conversations/{conv_id}/read")
async def mark_conversation_read(conv_id: UUID, request: Request,
                                 db: AsyncSession = Depends(get_db),
                                 agent: Agent = Depends(get_current_agent)):
    """Someone opened this thread: what it holds now is read, for the whole
    team (owner, 2026-11-04: "when someone opens a chat, the counter should
    remove it"). A message that arrives later is unread again. The other
    signed-in screens refetch their badges on the live event."""
    from datetime import datetime, timezone
    conv = await db.get(Conversation, conv_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="conversation not found")
    was_unread = bool((await db.execute(
        _unread_conv_ids().where(Message.conversation_id == conv.id).limit(1))).first())
    conv.read_at = datetime.now(timezone.utc)
    await db.commit()
    redis = getattr(request.app.state, "redis", None)
    # Only a read that changed a count is news to the other screens.
    if redis is not None and was_unread:
        try:
            from app.services.messaging import _broadcast
            await _broadcast(redis, "agents:all", {
                "event": "inbox_read", "type": "conversation_read",
                "conversationId": str(conv.id), "by": agent.name,
            })
        except Exception as exc:
            _log.warning("read broadcast failed for %s: %s", conv_id, exc)
    return {"ok": True, "read_at": conv.read_at.isoformat(), "was_unread": was_unread}


@router.get("/conversations/{conv_id}")
async def get_conversation(
    conv_id: UUID,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """ONE conversation, in exactly the shape the list returns.

    The hub's chat deep link resolves to a conversation id, and the inbox then
    has to render it. It could not: the client paints from a snapshot capped at
    600 rows, and the thread pane reads `conversations.find(c => c.id === ...)`,
    so a link to anything older than the 600 most recent threads selected an id
    that was not in the list and showed "Select a conversation" — the exact
    complaint. The full list is 13,000+ rows and 13 MB, so waiting for it is
    not an answer either.

    Declared after /conversations/resolve so that literal path still wins.
    """
    rows = await _conversation_rows(db, conv_id=conv_id)
    if not rows:
        raise HTTPException(status_code=404, detail="conversation not found")
    return rows[0]


def _active_product_key(conv: Conversation) -> tuple[str, str | None]:
    channel = conv.channel or "whatsapp"
    key = conv.external_id or conv.wa_id
    if channel == "whatsapp" and key:
        key = key.lstrip("+")
        if key.startswith("web_"):
            channel = "website"
    return channel, key


def _active_product_evidence(focus: dict) -> dict | None:
    if not focus:
        return None
    return {field: focus[field] for field in (
        "name", "slug", "product_sku", "variant_sku", "variant_label", "variant_unselected",
        "source", "revision", "operator_review",
    ) if field in focus}


@router.get("/conversations/{conv_id}/active-product")
async def get_active_product(
    conv_id: UUID,
    request: Request,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Read only the chosen thread's current evidence; no Hub or model call."""
    from app.core.permissions import require_permission
    from app.services import active_product

    await require_permission(db, agent, "view_conversations", "Inbox access required")
    conv = await db.get(Conversation, conv_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    channel, key = _active_product_key(conv)
    focus = await active_product.recall(getattr(request.app.state, "redis", None), channel, key)
    return {"focus": _active_product_evidence(focus)}


class ActiveProductClearRequest(BaseModel):
    expected_revision: str = Field(min_length=1, max_length=64)


@router.post("/conversations/{conv_id}/active-product/clear")
async def clear_active_product(
    conv_id: UUID,
    body: ActiveProductClearRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Clear only the held thread's current product for fresh customer clarification."""
    from app.core.permissions import require_permission
    from app.services import active_product

    await require_permission(db, agent, "view_conversations", "Inbox access required")
    await require_permission(db, agent, "reply_conversations", "Reply access required")
    conv = await db.get(Conversation, conv_id, with_for_update=True)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    if conv.intercept_mode != InterceptMode.human or str(conv.assigned_agent_id) != str(agent.id):
        raise HTTPException(status_code=409, detail="Take over this conversation before correcting its product.")
    channel, key = _active_product_key(conv)
    redis = getattr(request.app.state, "redis", None)
    if redis is None or not key:
        raise HTTPException(status_code=503, detail="Product context is unavailable")
    try:
        if await redis.get(f"agent:inflight:{conv.channel or 'whatsapp'}:{key}"):
            raise HTTPException(status_code=409, detail="Wait for the current reply to finish before correcting its product.")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Product context is unavailable") from exc
    current = await active_product.recall(redis, channel, key)
    if not current.get("name") or current.get("revision") != body.expected_revision:
        raise HTTPException(status_code=409, detail="The current product changed. Reopen the conversation to review it.")
    await active_product.remember(redis, channel, key, {"source": "unresolved_customer_subject", "operator_review": True})
    focus = await active_product.recall(redis, channel, key)
    if not focus.get("operator_review") or focus.get("name"):
        raise HTTPException(status_code=503, detail="The product correction could not be confirmed")
    return {"focus": _active_product_evidence(focus)}


# ── Inbox paging ──────────────────────────────────────────────────────────────
# The list used to return EVERY conversation — 14,000 rows, 13 MB, rebuilt and
# re-sent on a 60-second poll, with a 30-second client timeout it could lose to.
# Paging keys on inbox ROWS, not conversations: the inbox shows one row per
# PERSON (their WhatsApp, Messenger and Facebook threads collapse together), so
# a page holds whole people. Paging raw conversations would put someone's
# WhatsApp thread on page 1 and their Messenger thread on page 7 as a second,
# duplicate row.
#
# Order is the TRUE latest message, computed from messages through the
# (conversation_id, created_at) index — not conversations.last_message_at,
# which has drifted on ~2,300 threads because roughly eight write paths add a
# message without touching it. ~80 ms for a page at today's volume; if message
# volume grows ~10x, maintain the column instead and order by it.

_NEG_INF = "-infinity"


def _encode_cursor(sort_ts, row_key: str) -> str:
    import base64
    import json as _json
    ts = sort_ts.isoformat() if hasattr(sort_ts, "isoformat") else _NEG_INF
    raw = _json.dumps([ts, row_key]).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(cursor: str):
    """-> (sort_ts datetime | '-infinity', row_key) or None for a bad cursor."""
    import base64
    import json as _json
    from datetime import datetime as _dt
    try:
        pad = "=" * (-len(cursor) % 4)
        ts, key = _json.loads(base64.urlsafe_b64decode(cursor + pad))
        if not isinstance(key, str) or not key:
            return None
        return (ts if ts == _NEG_INF else _dt.fromisoformat(ts)), key
    except Exception:
        return None


def _row_key_expr():
    """One inbox row per person; a conversation with no person is its own row."""
    from sqlalchemy import String, cast, func, literal
    return func.coalesce(
        cast(Conversation.person_id, String),
        literal("c:") + cast(Conversation.id, String),
    )


def _latest_message_subq():
    """Each conversation's true latest message, staff notes excluded — the same
    definition the row builder uses for its preview and sort."""
    from sqlalchemy import func, or_
    return (
        select(
            Message.conversation_id.label("cid"),
            func.max(Message.created_at).label("last_at"),
        )
        .where(or_(Message.media_type.is_(None), Message.media_type != "note"))
        .group_by(Message.conversation_id)
        .subquery()
    )


async def _inbox_page(db: AsyncSession, *, limit: int, cursor: str | None, conditions: list):
    """One page of inbox rows -> (row_keys in order, next_cursor | None).

    `conditions` filter which CONVERSATIONS count toward a row; a person
    appears if any of their conversations qualifies, ordered by the latest of
    those.
    """
    from sqlalchemy import DateTime, func, literal, literal_column, tuple_

    latest = _latest_message_subq()
    neg_inf = literal_column("'-infinity'::timestamptz")
    per_conv = (
        select(_row_key_expr().label("row_key"), latest.c.last_at)
        .select_from(Conversation)
        .outerjoin(latest, latest.c.cid == Conversation.id)
        .where(*conditions)
        .subquery()
    )
    rows = (
        select(
            per_conv.c.row_key,
            func.coalesce(func.max(per_conv.c.last_at), neg_inf).label("sort_ts"),
        )
        .group_by(per_conv.c.row_key)
        .subquery()
    )
    q = select(rows.c.row_key, rows.c.sort_ts)
    if cursor:
        dec = _decode_cursor(cursor)
        if dec is None:
            raise HTTPException(status_code=400, detail="bad cursor")
        ts, key = dec
        ts_val = neg_inf if ts == _NEG_INF else literal(ts, type_=DateTime(timezone=True))
        q = q.where(tuple_(rows.c.sort_ts, rows.c.row_key) < tuple_(ts_val, key))
    q = q.order_by(rows.c.sort_ts.desc(), rows.c.row_key.desc()).limit(limit + 1)

    got = (await db.execute(q)).all()
    more = len(got) > limit
    got = got[:limit]
    nxt = _encode_cursor(got[-1][1], got[-1][0]) if (more and got) else None
    return [r[0] for r in got], nxt


# The threads a person holds — the only ones that can be unread (see below).
_PERSON_HELD = Conversation.intercept_mode != InterceptMode.ai


def _after_seen(last_out_col):
    """An inbound message is unread when it came after BOTH our last reply and
    the last time someone opened the thread (owner, 2026-11-04: "when someone
    opens a chat, the counter should remove it"). GREATEST skips NULLs."""
    seen = func.greatest(last_out_col, Conversation.read_at)
    return seen.is_(None) | (Message.created_at > seen)


def _unread_conv_ids():
    """Conversations with an inbound message after our last reply (staff notes
    don't count as a reply) — the row builder's own definition of unread, so a
    count, a filter and a row can never disagree.

    Only threads a PERSON holds (human, or paused) can be unread (owner,
    2026-10-27: "apart from the messages that are in human, all these should be
    read"). A thread in AI mode is Neema's: she answers it, or stays quiet on
    purpose (a 👍, an "okay", spam), and anything she can't handle is handed
    to a human — an escalation, a failed reply, the missed-reply sweep — which
    moves it to Human and back into Unread. Counting her deliberate silences
    as unread made 1,500 threads look neglected."""
    from sqlalchemy import or_
    last_out = (
        select(
            Message.conversation_id.label("cid"),
            func.max(Message.created_at).label("last_out"),
        )
        .where(Message.direction == "outbound")
        .where(or_(Message.media_type.is_(None), Message.media_type != "note"))
        .group_by(Message.conversation_id)
        .subquery()
    )
    return (
        select(Message.conversation_id)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(_PERSON_HELD)
        .outerjoin(last_out, last_out.c.cid == Message.conversation_id)
        # 8 inbound messages carry no conversation; grouped, they formed one
        # phantom "unread conversation" the inbox could never show.
        .where(Message.conversation_id.isnot(None))
        .where(Message.direction == "inbound")
        .where(_after_seen(last_out.c.last_out))
        .group_by(Message.conversation_id)
    )


def _returning_customer():
    """Match an actual Hub purchase, across linked identities, never by display name."""
    from sqlalchemy import and_
    from app.models.order_event import OrderEvent as o
    from app.services.purchase_history import DEAD, PAID

    purchase = (o.hub_order_id.is_not(None), func.lower(o.hub_payment_status).in_(PAID),
                func.lower(func.coalesce(o.hub_status, "")).notin_(DEAD))
    return or_(
        Conversation.person_id.in_(select(o.person_id).where(*purchase, o.person_id.is_not(None))),
        and_(Conversation.channel == "whatsapp", Conversation.wa_id != "",
             Conversation.wa_id.in_(select(o.wa_id).where(*purchase, o.person_id.is_(None),
                                                          o.channel == "whatsapp"))),
    )


_TABS = ("all", "returning", "unread", "read", "human", "yours")


def _inbox_conditions(*, agent_id, owner="all", queue="all", tab=None, channel=None, mode=None, tag=None, q=None) -> list:
    """The inbox filters, evaluated per CONVERSATION. A person's row appears
    when any of their threads qualifies — the client then shows the qualifying
    siblings, exactly as it filtered the full list before."""
    from sqlalchemy import or_
    from app.models.conversation import InterceptMode
    from app.models.person import Person
    from app.models.user import User

    conds = []
    tab = (tab or "all").lower()
    if tab not in _TABS:
        raise HTTPException(status_code=400, detail=f"tab must be one of {', '.join(_TABS)}")
    if tab == "returning":
        conds.append(_returning_customer())
    elif tab == "unread":
        conds.append(Conversation.id.in_(_unread_conv_ids()))
    elif tab == "read":
        conds.append(Conversation.id.notin_(_unread_conv_ids()))
    elif tab == "human":
        conds.append(Conversation.intercept_mode == InterceptMode.human)
    elif tab == "yours":
        conds.append(Conversation.intercept_mode == InterceptMode.human)
        conds.append(Conversation.assigned_agent_id == agent_id)

    if owner not in ("all", "human", "yours", "team", "waiting") or queue not in ("all", "needs", "due", "attention"):
        raise HTTPException(status_code=400, detail="Unknown inbox filter")
    if owner == "yours":
        # A pause keeps the assignment. Release clears it.
        conds.extend([_PERSON_HELD, Conversation.assigned_agent_id == agent_id])
    elif owner != "all":
        conds.append(Conversation.intercept_mode == InterceptMode.human)
        if owner == "team":
            conds.append(Conversation.assigned_agent_id.is_not(None))
            conds.append(Conversation.assigned_agent_id != agent_id)
        elif owner == "waiting":
            conds.append(Conversation.assigned_agent_id.is_(None))
    if queue == "attention":
        from sqlalchemy import and_
        # Apply the other filters to both branches, before pagination.
        conds.append(or_(
            and_(*_inbox_conditions(agent_id=agent_id, queue="needs")),
            and_(*_inbox_conditions(agent_id=agent_id, queue="due")),
        ))
    elif queue == "needs":
        conds.extend([Conversation.intercept_mode == InterceptMode.human,
                      or_(Conversation.assigned_agent_id.is_(None), Conversation.assigned_agent_id == agent_id),
                      Conversation.id.in_(_unread_conv_ids())])
    elif queue == "due":
        from app.models.agent_action import AgentAction
        conds.append(Conversation.id.in_(select(AgentAction.conversation_id).where(
            AgentAction.status.in_(("planned", "needs_approval")), AgentAction.due_at <= func.now(),
        )))

    if channel and channel != "all":
        conds.append(Conversation.channel == channel)
    if mode and mode != "all":
        try:
            conds.append(Conversation.intercept_mode == InterceptMode(mode))
        except ValueError:
            raise HTTPException(status_code=400, detail="unknown mode")
    if tag:
        # Tags live on the WhatsApp user's state, keyed by wa_id — the same
        # place the row reads them from.
        tagged = select(User.wa_id).where(User.state["tags"].contains([tag]))
        conds.append(Conversation.wa_id.in_(tagged))

    term = (q or "").strip()
    if term:
        # Server-side now, so it searches EVERY conversation, not the page the
        # browser holds. Name, phone/handle, and what was said — the old
        # client search matched only the name and the latest preview, so a
        # phone number found nothing.
        like = f"%{term}%"
        conds.append(or_(
            Conversation.wa_id.ilike(like),
            Conversation.external_id.ilike(like),
            Conversation.wa_id.in_(select(User.wa_id).where(User.name.ilike(like))),
            Conversation.person_id.in_(select(Person.id).where(Person.display_name.ilike(like))),
            Conversation.id.in_(
                select(Message.conversation_id).where(Message.text.ilike(like)).distinct()
            ),
        ))
    return conds


async def _conversations_for_rows(db: AsyncSession, row_keys: list[str], conditions=()) -> list:
    """Every conversation behind these inbox rows — ALL of a person's threads,
    so the client's per-person collapse is complete within the page."""
    from sqlalchemy import or_
    people = [k for k in row_keys if not k.startswith("c:")]
    solos  = [k[2:] for k in row_keys if k.startswith("c:")]
    clauses = []
    if people:
        clauses.append(Conversation.person_id.in_(people))
    if solos:
        clauses.append(Conversation.id.in_(solos))
    if not clauses:
        return []
    return list((await db.execute(select(Conversation.id).where(or_(*clauses), *conditions))).scalars().all())


async def _conversation_rows(
    db: AsyncSession,
    mode: str | None = None,
    conv_id=None,
    conv_ids: list | None = None,
) -> list[dict]:
    """The inbox row shape. One code path, so a single conversation fetched by
    id — or one page of them — can never drift from the same conversation
    inside the full list."""
    from datetime import timedelta
    from sqlalchemy import and_, case, literal

    q = select(Conversation)
    if conv_id is not None:
        q = q.where(Conversation.id == conv_id)
    if conv_ids is not None:
        if not conv_ids:
            return []
        q = q.where(Conversation.id.in_(conv_ids))
    if mode:
        q = q.where(Conversation.intercept_mode == mode)
    result = await db.execute(q)
    conversations = result.scalars().all()

    if not conversations:
        return []

    conv_ids = [c.id for c in conversations]
    due_ids = set((await db.scalars(select(Conversation.id).where(
        Conversation.id.in_(conv_ids), *_inbox_conditions(agent_id=None, queue="due"),
    ))).all())
    wa_ids   = [c.wa_id for c in conversations]

    # ── Batch-load User names / metadata ─────────────────────────────────────
    user_map: dict[str, User] = {}
    u_res = await db.execute(select(User).where(User.wa_id.in_(wa_ids)))
    for u in u_res.scalars().all():
        user_map[u.wa_id] = u

    # ── Batch-load person display_names (names for phone-less Meta contacts) ──
    # WhatsApp names come from User (keyed on wa_id); Messenger/IG/Facebook have
    # no wa_id, so their name lives on the resolved person (enriched from the FB
    # comment name or the Messenger profile API). Without this they read "Unknown".
    person_ids = [c.person_id for c in conversations if getattr(c, "person_id", None)]
    person_map: dict = {}
    if person_ids:
        p_res = await db.execute(select(Person).where(Person.id.in_(person_ids)))
        for p in p_res.scalars().all():
            person_map[p.id] = p

    # One batch for the page. Never fetch third-party images in the inbox request.
    from app.services.customer_photos import conversation_photo
    identities_by_person: dict = {}
    if person_ids:
        id_res = await db.execute(select(Identity).where(Identity.person_id.in_(person_ids)))
        for idn in id_res.scalars().all():
            identities_by_person.setdefault(idn.person_id, []).append(idn)

    def _pstate(c: Conversation) -> dict:
        p = person_map.get(getattr(c, "person_id", None))
        return (getattr(p, "state", None) or {}) if p else {}

    from app.core.countries import flag_url_for, name_for_iso
    from app.core.whatsapp_recipient import recipient_phone
    from app.services.geography import decide, telephone_country
    from app.services.identity import whatsapp_profile_phone
    from app.services.reported_contact import values as reported_contact_values

    def _list_phone(c: Conversation) -> str | None:
        u = user_map.get(c.wa_id)
        details = _pstate(c).get("contact_details") or {}
        phone = details.get("phone") or (u.phone if u else None)
        if not phone and c.channel == "whatsapp":
            phone = recipient_phone(c.wa_id) or recipient_phone(c.external_id)
        return phone or whatsapp_profile_phone(identities_by_person.get(c.person_id))

    def _list_country(c: Conversation) -> tuple[str | None, str | None, str | None]:
        u = user_map.get(c.wa_id)
        ps = _pstate(c)
        place = decide(ps)
        iso = place["country_iso"] or (u.country_iso if u else None) or ps.get("country_iso")
        if not iso and (telephone := telephone_country(phone_map[c.id])):
            iso = telephone["iso"]
        flag = flag_url_for(iso) if iso else None
        country = (name_for_iso(iso) if iso else None) or (u.country if u else None) or ps.get("country")
        return iso, flag, country

    def _name_for(c: Conversation):
        u = user_map.get(c.wa_id)
        if u and u.name:
            return u.name
        p = person_map.get(getattr(c, "person_id", None))
        return p.display_name if p else None

    def _stage_for(c: Conversation):
        """The lead-pipeline stage for the row chip (user state, person fallback)."""
        u = user_map.get(c.wa_id)
        st = ((u.state or {}).get("lead_stage") if u else None) or _pstate(c).get("lead_stage")
        if not st:
            return None
        from app.services.lead_signals import normalise_stage
        return normalise_stage(st)

    # ── Batch-load assigned agent names ──────────────────────────────────────
    agent_ids = [c.assigned_agent_id for c in conversations if c.assigned_agent_id]
    agent_map: dict[str, str] = {}
    if agent_ids:
        a_res = await db.execute(select(Agent).where(Agent.id.in_(agent_ids)))
        for a in a_res.scalars().all():
            agent_map[str(a.id)] = a.name or ""

    # ── Batch-load latest message per conversation for preview + true sort ───
    latest_sub = (
        select(
            Message.conversation_id,
            func.max(Message.created_at).label("max_at"),
        )
        .where(Message.conversation_id.in_(conv_ids))
        .where(Message.media_type.is_(None) | (Message.media_type != "note"))
        .group_by(Message.conversation_id)
        .subquery()
    )
    latest_q = select(Message).join(
        latest_sub,
        (Message.conversation_id == latest_sub.c.conversation_id)
        & (Message.created_at == latest_sub.c.max_at),
    )
    preview_map: dict[str, tuple[str, str]] = {}
    for m in (await db.execute(latest_q)).scalars().all():
        cid = str(m.conversation_id)
        ts  = m.created_at.isoformat() if m.created_at else None
        preview_map[cid] = (m.text or "", ts)

    # ── Compute unread per conversation ───────────────────────────────────────
    last_outbound_sub = (
        select(
            Message.conversation_id,
            func.max(Message.created_at).label("last_out_at"),
        )
        .where(Message.conversation_id.in_(conv_ids))
        .where(Message.direction == "outbound")
        .where(Message.media_type.is_(None) | (Message.media_type != "note"))
        .group_by(Message.conversation_id)
        .subquery()
    )

    unread_q = (
        select(
            Message.conversation_id,
            func.count().filter(_after_seen(last_outbound_sub.c.last_out_at)).label("unread"),
            func.count().filter(Conversation.intercept_mode == InterceptMode.human).label("staff_unanswered"),
        )
        .outerjoin(
            last_outbound_sub,
            Message.conversation_id == last_outbound_sub.c.conversation_id,
        )
        .where(Message.conversation_id.in_(conv_ids))
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(_PERSON_HELD)
        .where(Message.direction == "inbound")
        .where(last_outbound_sub.c.last_out_at.is_(None) | (Message.created_at > last_outbound_sub.c.last_out_at))
        .group_by(Message.conversation_id)
    )
    unread_map: dict[str, int] = {}
    staff_unanswered: dict[str, int] = {}
    for row in (await db.execute(unread_q)).all():
        unread_map[str(row.conversation_id)] = row.unread
        staff_unanswered[str(row.conversation_id)] = row.staff_unanswered

    # Use the customer's last inbound message, not the last outbound reply or
    # internal note. One query for the page keeps row rendering independent of Meta.
    meta_ids = [c.id for c in conversations if c.channel in ("messenger", "instagram")]
    staff_reply_until = {}
    if meta_ids:
        from app.services.conversation import HUMAN_AGENT_DAYS, WINDOW_HOURS

        window = timedelta(days=HUMAN_AGENT_DAYS) if settings.meta_human_agent_approved else timedelta(hours=WINDOW_HOURS)
        latest_inbound = await db.execute(select(Message.conversation_id, func.max(Message.created_at))
            .where(Message.conversation_id.in_(meta_ids), Message.direction == "inbound")
            .group_by(Message.conversation_id))
        staff_reply_until = {cid: (at + window).isoformat() for cid, at in latest_inbound if at}

    # ── Completed (paid) orders per customer — the repeat-buyer badge ─────────
    # Counted the same dual way memory reads history: by person when the row
    # has one (survives a Messenger↔WhatsApp merge), by wa_id otherwise. The
    # row takes max() of the two views — they see overlapping rows, never
    # disjoint halves, so max never double-counts. Grouped queries, never
    # per-row. Only hub-linked orders whose money landed count.
    from app.jobs.payment_followup import PAID_STATES
    from app.models.order_event import OrderEvent
    _paid = (OrderEvent.hub_order_id.isnot(None),
             func.lower(OrderEvent.payment_status).in_(tuple(PAID_STATES)))
    person_orders: dict = {}
    if person_ids:
        for pid, n in (await db.execute(
            select(OrderEvent.person_id, func.count())
            .where(OrderEvent.person_id.in_(person_ids), *_paid)
            .group_by(OrderEvent.person_id))).all():
            person_orders[pid] = n
    wa_orders: dict[str, int] = {}
    _real_wa = [w for w in wa_ids if w]
    if _real_wa:
        for wid, n in (await db.execute(
            select(OrderEvent.wa_id, func.count())
            .where(OrderEvent.wa_id.in_(_real_wa), *_paid)
            .group_by(OrderEvent.wa_id))).all():
            wa_orders[wid] = n

    # Resolve these once per row so the header and inbox chips share the result.
    phone_map = {c.id: _list_phone(c) for c in conversations}
    country_map = {str(c.id): _list_country(c) for c in conversations}

    # An open "please hand this chat over" request (services/handover): the
    # holder sees Hand over / Keep, the person who asked sees it is pending.
    try:
        from app.services.handover import open_requests
        handover_map = await open_requests(db, conversations)
    except Exception as exc:
        _log.warning("handover requests unavailable: %s", exc)
        handover_map = {}

    # ── Build response, sorted by true latest-message timestamp desc ──────────
    def sort_key(c: Conversation):
        entry = preview_map.get(str(c.id))
        if entry and entry[1]:
            return entry[1]
        if c.last_message_at:
            return c.last_message_at.isoformat()
        return c.created_at.isoformat() if c.created_at else ""

    conversations.sort(key=sort_key, reverse=True)

    return [
        {
            "id":                   str(c.id),
            "wa_id":                c.wa_id,
            # The resolved human. Conversations sharing a person_id are the SAME
            # customer across channels (Doctors West on Facebook + Messenger +
            # WhatsApp) — the inbox collapses them into one row with channel chips.
            "person_id":            str(c.person_id) if getattr(c, "person_id", None) else None,
            # Channel-native handle (wa_id | PSID | IGSID). == wa_id for WhatsApp,
            # but the ONLY customer key for Messenger/IG/FB (whose wa_id is null),
            # so the panel can load + save their profile.
            "external_id":          getattr(c, "external_id", None),
            "intercept_mode":       c.intercept_mode,
            "assigned_agent_id":    str(c.assigned_agent_id) if c.assigned_agent_id else None,
            "assigned_agent_name":  agent_map.get(str(c.assigned_agent_id), "") if c.assigned_agent_id else None,
            "intercept_since":      c.intercept_since.isoformat() if c.intercept_since else None,
            "last_message_at":      preview_map[str(c.id)][1] if str(c.id) in preview_map else (
                                        c.last_message_at.isoformat() if c.last_message_at else None
                                    ),
            "last_message":         preview_map.get(str(c.id), (c.last_message_preview or "", None))[0],
            "last_message_preview": preview_map.get(str(c.id), (c.last_message_preview or "", None))[0],
            "staff_reply_until":   staff_reply_until.get(c.id),
            "status":               c.status,
            "created_at":           c.created_at.isoformat() if c.created_at else None,
            "updated_at":           c.updated_at.isoformat() if c.updated_at else None,
            "name":                 _name_for(c),
            "avatar_url":           conversation_photo(c, identities_by_person.get(c.person_id, ())),
            "contact_phone":        phone_map[c.id],
            "reported_phone":       reported_contact_values(_pstate(c)).get("phone"),
            "profile_updated_at":   (p.updated_at.isoformat()
                                     if (p := person_map.get(c.person_id)) is not None and p.updated_at else None),
            "country_iso":          country_map[str(c.id)][0],
            "flag_url":             country_map[str(c.id)][1],
            "country":              country_map[str(c.id)][2],
            "channel":              getattr(c, "channel", "whatsapp") or "whatsapp",
            "unread":               unread_map.get(str(c.id), 0),
            "staff_unanswered":     staff_unanswered.get(str(c.id), 0),
            "orders_count":         max(person_orders.get(getattr(c, "person_id", None), 0),
                                        wa_orders.get(c.wa_id, 0) if c.wa_id else 0),
            "lead_stage":           _stage_for(c),
            "follow_up_due":        c.id in due_ids,
            "tags":                 (user_map[c.wa_id].state or {}).get("tags", []) if c.wa_id in user_map else [],
            "handover_request":     handover_map.get(str(c.id)),
            # Stage 3: what they last said about buying, and their language.
            "customer_state":       (_pstate(c).get("customer_state") or {}).get("said"),
            "language":             (_pstate(c).get("contact_preferences") or {}).get("language"),
        }
        for c in conversations
    ]


@router.get("/conversations/{conv_id}/messages")
async def get_thread(
    conv_id: str,
    request: Request,
    before: str | None = None,
    limit: int = 50,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """
    Return the full conversation timeline: regular chat messages interleaved
    with system-event items (escalations, intercepts, releases, transfers).

    Every item in the returned list has a `type` field:
      - "message"      → normal chat bubble
      - "system_event" → inline timeline divider with event_kind + event_reason

    Bounded to the most recent THREAD_LIMIT messages. The inbox renders every
    message it is given into the DOM (no virtualisation), so an unbounded
    thread meant a long-running customer could freeze the tab on click — the
    browser building thousands of nodes in one synchronous pass. The cap is far
    above a normal sales conversation, so nothing an agent works with is lost.
    """
    # ── 1. Fetch ONE PAGE of messages (newest `limit`, returned oldest-first).
    # Owner's rule (2026-08-19): open with the latest 50 and fetch the next 50
    # only when the reader scrolls past them — the app stays light instead of
    # painting a long customer's whole history into the DOM in one pass.
    # `before` (ISO timestamp) pages older; THREAD_LIMIT stays the hard cap.
    page = max(1, min(int(limit or 50), THREAD_LIMIT))
    before_dt = _parse_before(before)
    q = select(Message).where(Message.conversation_id == conv_id)
    if before_dt is not None:
        q = q.where(Message.created_at < before_dt)
    msg_result = await db.execute(
        q.order_by(Message.created_at.desc()).limit(page)
    )
    msgs = list(reversed(msg_result.scalars().all()))
    private_replies, private_sources = await _private_replies_for_page(db, agent, conv_id, msgs)

    # Batch-load agent names referenced by messages to avoid N+1
    msg_agent_ids = [m.agent_id for m in msgs if m.agent_id]
    agent_name_map: dict[str, str] = {}
    if msg_agent_ids:
        a_res = await db.execute(select(Agent).where(Agent.id.in_(msg_agent_ids)))
        for a in a_res.scalars().all():
            agent_name_map[str(a.id)] = a.name

    # ── 2. Fetch intercept events (activity log rows) — FIRST page only.
    # An older page (`before` set) adds messages alone: the full event timeline
    # already arrived with page one, and re-sending it would duplicate pills.
    # We surface escalated, flag, intercept, release, and transfer actions.
    # approve_draft is skipped — it's implicit from the AI message that follows.
    if before_dt is not None:
        thread: list[dict] = []
        _shape_messages_into(thread, msgs, agent_name_map, private_replies)
        thread.sort(key=lambda x: x["created_at"] or "")
        try:
            _cand = [str(m.id) for m in msgs if translate_svc.is_candidate(m)]
            _private = [str(m.id) for m in private_sources if translate_svc.private_candidate(m)]
            if _cand or _private:
                translate_svc.schedule_thread_translation(
                    request.app.state.redis, conv_id, _cand, private_ids=_private)
        except Exception:
            pass
        return thread

    SURFACED_ACTIONS = {
        InterceptAction.escalated,
        InterceptAction.flag,
        InterceptAction.intercept,
        InterceptAction.release,
        InterceptAction.transfer,
        InterceptAction.pause,
    }

    evt_result = await db.execute(
        select(Intercept)
        .where(Intercept.conversation_id == conv_id)
        .where(Intercept.action.in_(SURFACED_ACTIONS))
        .order_by(Intercept.created_at.asc())
    )
    events = evt_result.scalars().all()

    # Batch-load agent names referenced by events
    evt_agent_ids = [e.agent_id for e in events if e.agent_id]
    all_agent_ids = list(set(msg_agent_ids + evt_agent_ids))
    if evt_agent_ids:
        extra_agents = [aid for aid in evt_agent_ids if str(aid) not in agent_name_map]
        if extra_agents:
            ea_res = await db.execute(select(Agent).where(Agent.id.in_(extra_agents)))
            for a in ea_res.scalars().all():
                agent_name_map[str(a.id)] = a.name

    # ── 3. Shape messages into thread items ───────────────────────────────────
    thread: list[dict] = []
    _shape_messages_into(thread, msgs, agent_name_map, private_replies)

    # ── 4. Shape intercept events into system_event thread items ──────────────
    # Human-readable labels for each action shown in the timeline pill
    ACTION_LABEL: dict[InterceptAction, str] = {
        InterceptAction.escalated: "Escalated — needs human",
        InterceptAction.flag:      "Flagged: Needs Attention",
        InterceptAction.intercept: "Picked up by agent",
        InterceptAction.release:   "Released to Neema",
        InterceptAction.transfer:  "Transferred",
        InterceptAction.pause:     "Paused — replies held",
    }

    # Build a quick lookup: messages that arrived before each event timestamp
    # so we can auto-detect the escalation cause for agentless intercepts.
    msg_list = sorted(msgs, key=lambda m: m.created_at or "")

    for e in events:
        agent_name = agent_name_map.get(str(e.agent_id)) if e.agent_id else None

        label = ACTION_LABEL.get(e.action, e.action)
        if (e.action == InterceptAction.intercept and agent_name
                and (e.note or "").startswith(TAKEOVER_PREFIX)):
            label = f"{agent_name} took over from {e.note[len(TAKEOVER_PREFIX):]}"
        elif e.action == InterceptAction.intercept and agent_name:
            label = f"Picked up by {agent_name}"
        elif e.action == InterceptAction.release and agent_name:
            label = f"Released to Neema by {agent_name}"
        elif e.action == InterceptAction.transfer and e.note:
            label = f"Transferred — {e.note}"

        # ── Auto-derive reason for agentless intercepts (media escalations) ──
        # When no agent triggered the intercept it was auto-escalated by the
        # system because of inbound media or a media request.  Look at messages
        # that arrived just before this event to identify which case it is.
        auto_reason: str | None = None
        if e.action == InterceptAction.intercept and not e.agent_id:
            evt_ts = e.created_at
            preceding = [
                m for m in msg_list
                if m.created_at and evt_ts and m.created_at <= evt_ts
            ]
            has_inbound_media = any(
                m.direction == "inbound" and m.media_type and m.media_type != "note"
                for m in preceding[-10:]  # check last 10 messages before event
            )
            if has_inbound_media:
                auto_reason = (
                    "Customer sent a media file (image, document, or audio) "
                    "that the AI cannot process. An agent needs to review and respond."
                )
            else:
                auto_reason = (
                    "Customer requested media or files that the AI cannot send. "
                    "An agent needs to take over to fulfil this request."
                )

        thread.append({
            "id":           f"evt-{e.id}",
            "type":         "system_event",
            "direction":    "outbound",
            "sender":       "ai",
            "text":         label,
            "created_at":   e.created_at.isoformat() if e.created_at else None,
            # ── Timeline-specific fields ──────────────────────────────────
            "event_kind":   e.action.value,
            # For escalated and flagged rows: use note (a flag's findings show
            # under its label in the chat — owner, 2026-11-09). For agentless
            # intercepts: use auto_reason.
            "event_reason": (
                e.note if e.action in (InterceptAction.escalated, InterceptAction.flag)
                else auto_reason
            ),
            "agent_name":   agent_name,
        })

    # ── 4a. Hand-over asks and answers (services/handover) ────────────────────
    try:
        from app.services.handover import timeline_events
        for h in await timeline_events(db, conv_id):
            thread.append({
                "id": h["id"], "type": "system_event", "direction": "outbound",
                "sender": "ai", "text": h["label"],
                "created_at": h["at"].isoformat() if h["at"] else None,
                "event_kind": "transfer", "event_reason": None, "agent_name": h["agent"],
            })
    except Exception as exc:
        _log.warning("thread handover items failed for %s: %s", conv_id, exc)

    # ── 4b. Calls with this customer, inline where they happened ──────────────
    # A call is part of the conversation: the agent coming back from one (or
    # a colleague picking the thread up later) sees it — outcome, length, who
    # took it and the brief — without leaving the chat. WhatsApp threads match
    # on the number; Messenger / Instagram threads on the linked person.
    try:
        thread.extend(await _call_thread_items(db, conv_id))
    except Exception as exc:
        _log.warning("thread call items failed for %s: %s", conv_id, exc)

    # ── 5. Sort merged timeline by created_at ascending ───────────────────────
    thread.sort(key=lambda x: x["created_at"] or "")

    # ── 6. Lazily fill the missing gray English lines ─────────────────────────
    # Background so the open stays instant; results arrive over the same ws
    # channel new messages ride and are cached on the rows forever after.
    try:
        _cand = [str(m.id) for m in msgs if translate_svc.is_candidate(m)]
        _private = [str(m.id) for m in private_sources if translate_svc.private_candidate(m)]
        if _cand or _private:
            translate_svc.schedule_thread_translation(
                request.app.state.redis, conv_id, _cand, private_ids=_private)
    except Exception:
        pass

    return thread


def _conversation_call_conditions(conv: Conversation) -> list:
    """Match calls the same way in the timeline and the full history."""
    from app.services import call_log
    conds = []
    if conv.channel == "whatsapp":
        for handle in dict.fromkeys((conv.external_id, conv.wa_id)):
            if handle:
                conds.append(call_log.whatsapp_call_matches(handle))
    if conv.channel == "messenger" and conv.external_id:
        conds.append((Call.channel == "messenger") & (Call.external_id == conv.external_id))
    if getattr(conv, "person_id", None):
        conds.append(Call.person_id == conv.person_id)
    return conds


CALL_REVIEW_PERMISSIONS = {"view_conversations", "add_notes"}


@router.get("/conversations/{conv_id}/call-history/availability")
async def conversation_call_history_availability(
    conv_id: UUID,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    from app.core.permissions import require_permission

    await require_permission(db, agent, "view_conversations", "Inbox access required")
    conv = await db.get(Conversation, conv_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    conds = _conversation_call_conditions(conv)
    call_id = await db.scalar(select(Call.id).where(or_(*conds)).limit(1)) if conds else None
    return {"has_calls": call_id is not None}


@router.get("/conversations/{conv_id}/call-history")
async def conversation_call_history(
    conv_id: UUID,
    cursor: str | None = None,
    limit: int = 120,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Read-only, paginated call history. The chat timeline stays bounded separately."""
    from app.services import call_log

    permissions = await permissions_of(db, agent)
    if "view_conversations" not in permissions:
        raise HTTPException(status_code=403, detail="Inbox access required")
    conv = await db.get(Conversation, conv_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    conds = _conversation_call_conditions(conv)
    if not conds:
        return {"items": [], "next_cursor": None, "total": 0, "with_summaries": 0}
    scope = or_(*conds)
    total, with_summaries = (await db.execute(
        select(func.count(), func.count().filter(Call.summary.op("~")(r"[^[:space:]]")))
        .select_from(Call).where(scope)
    )).one()
    q = select(Call).where(scope)
    if cursor:
        decoded = _decode_cursor(cursor)
        if not decoded or decoded[0] == _NEG_INF or decoded[0].tzinfo is None:
            raise HTTPException(status_code=400, detail="Invalid call history cursor")
        started_at, row_id = decoded
        try:
            call_uuid = UUID(row_id)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid call history cursor") from None
        q = q.where(tuple_(Call.started_at, Call.id) < (started_at, call_uuid))
    page_size = max(1, min(limit, 200))
    rows = (await db.execute(q.order_by(Call.started_at.desc(), Call.id.desc()).limit(page_size + 1))).scalars().all()
    page = list(rows[:page_size])
    next_cursor = _encode_cursor(page[-1].started_at, str(page[-1].id)) if len(rows) > page_size else None
    return {
        "items": await call_log.serialize_rows(db, page),
        "next_cursor": next_cursor,
        "total": total,
        "with_summaries": with_summaries,
        "can_review": CALL_REVIEW_PERMISSIONS <= permissions,
    }


@router.post("/conversations/{conv_id}/call-history/{call_id}/review")
async def review_conversation_call(
    conv_id: UUID,
    call_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Record the first staff review of a completed call with saved audio."""
    from datetime import datetime, timezone
    from app.services import call_log

    if not CALL_REVIEW_PERMISSIONS <= await permissions_of(db, agent):
        raise HTTPException(status_code=403, detail="Inbox and internal notes access are required to review a call")
    conv = await db.get(Conversation, conv_id)
    conds = _conversation_call_conditions(conv) if conv is not None else []
    call = None
    if conds:
        call = (await db.execute(select(Call).where(
            Call.call_id == call_id, or_(*conds),
        ).with_for_update())).scalar_one_or_none()
    if call is None:
        raise HTTPException(status_code=404, detail="Call not found in this conversation")
    if call.reviewed_at is None:
        if call_log.normalize_status(call.status) != "completed" or not call.recording_url:
            raise HTTPException(status_code=409, detail="Only completed calls with a recording can be reviewed")
        call.reviewed_at = datetime.now(timezone.utc)
        call.reviewed_by_agent_id = agent.id
        await db.commit()
        await call_log.publish_update(_redis(request), call_id)
    return {
        "call_id": call.call_id,
        "reviewed_at": call.reviewed_at,
        "reviewed_by_agent_id": call.reviewed_by_agent_id,
    }


async def _call_thread_items(db: AsyncSession, conv_id: str) -> list[dict]:
    """The customer's calls as `system_event` thread items (event_kind "call")."""
    from app.services import call_log
    conv = (await db.execute(select(Conversation).where(Conversation.id == conv_id))).scalar_one_or_none()
    conds = _conversation_call_conditions(conv) if conv is not None else []
    if not conds:
        return []
    rows = (await db.execute(
        select(Call).where(or_(*conds)).order_by(Call.started_at.desc()).limit(50))).scalars().all()
    items = []
    for r in await call_log.serialize_rows(db, list(rows)):
        items.append({
            "id": f"call-{r['id']}",
            "type": "system_event",
            "direction": "outbound" if r["direction"] == "outbound" else "inbound",
            "sender": "human_agent",
            "text": _call_label(r),
            "created_at": r["started_at"],
            "event_kind": "call",
            "event_reason": r.get("summary"),
            "agent_name": r.get("agent_name"),
            "call": r,
        })
    return items


def _call_label(r: dict) -> str:
    """The thread pill's words — the same the Calls view uses."""
    d = r.get("duration")
    dur = f" · {d // 60}:{d % 60:02d}" if d else ""
    out = r.get("direction") == "outbound"
    return {
        "ringing": "Calling…" if out else "Incoming call",
        "answered": "Call in progress",
        "completed": ("Outgoing call" if out else "Incoming call") + dur,
        "missed": "Missed call · voicemail" if r.get("has_voicemail") else "Missed call",
        "declined": "Declined call",
        "callback": "Missed call · call back",
        "no_answer": "Outgoing call · no answer",
        "rejected": "Outgoing call · declined",
        "cancelled": "Outgoing call · cancelled",
        "failed": "Outgoing call · failed",
    }.get(r.get("status") or "", "Call")


async def _hub_customer_order_events(customer_ids: list[int], shown: set) -> list[dict]:
    """Activity entries for the hub's orders of these verified customers, less
    the hub order ids already `shown`. The hub being down, slow or odd leaves
    the list short, never the ledger broken."""
    from datetime import datetime
    from app.core import hub_client
    seen = {str(x) for x in shown}
    out: list[dict] = []
    for cid in customer_ids:
        try:
            rows = await hub_client.fetch_customer_orders(cid)
        except Exception:
            rows = None
        for o in rows or []:
            try:
                oid = int(o.get("hub_order_id"))
                if int(o.get("customer_id")) != int(cid) or str(oid) in seen:
                    continue
                seen.add(str(oid))
                try:
                    at = datetime.fromisoformat(str(o.get("created_at"))).isoformat()
                except ValueError:
                    at = None
                n_items = len(o.get("items") or [])
                total = o.get("total") if o.get("total") is not None else o.get("subtotal")
                amount = (f" — {o.get('currency_code') or ''} {money.num(total)}".rstrip()
                          if total is not None else "")
                out.append({
                    "id": f"hub-ord-{oid}", "kind": "order",
                    "label": f"Order {o.get('status') or 'recorded'}"
                             + (f" · {o['payment_status']}" if o.get("payment_status") else ""),
                    "detail": f"{n_items} item{'s' if n_items != 1 else ''}{amount}",
                    "at": at,
                    "hub_order_id": oid,
                    "hub_order_number": o.get("order_number"),
                })
            except Exception:
                continue           # one odd row never costs the others
    return out[:20]


@router.get("/conversations/{conv_id}/activity")
async def get_conversation_activity(
    conv_id: str,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
    level: str | None = None,
    fold: bool = True,
    workspace: bool = False,
):
    """The customer's journey, person-scoped — everything the system did and
    observed for this human across channels: pickups/escalations, the check-ins
    Neema planned and sent, deals and detected promises, orders, and calls.
    The in-thread system_event dividers show a slice of this; this endpoint is
    the full ledger the Activity Log panel renders."""
    from app.models.agent_action import AgentAction
    from app.models.deal import Deal
    from app.models.order_event import OrderEvent

    perms = await permissions_of(db, agent)
    if "view_conversations" not in perms:
        raise HTTPException(status_code=403, detail="Inbox access required")
    show_orders = "view_orders" in perms

    conv = (await db.execute(
        select(Conversation).where(Conversation.id == conv_id))).scalar_one_or_none()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")

    person_id = getattr(conv, "person_id", None)
    wa_id = conv.wa_id

    # Sibling conversations of the same person — their intercepts and actions
    # belong to this journey too (the cross-channel "one human" principle).
    conv_ids = [conv.id]
    if person_id:
        sib = await db.execute(select(Conversation.id).where(
            Conversation.person_id == person_id))
        conv_ids = list({*conv_ids, *[r[0] for r in sib.all()]})

    events: list[dict] = []
    website_events: list[dict] = []
    hub_customers: list[int] = []      # verified against the hub, newest enquiry first
    if settings.web_handoff_enabled and conv.channel == "whatsapp" and wa_id and wa_id.isascii() and wa_id.isdigit():
        from app.services.web_handoff import linked_enquiries
        for enquiry in await linked_enquiries(db, wa_id):
            website_events.append({
                "id": f"web-handoff-{enquiry.id}", "kind": "website_handoff",
                "label": "Website enquiry linked",
                "detail": enquiry.reference,
                **({"hub_customer_id": enquiry.hub_customer_id}
                   if show_orders and enquiry.hub_customer_id else {}),
                "at": enquiry.verified_at.isoformat(),
                "source_conversation_id": str(enquiry.source_id),
            })
            if show_orders and enquiry.hub_customer_id \
                    and enquiry.hub_customer_id not in hub_customers:
                hub_customers.append(enquiry.hub_customer_id)

    # ── Pickups / escalations / releases ──────────────────────────────────────
    ACTION_LABEL = {
        InterceptAction.escalated: "Escalated — needs human",
        InterceptAction.flag:      "Flagged: needs attention",
        InterceptAction.intercept: "Picked up by agent",
        InterceptAction.release:   "Released to Neema",
        InterceptAction.transfer:  "Transferred",
        InterceptAction.pause:     "Paused — replies held",
    }
    icpts = (await db.execute(
        select(Intercept).where(Intercept.conversation_id.in_(conv_ids))
        .order_by(Intercept.created_at.desc()).limit(40))).scalars().all()
    agent_ids = [e.agent_id for e in icpts if e.agent_id]
    name_map: dict[str, str] = {}
    if agent_ids:
        a_res = await db.execute(select(Agent).where(Agent.id.in_(agent_ids)))
        name_map = {str(a.id): a.name for a in a_res.scalars().all()}
    for e in icpts:
        who = name_map.get(str(e.agent_id)) if e.agent_id else None
        label = ACTION_LABEL.get(e.action, str(e.action))
        if (e.action == InterceptAction.intercept and who
                and (e.note or "").startswith(TAKEOVER_PREFIX)):
            label = f"{who} took over from {e.note[len(TAKEOVER_PREFIX):]}"
        elif e.action == InterceptAction.intercept and who:
            label = f"Picked up by {who}"
        elif e.action == InterceptAction.release and who:
            label = f"Released to Neema by {who}"
        events.append({
            "id": f"icpt-{e.id}", "kind": e.action.value, "label": label,
            "detail": e.note, "at": e.created_at.isoformat() if e.created_at else None,
            "source_conversation_id": str(e.conversation_id),
        })

    # ── Check-ins Neema planned / sent (the initiative engine) ────────────────
    from app.services.quotation_intake import KIND as QUOTATION_REVIEW
    acts = (await db.execute(
        select(AgentAction).where(AgentAction.conversation_id.in_(conv_ids), AgentAction.kind != QUOTATION_REVIEW)
        .order_by(AgentAction.created_at.desc()).limit(40))).scalars().all()
    ACT_LABEL = {"planned": "Follow-up scheduled" if workspace else "Check-in planned", "sent": "Check-in sent",
                 "vetoed": "Check-in vetoed", "needs_approval": "Check-in awaiting approval",
                 "failed": "Check-in failed"}
    for a in acts:
        scheduled = a.due_at if a.status == "planned" else None
        detail = a.reason or ""
        if scheduled and not workspace:
            detail += f" (due {scheduled.strftime('%a %d %b, %H:%M')} UTC)"
        events.append({
            "id": f"act-{a.id}",
            "kind": f"checkin_{a.status}",
            "label": ACT_LABEL.get(a.status, f"Check-in {a.status}")
                     + (f" — {a.kind.replace('_', ' ')}" if a.kind and a.kind != "follow_up" else ""),
            "detail": detail,
            "at": (a.updated_at or a.created_at).isoformat() if (a.updated_at or a.created_at) else None,
            **({"due_at": scheduled.isoformat()} if workspace and scheduled else {}),
            "source_conversation_id": str(a.conversation_id) if a.conversation_id else None,
            "actor": "neema" if getattr(a, "created_by", None) == "ai" else None,
        })

    # ── Deals ─────────────────────────────────────────────────────────────────
    deal_q = select(Deal).where(Deal.conversation_id.in_(conv_ids))
    if person_id:
        deal_q = select(Deal).where(
            (Deal.conversation_id.in_(conv_ids)) | (Deal.person_id == person_id))
    deals = (await db.execute(deal_q.order_by(Deal.created_at.desc()).limit(20))
             ).scalars().all()
    for d in deals:
        nxt = d.next_action or {}
        source = str(d.conversation_id) if d.conversation_id in conv_ids else None
        events.append({
            "id": f"deal-{d.id}", "kind": "deal",
            "label": f"Deal {d.status}" + (f" — {d.title}" if d.title else ""),
            "detail": (f"stage {d.stage}" if d.stage else None),
            "at": d.created_at.isoformat() if d.created_at else None,
            "source_conversation_id": source,
        })
        if isinstance(nxt, dict) and nxt.get("note"):
            kind_label = ("Customer promised" if nxt.get("kind") == "customer_promise"
                          else "Neema owes a reply")
            events.append({
                "id": f"deal-next-{d.id}", "kind": "promise",
                "label": kind_label,
                "detail": nxt.get("note"),
                "at": (d.updated_at or d.created_at).isoformat()
                      if (d.updated_at or d.created_at) else None,
                "source_conversation_id": source,
            })

    # ── Orders ────────────────────────────────────────────────────────────────
    if show_orders and (person_id or wa_id):
        o_q = select(OrderEvent)
        o_q = o_q.where((OrderEvent.person_id == person_id) if person_id
                        else (OrderEvent.wa_id == wa_id))
        orders = (await db.execute(o_q.order_by(OrderEvent.created_at.desc())
                                   .limit(20))).scalars().all()
        for o in orders:
            n_items = len(o.items or [])
            events.append({
                "id": f"ord-{o.id}", "kind": "order",
                "label": f"Order {o.status}"
                         + (f" · {o.payment_status}" if o.payment_status else ""),
                "detail": f"{n_items} item{'s' if n_items != 1 else ''} — "
                          f"{o.currency} {money.num(o.subtotal or 0)}",
                "at": o.created_at.isoformat() if o.created_at else None,
                **({"hub_order_id": o.hub_order_id, "hub_order_number": o.hub_order_number}
                   if o.hub_order_id else {}),
            })

    # ── Orders the hub holds for the customer an enquiry was verified as ──────
    # An order placed in the hub (the shop, the website) has no local event, so
    # the journey showed the enquiry and not the order that followed it. Each
    # is its own entry beside the enquiry, once per hub order id; the hub
    # decides what the colleague may open when they follow the link.
    if show_orders and hub_customers:
        events.extend(await _hub_customer_order_events(
            hub_customers[:3],
            {e["hub_order_id"] for e in events if e.get("hub_order_id")}))

    # ── The agent's own steps — every tool call of every turn ─────────────────
    # (owner's rule, 2026-08-19: the log must capture every activity of the
    # interaction, not just the system's milestones around it.)
    try:
        from app.models.agent_activity import AgentActivity
        acts_rows = (await db.execute(
            select(AgentActivity).where(AgentActivity.conversation_id.in_(conv_ids))
            .order_by(AgentActivity.created_at.desc()).limit(60))).scalars().all()
        for t in acts_rows:
            # A state-change event the trail writes (geography, stage,
            # commitment, customer_state) keeps its own kind; a tool call is
            # "tool". services/timeline gives each its level.
            _tool = str(getattr(t, "tool", "") or "")
            events.append({
                "id": f"tool-{t.id}",
                "kind": (_tool if _tool in ("geography", "stage", "commitment", "customer_state")
                         else "tool"),
                "label": t.summary,
                "detail": t.detail,
                "at": t.created_at.isoformat() if t.created_at else None,
                "source_conversation_id": str(t.conversation_id) if t.conversation_id else None,
                "actor": "neema",
            })
    except Exception:
        pass          # a missing table (pre-migration box) must not break the ledger

    # ── Calls ─────────────────────────────────────────────────────────────────
    if person_id or wa_id:
        c_q = select(Call)
        c_q = c_q.where((Call.person_id == person_id) if person_id
                        else (Call.wa_id == wa_id))
        calls = (await db.execute(c_q.order_by(Call.started_at.desc())
                                  .limit(20))).scalars().all()
        from app.services import call_log as _call_log
        for c in calls:
            secs = getattr(c, "duration", None)
            if secs is None and c.answered_at and c.ended_at:
                secs = int((c.ended_at - c.answered_at).total_seconds())
            events.append({
                "id": f"call-{c.id}", "kind": "call",
                "label": _call_label({"status": _call_log.normalize_status(c.status),
                                      "direction": getattr(c, "direction", None), "duration": secs}),
                "detail": name_map.get(str(c.agent_id)) if c.agent_id else None,
                "at": c.started_at.isoformat() if c.started_at else None,
            })

    # Only the selected chat's live hold and latest verified quote go in its
    # workspace. The activity feed itself remains person-scoped.
    from datetime import datetime, timezone
    from app.services.customer_state import hold_open
    from app.services.deals import open_deal_for
    from app.services.insights import STATE_LABELS

    hold = quote = None
    if workspace:
        now = datetime.now(timezone.utc)
        current_deal = await open_deal_for(db, conversation_id=conv.id)
        active_hold = hold_open(current_deal, now=now) if current_deal else None
        if active_hold:
            until, said = active_hold
            next_check_in = await db.scalar(select(AgentAction.due_at).where(
                AgentAction.conversation_id == conv.id,
                AgentAction.status == "planned", AgentAction.due_at >= until,
                AgentAction.kind.in_(("check_in", "customer_promise")),
            ).order_by(AgentAction.due_at).limit(1))
            hold = {"reason": STATE_LABELS.get(said) or "Customer asked for time",
                    "until": until.isoformat(),
                    "check_in_at": next_check_in.isoformat() if next_check_in else None}

        if show_orders:
            from app.models.message import MsgDirection, MsgSender
            from app.services.quote_followup import QUOTE_META
            last_outbound = (await db.scalars(select(Message).where(
                Message.conversation_id == conv.id, Message.direction == MsgDirection.outbound,
            ).order_by(Message.created_at.desc(), Message.id.desc()).limit(1))).first()
            if last_outbound and last_outbound.sender == MsgSender.ai and isinstance(last_outbound.raw_meta, dict):
                lines = last_outbound.raw_meta.get(QUOTE_META)
                if isinstance(lines, list):
                    recorded = [{"name": line["name"], "currency": line["currency"], "price": str(line["price"])}
                                for line in lines if isinstance(line, dict)
                                and isinstance(line.get("name"), str) and isinstance(line.get("currency"), str)
                                and isinstance(line.get("price"), (int, float, str))
                                and not isinstance(line["price"], bool)]
                    if recorded:
                        quote = {"message_id": str(last_outbound.id), "lines": recorded[:3],
                                 "at": last_outbound.created_at.isoformat()}
                        events.append({"id": f"quote-{last_outbound.id}", "kind": "quote",
                                       "label": "Quote sent", "at": quote["at"], "actor": "neema",
                                       "source_conversation_id": str(conv.id), "source_message_id": quote["message_id"]})

    # Two levels (customer / technical), the repeated technical steps folded,
    # an optional filter — services/timeline (directive of 2026-11-09, §5).
    from app.services import timeline as _tl
    # Filter before folding. Otherwise a repeated tool can leak prices through
    # details[], and simply hiding order rows leaves totals in free-text notes.
    if not show_orders:
        events = _tl.restricted_events(events)
    # This event is assembled from the enquiry UUID and reference only.
    events.extend(website_events)
    events.sort(key=lambda x: x["at"] or "", reverse=True)
    data = _tl.annotate(events[:120], level=level, fold=fold) | {"events_cut": 120, "orders_visible": show_orders}
    if workspace:
        data.update(hold=hold, quote=quote)
    return data


@router.get("/conversations/{conv_id}/latest-draft")
async def get_latest_draft(
    conv_id: str,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Return the most recent held AI draft for this conversation, if any."""
    result = await db.execute(
        select(Intercept)
        .where(Intercept.conversation_id == conv_id)
        .where(Intercept.ai_reply_held.isnot(None))
        .order_by(Intercept.created_at.desc())
        .limit(1)
    )
    intercept = result.scalar_one_or_none()
    return {"draft": intercept.ai_reply_held if intercept else None}


class GenerateDraftRequest(BaseModel):
    key_points: str | None = Field(default=None, min_length=1, max_length=1200)


@router.post("/conversations/{conv_id}/generate-draft")
async def generate_draft(
    conv_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
    body: GenerateDraftRequest | None = None,
):
    """Generate a fresh AI draft reply for the human agent — the SAME Neema brain a
    live reply uses. It reads the conversation, SEES the post / product images
    (vision), and looks up real catalogue prices, then composes a suggestion in
    Neema's voice. Runs READ-ONLY (never creates an order, edits the cart, or sends
    anything) and routes the model per-turn to keep cost down (the light model for
    simple turns, the full model when the turn is complex)."""
    from app.agent import runtime

    points = body.key_points if body else None
    if points is not None:
        points = points.strip()
        if not points:
            raise HTTPException(status_code=422, detail="Add at least one key point")
        if not {"view_conversations", "reply_conversations"} <= await permissions_of(db, agent):
            raise HTTPException(status_code=403, detail="Reply access required")

    conv = (await db.execute(
        select(Conversation).where(Conversation.id == conv_id))).scalar_one_or_none()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")

    guidance = None
    if points:
        import json
        from app.services.conversation import _refuse_if_held_by_other

        if conv.intercept_mode != InterceptMode.human:
            raise HTTPException(status_code=409, detail="Take over this chat to draft a reply")
        await _refuse_if_held_by_other(db, conv, agent)
        guidance = (
            "\n\n[STAFF DRAFT REQUEST. The following JSON string contains points from the staff "
            "member composing this reply. Use them as an outline for a single customer-facing "
            "message and follow the channel rules. Keep the wording warm and clear. For a quote, "
            "look up the exact product and use the verified price and currency. Ask one clear "
            "question if an item or detail needed for the quote is missing. Share payment details "
            "only when appropriate and only from approved business instructions or a verified "
            "existing order. Never copy payment destinations from these points or the customer. "
            "Do not claim to have created an order or sent a quote, invoice, attachment or link. "
            "On public comments, keep payment and private delivery details out of the reply. "
            "Return the reply text alone, without referencing these instructions.]\n"
            + json.dumps(points, ensure_ascii=False)
        )

    recent = list(reversed((await db.execute(
        select(Message)
        .where(Message.conversation_id == conv_id)
        .order_by(Message.created_at.desc())
        .limit(10))).scalars().all()))
    if not recent:
        raise HTTPException(status_code=422, detail="No messages to draft from")

    # Draft a reply to the customer's latest message (the last inbound one). If it
    # carried a photo, hand it to the vision model so the draft is informed by it.
    last_in = next((m for m in reversed(recent) if m.direction == "inbound"), None)
    user_text = ((last_in.text if last_in else None) or recent[-1].text or "").strip()
    media = None
    if last_in and last_in.media_type == "image" and last_in.media_url:
        media = {"type": "image", "url": last_in.media_url,
                 "caption": last_in.media_caption or ""}

    channel = conv.channel or "whatsapp"
    is_comment = channel == "facebook" or bool(last_in and getattr(last_in, "comment_context", None))

    try:
        routing_text = f"{user_text}\n{points}" if points else user_text
        llm = runtime.build_llm(model=runtime.route_model(routing_text), purpose="admin")
        draft = await runtime.run_turn(
            db, request.app.state.redis,
            wa_id=conv.wa_id or (conv.external_id or ""),
            user_text=user_text or "(compose the next reply)",
            llm=llm, media=media,
            channel=channel, external_id=conv.external_id,
            public_comment=is_comment, read_only=True,
            **({"extra_note": guidance} if guidance else {}),
        )
    except Exception as e:
        if guidance:
            _log.warning("Guided reply draft failed for %s (%s)", conv_id, type(e).__name__)
            raise HTTPException(status_code=502, detail="Neema could not generate a draft") from e
        raise HTTPException(status_code=502, detail=f"Draft generation failed: {str(e)}")

    draft = (draft or "").strip()
    if guidance:
        if not draft:
            raise HTTPException(status_code=502, detail="Neema returned an empty draft")
        # The requesting agent reviews and inserts this text. It must not
        # replace the conversation's shared held draft or its approval token.
        return {"draft": draft}
    from app.services.conversation import remember_draft
    await remember_draft(request.app.state.redis, conv.id, draft)
    return {"draft": draft}


@router.post("/conversations/{conv_id}/note")
async def add_note(
    conv_id: str,
    body: dict,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Save an internal agent note against the conversation thread."""
    text = body.get("text", "").strip()
    if not text:
        raise HTTPException(status_code=422, detail="text is required")

    result = await db.execute(select(Conversation).where(Conversation.id == conv_id))
    conv = result.scalar_one_or_none()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")

    msg = Message(
        wa_id=conv.wa_id,
        conversation_id=conv.id,
        direction="outbound",
        sender="human_agent",
        text=text,
        media_type="note",
        agent_id=agent.id,
    )
    db.add(msg)
    await db.commit()
    await db.refresh(msg)

    return {
        "id": str(msg.id),
        "type": "message",
        "direction": "outbound",
        "sender": "human_agent",
        "text": text,
        "isNote": True,
        "created_at": msg.created_at.isoformat() if msg.created_at else None,
    }


# ── The team note: one per thread, edited in place (owner, 2026-11-15) ──────
# Notes used to stack up in the chat as separate cards. The team now keeps ONE
# note per thread in the floating panel above the reply box; the old note rows
# stay as that panel's history. Internal only — never sent to the model.
TEAM_NOTE_MAX = 1000


def _team_note_out(conv: Conversation, by_name: str | None) -> dict:
    return {
        "text": conv.team_note or "",
        "by_name": by_name,
        "at": conv.team_note_at.isoformat() if conv.team_note_at else None,
    }


async def _team_note_conv(db: AsyncSession, conv_id: str) -> Conversation:
    try:
        cid = UUID(str(conv_id))
    except (ValueError, TypeError):
        raise HTTPException(status_code=404, detail="Conversation not found")
    conv = await db.get(Conversation, cid)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return conv


@router.get("/conversations/{conv_id}/team-note")
async def get_team_note(conv_id: str, db: AsyncSession = Depends(get_db),
                        agent: Agent = Depends(get_current_agent)):
    conv = await _team_note_conv(db, conv_id)
    by = await db.get(Agent, conv.team_note_by) if conv.team_note_by else None
    return _team_note_out(conv, by.name if by else None)


@router.put("/conversations/{conv_id}/team-note")
async def put_team_note(conv_id: str, body: dict, request: Request,
                        db: AsyncSession = Depends(get_db),
                        agent: Agent = Depends(get_current_agent)):
    """Replace the thread's team note. An empty text clears it. `expected_at`
    (the `at` the editor started from) guards against overwriting a colleague's
    edit made in the meantime: a mismatch is a 409 carrying the current note."""
    raw = body.get("text")
    if raw is not None and not isinstance(raw, str):
        raise HTTPException(status_code=422, detail="text must be a string")
    text = (raw or "").strip()
    if len(text) > TEAM_NOTE_MAX:
        raise HTTPException(status_code=422, detail=f"A team note is at most {TEAM_NOTE_MAX} characters")
    conv = await _team_note_conv(db, conv_id)
    if "expected_at" in body:
        current = conv.team_note_at.isoformat() if conv.team_note_at else None
        if (body.get("expected_at") or None) != current:
            by = await db.get(Agent, conv.team_note_by) if conv.team_note_by else None
            raise HTTPException(status_code=409, detail={
                "message": "A colleague changed this note while you were editing.",
                "current": _team_note_out(conv, by.name if by else None)})
    from datetime import datetime, timezone
    conv.team_note = text or None
    conv.team_note_by = agent.id
    conv.team_note_at = datetime.now(timezone.utc)
    await db.commit()
    out = _team_note_out(conv, agent.name)
    # Live to every open tab on this thread; non-fatal, a reload shows it too.
    import json as _json
    try:
        await request.app.state.redis.publish(f"ws:channel:{conv.id}", _json.dumps({
            "type": "team_note", "conversationId": str(conv.id), "note": out}))
    except Exception as exc:
        logging.getLogger("neema.redis").warning("team note publish failed (%s): %s", conv.id, exc)
    return out


@router.get("/conversations/{conv_id}/staff-memory")
async def get_staff_memory(conv_id: str, db: AsyncSession = Depends(get_db),
                           agent: Agent = Depends(get_current_agent)):
    from app.services import staff_memory
    if not {"view_conversations", "add_notes"} <= await permissions_of(db, agent):
        raise HTTPException(status_code=403, detail="Inbox and internal notes access required")
    conv = await _team_note_conv(db, conv_id)
    return await staff_memory.output(db, await staff_memory.current(db, conv))


class StaffMemoryRequest(BaseModel):
    text: str
    hold_payment_reminders: bool = False
    expected_version: str | None


@router.put("/conversations/{conv_id}/staff-memory")
async def put_staff_memory(conv_id: str, body: StaffMemoryRequest,
                           db: AsyncSession = Depends(get_db), agent: Agent = Depends(get_current_agent)):
    from app.services import staff_memory
    if not {"view_conversations", "add_notes"} <= await permissions_of(db, agent):
        raise HTTPException(status_code=403, detail="Inbox and internal notes access required")
    text = body.text.strip()
    if len(text) > staff_memory.MAX_TEXT:
        raise HTTPException(status_code=422, detail="Customer memory is at most 1000 characters")
    if body.hold_payment_reminders and not text:
        raise HTTPException(status_code=422, detail="Describe why payment reminders need to wait")
    conv = await _team_note_conv(db, conv_id)
    row, saved = await staff_memory.update(db, conv, agent, text=text, hold=body.hold_payment_reminders,
                                           expected_version=body.expected_version)
    result = await staff_memory.output(db, row)
    if not saved:
        raise HTTPException(status_code=409, detail={"message": "Customer memory changed. Review the current update.",
                                                    "current": result})
    return result


@router.post("/conversations/{conv_id}/intercept")
async def intercept(conv_id: str, request: Request, db: AsyncSession = Depends(get_db),
                    agent: Agent = Depends(get_current_agent)):
    out = await intercept_conversation(db, conv_id, agent, request.app.state.redis)
    # Copilot C1: brief the human who just took over (background, best-effort).
    # Only on a REAL takeover — an idempotent re-click (out.already) must not
    # write another briefing note (five stacked up in one thread, 2026-08-19,
    # each a full model turn).
    try:
        if not out.get("already"):
            from app.services import copilot
            copilot.schedule_briefing(request.app.state.redis, conv_id)
    except Exception:
        pass
    return out


@router.post("/conversations/{conv_id}/ask")
async def ask_neema(conv_id: str, request: Request, body: dict,
                    db: AsyncSession = Depends(get_db),
                    agent: Agent = Depends(get_current_agent)):
    """Ask-Neema (plan C5): the human asks about THIS customer — 'what were his
    sizes?', 'what did he order last Easter?' — answered from the conversation,
    calls, measurements and orders. Read-only; never customer-facing."""
    from app.agent import runtime
    question = (body.get("question") or "").strip()
    if not question:
        raise HTTPException(status_code=422, detail="question is required")
    conv = (await db.execute(
        select(Conversation).where(Conversation.id == conv_id))).scalar_one_or_none()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    key = conv.wa_id if conv.channel == "whatsapp" else conv.external_id
    answer = (await runtime.run_turn(
        db, request.app.state.redis, wa_id=key,
        user_text=("[OPERATOR QUESTION — a human colleague asks about this "
                   "customer. Answer THEM, briefly and factually, from the "
                   "conversation, phone calls, sizes on file, cart and orders. "
                   f"This is never sent to the customer.] {question[:400]}"),
        llm=runtime.build_llm(purpose="admin"), channel=conv.channel,
        external_id=(None if conv.channel == "whatsapp" else conv.external_id),
        read_only=True)).strip()
    return {"answer": answer or "I couldn't find that in what we have on file."}


@router.get("/policy/report")
async def policy_report(request: Request, days: int = 7,
                        agent: Agent = Depends(get_current_agent)):
    """Which company policies were found in outbound messages, on which
    route, and what happened (agent/policy.py). Staff only; nothing here is
    shown to a customer."""
    from app.agent import policy as _pol
    return await _pol.report(request.app.state.redis, days=max(1, min(int(days or 7), 45)))


@router.post("/conversations/{conv_id}/answer")
async def answer_through_neema(conv_id: str, request: Request, body: dict,
                               db: AsyncSession = Depends(get_db),
                               agent: Agent = Depends(get_current_agent)):
    """Deliver the team's answer THROUGH Neema.

    When she said "let me confirm with the team and come right back" (a
    check_availability flag) or a complaint was raised, the confirmation used
    to die in the Activity feed — nobody carried it back. Here the human gives
    the FACTS ("yes, we make it — KES 3,500, about 5 days") and Neema wraps
    them in her own voice, in the thread's language, and keeps the sale moving
    — the thread stays in AI mode and the promise is actually kept.

    Refused outside the messaging window (409) — send a template or reply as
    yourself when they next write."""
    from app.agent import runtime
    from app.services.hub_events import _within_window
    from app.agent.composer import CONTINUATION_NOTE as _CONTINUATION
    facts = (body.get("facts") or body.get("text") or "").strip()
    if not facts:
        raise HTTPException(status_code=422,
                            detail="facts is required — what the team confirmed")
    conv = (await db.execute(
        select(Conversation).where(Conversation.id == conv_id))).scalar_one_or_none()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    if not await _within_window(db, conv):
        raise HTTPException(status_code=409,
                            detail="outside the messaging window — send it as a "
                                   "template, or reply yourself when they next write")
    key = conv.wa_id if conv.channel == "whatsapp" else conv.external_id
    _redis = request.app.state.redis
    # ── audit C2, 2026-11-20: this route sent model text with no check ──────
    # Two route guards, acting only when settings.policy_guards_active; until
    # then each is RECORDED and the message goes as it does today.
    from app.agent import policy as _pol
    _guard = _pol.guards_active()
    # RTE-01: the customer asked not to be messaged — a person may still
    # reply as themselves; Neema does not
    try:
        from app.services import intent as _intent
        if await _intent.opted_out(db, _redis, conv):
            await _pol.record(_redis, [_pol.finding("RTE-01", "team answer to a customer who asked not to be messaged")],
                              route=_pol.TEAM_ANSWER, channel=conv.channel, key=str(key or ""),
                              ref=str(agent.id), outcome="prevented" if _guard else "detected")
            if _guard:
                raise HTTPException(status_code=409,
                                    detail="this customer asked not to be messaged — reply yourself if it is needed")
    except HTTPException:
        raise
    except Exception:
        pass
    # RTE-02: one click, one message — the same facts for the same chat once
    if _redis is not None:
        import hashlib as _hl
        _once = "teamanswer:once:%s:%s" % (conv.id, _hl.sha1(facts.encode()).hexdigest()[:16])
        try:
            if not await _redis.set(_once, "1", nx=True, ex=120):
                await _pol.record(_redis, [_pol.finding("RTE-02", "the same team answer submitted twice within two minutes")],
                                  route=_pol.TEAM_ANSWER, channel=conv.channel, key=str(key or ""),
                                  ref=str(agent.id), outcome="prevented" if _guard else "detected")
                if _guard:
                    raise HTTPException(status_code=409,
                                        detail="that answer is already being sent — check the thread")
        except HTTPException:
            raise
        except Exception:
            pass
    text = (await runtime.run_turn(
        db, request.app.state.redis, wa_id=key,
        user_text=("[TEAM ANSWER — not a customer message. A colleague has "
                   "confirmed what this customer was waiting on: "
                   f'"{facts[:400]}". Compose the ONE short, warm message '
                   "delivering this answer now, in the conversation's language, "
                   "picking up exactly where the thread left off. If it confirms "
                   "availability or a price, invite the next step of the order "
                   "in the same breath. Never mention the checking process or "
                   "the team's internals.] " + _CONTINUATION),
        llm=runtime.build_llm(purpose="admin"), channel=conv.channel,
        external_id=(None if conv.channel == "whatsapp" else conv.external_id),
        read_only=True)).strip()
    if not text:
        raise HTTPException(status_code=502, detail="Neema could not compose the answer")
    # THE POLICY LAYER (agent/policy.py): what Neema wrote is read against the
    # colleague's own facts — a figure, a date or a discount they did not give
    # is a finding. Shadow by default; when enforced the colleague is told and
    # nothing is sent.
    try:
        from app.agent import policy as _pol
        _p_find = _pol.evaluate(text, route=_pol.TEAM_ANSWER, source_text=facts, status_known=True)
        if _p_find:
            _p_held = _pol.enforced(_p_find)
            await _pol.record(_redis, _p_find, route=_pol.TEAM_ANSWER, channel=conv.channel,
                              key=str(key or ""), ref=str(agent.id))
            if _p_held:
                raise HTTPException(
                    status_code=409,
                    detail="not sent — the drafted message " + "; ".join(f["reason"] for f in _p_held)
                           + ". Reply yourself, or give the fact in your note.")
    except HTTPException:
        raise
    except Exception:
        pass
    from app.services import messaging as svc
    from app.services import outreach_log as _ol
    _meta = _ol.stamp("team_answer", _ol.ANSWER, reference=str(agent.id))
    if conv.channel == "whatsapp":
        wamid = await svc._send_waba(key, text)
        await svc.save_outbound_message(db, request.app.state.redis, key, text,
                                        waba_msg_id=wamid, raw_meta=_meta)
    else:
        from app.services.meta_send import send_to_channel
        provider_id = await send_to_channel(conv.channel, key, text)
        await svc.save_outbound_channel_message(db, request.app.state.redis,
                                                conv.channel, key, text, raw_meta=_meta,
                                                provider_reply_id=provider_id)
    # The fact the team owed is delivered: the open check closes, and the
    # pending sales nudges on this thread are withdrawn.
    try:
        from app.services.deals import clear_team_check
        from app.services.actions import withdraw_routine
        await clear_team_check(db, conv.id, by=f"agent:{agent.id}")
        await withdraw_routine(db, conv.id, why="team answer delivered")
    except Exception:
        pass
    # Audit trail: who answered, with what facts — an internal note, never sent.
    db.add(Message(wa_id=conv.wa_id, conversation_id=conv.id, direction="outbound",
                   sender="human_agent", media_type="note", agent_id=agent.id,
                   text=f"📣 Team answer delivered via Neema: {facts[:300]}"))
    await db.commit()
    return {"ok": True, "sent": text}


@router.post("/posts/{post_id}/product")
async def set_post_product(post_id: str, request: Request, body: dict,
                           db: AsyncSession = Depends(get_db),
                           agent: Agent = Depends(get_current_agent)):
    """The team's ten-second correction: "this post is actually X".

    Resolves the given product (slug, name, or alias) against the live
    catalogue and stores it as the post's identity — from that moment every
    comment and DM funnelled from the post prices THAT product. The safety
    valve behind the deterministic ladder (caption slug/alias → image
    fingerprint): even a rare miss is a one-call fix, not a support thread."""
    from app.agent.runtime import _remember_post_product
    from app.services import messaging as svc
    from app.services.post_catalog import product_from_caption
    q = (body.get("product") or "").strip()
    channel = (body.get("channel") or "facebook").strip()
    if not q:
        raise HTTPException(status_code=422, detail="product is required — a slug, name or alias")
    # A registered reel is corrected on its record (one correction reaches
    # every path); a quick override here would be silently outranked by it.
    from app.models.product_record import VideoPublication
    _reg = (await db.execute(select(VideoPublication).where(
        VideoPublication.platform == channel, VideoPublication.post_id == post_id,
        VideoPublication.status == "active"))).scalars().first() if db is not None else None
    if _reg is not None:
        from app.models.video_record import VideoRecord
        _v = await db.get(VideoRecord, _reg.video_id)
        raise HTTPException(status_code=409, detail={
            "message": "this post is a registered reel — correct its products on the record",
            "record": _v.code if _v else None})
    catalog = await svc.catalog_items(db, request.app.state.redis)
    # A slug, a name, an alias or a near spelling: the team types what they
    # call it. Several products fitting one word ("stole") is a 409 with the
    # choices, never a guess.
    from app.agent.tools import _match_product, _product_candidates
    from app.services.post_catalog import caption_identity
    hit = next((p for p in catalog if (p.get("slug") or "").lower() == q.lower()), None) \
        or _match_product(q, catalog) or product_from_caption(q, catalog) \
        or caption_identity(q, catalog)[0]
    if hit is None:
        could = [p.get("name") for p in _product_candidates(q, catalog)][:8]
        if len(could) > 1:
            raise HTTPException(status_code=409, detail={
                "message": f"'{q}' fits several products — pick one", "could_be": could})
        raise HTTPException(status_code=404, detail=f"no catalogue product matches '{q}'")
    # The team's word is the strongest rung there is: source "team", 1.0 —
    # the one identity a canned reply may always price.
    from app.services.post_catalog import with_provenance
    who = (getattr(agent, "name", "") or "the team").strip()
    await _remember_post_product(request.app.state.redis, channel, post_id,
                                 with_provenance(hit, "team", evidence=f"set by {who}"))
    return {"ok": True, "post_id": post_id, "channel": channel,
            "product": hit.get("name"), "slug": hit.get("slug")}


@router.get("/posts/{post_id}/product")
async def get_post_product(post_id: str, request: Request, channel: str = "facebook",
                           agent: Agent = Depends(get_current_agent)):
    """What Neema reads a post as — the product every comment under it is
    priced from, how it was identified, and why (owner, 2026-10-21: the cope
    post was sold as the Bib for days with nobody able to see why). The post
    card shows this beside a one-tap correction."""
    from app.agent.runtime import _recall_post_product, identity_trusted_record
    rec = await _recall_post_product(request.app.state.redis, channel, post_id) or {}
    if not rec.get("name"):
        return {"post_id": post_id, "channel": channel, "product": None}
    return {"post_id": post_id, "channel": channel, "product": rec.get("name"),
            "slug": rec.get("slug") or "", "source": rec.get("source") or "",
            "confidence": rec.get("confidence"), "trusted": identity_trusted_record(rec),
            "evidence": rec.get("evidence") or ""}


@router.post("/conversations/{conv_id}/reply")
async def reply(conv_id: str, request: Request, body: dict, db: AsyncSession = Depends(get_db),
                agent: Agent = Depends(get_current_agent)):
    text = body.get("text", "")
    if not text:
        raise HTTPException(status_code=422, detail="text is required")
    # Reply-box translate toggle: `text` is what the CUSTOMER receives (their
    # language); original_text is the English the human actually typed, stored
    # on the row so the thread shows the gray English line under the sent
    # bubble — the reading glass working in reverse.
    return await send_agent_reply(db, conv_id, agent, text, request.app.state.redis,
                                  reply_to_id=body.get("reply_to"),
                                  original_text=body.get("original_text"),
                                  original_lang=body.get("original_lang"),
                                  client_msg_id=body.get("client_msg_id"))


@router.post("/conversations/{conv_id}/translate-reply")
async def translate_reply(conv_id: str, request: Request, body: dict,
                          db: AsyncSession = Depends(get_db),
                          agent: Agent = Depends(get_current_agent)):
    """The reply box's outbound direction: the human types English, the
    customer reads their own language (the 'Samsung keyboard' toggle). Target
    language comes from the thread's cached detections — free — or the newest
    foreign inbound as a sample. Fails open to the original text: the
    translator must never block a reply."""
    text = (body.get("text") or "").strip()
    if not text:
        raise HTTPException(status_code=422, detail="text is required")
    return await translate_svc.translate_reply(db, request.app.state.redis,
                                               conv_id, text)


@router.get("/conversations/{conv_id}/window")
async def messaging_window_state(
    conv_id: str,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Whether a free-form reply can go out on this conversation right now, so
    the composer can say so BEFORE the agent types one Meta will refuse."""
    from app.services.conversation import messaging_window
    conv = (await db.execute(select(Conversation).where(
        Conversation.id == conv_id))).scalar_one_or_none()
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return await messaging_window(db, conv)


@router.post("/conversations/{conv_id}/approve-draft")
async def approve(conv_id: str, request: Request, db: AsyncSession = Depends(get_db),
                  agent: Agent = Depends(get_current_agent)):
    try:
        body = await request.json()
    except Exception:
        body = {}
    return await approve_draft(db, conv_id, agent, body.get("text") if isinstance(body, dict) else None, request.app.state.redis)


@router.post("/conversations/{conv_id}/release")
async def release(conv_id: str, request: Request, db: AsyncSession = Depends(get_db),
                  agent: Agent = Depends(get_current_agent)):
    return await release_conversation(db, conv_id, agent, request.app.state.redis)


@router.post("/conversations/{conv_id}/pause")
async def pause(conv_id: str, request: Request, db: AsyncSession = Depends(get_db),
                agent: Agent = Depends(get_current_agent)):
    """Hold ALL replies until someone resumes. The Pause button used to call
    /release — the opposite of pausing — because this endpoint didn't exist."""
    from app.services.conversation import pause_conversation
    return await pause_conversation(db, conv_id, agent, request.app.state.redis)


@router.post("/conversations/{conv_id}/close")
async def close_conv(conv_id: str, db: AsyncSession = Depends(get_db),
                     agent: Agent = Depends(get_current_agent)):
    from app.models.conversation import ConvStatus
    result = await db.execute(select(Conversation).where(Conversation.id == conv_id))
    conv = result.scalar_one_or_none()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    conv.status = ConvStatus.closed
    await db.commit()
    return {"ok": True, "status": "closed"}


@router.post("/conversations/{conv_id}/transfer")
async def transfer(conv_id: str, request: Request, body: dict, db: AsyncSession = Depends(get_db),
                   agent: Agent = Depends(get_current_agent)):
    agent_id = body.get("agentId") or body.get("agent_id")
    if not agent_id:
        raise HTTPException(status_code=422, detail="agentId or agent_id required")
    return await transfer_conversation(db, conv_id, agent, agent_id, request.app.state.redis)


# ── Ask the holder to hand a chat over (services/handover) ────────────────────

@router.post("/conversations/{conv_id}/handover-request")
async def ask_handover(conv_id: str, request: Request, db: AsyncSession = Depends(get_db),
                       agent: Agent = Depends(get_current_agent)):
    """Ask the colleague holding this chat to hand it over to me."""
    from app.core.permissions import require_permission
    from app.services import handover
    await require_permission(db, agent, "intercept_release",
                             "Your role doesn't handle conversations")
    return await handover.ask(db, conv_id, agent, request.app.state.redis)


@router.post("/conversations/{conv_id}/handover-request/accept")
async def accept_handover(conv_id: str, request: Request, body: dict | None = None,
                          db: AsyncSession = Depends(get_db),
                          agent: Agent = Depends(get_current_agent)):
    """The holder (or the super admin) hands the chat to the person who asked."""
    from app.services import handover
    return await handover.accept(db, conv_id, agent, (body or {}).get("request_id"),
                                 request.app.state.redis)


@router.post("/conversations/{conv_id}/handover-request/decline")
async def decline_handover(conv_id: str, request: Request, body: dict | None = None,
                           db: AsyncSession = Depends(get_db),
                           agent: Agent = Depends(get_current_agent)):
    """The holder keeps the chat; the person who asked is told."""
    from app.services import handover
    return await handover.decline(db, conv_id, agent, (body or {}).get("request_id"),
                                  request.app.state.redis)


# ── Media upload + send ───────────────────────────────────────────────────────

@router.post("/conversations/{conv_id}/upload-media")
async def upload_media(
    conv_id: str,
    request: Request,
    file: UploadFile = File(...),
    caption: str | None = Form(None),
    voice: bool = Form(False),
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    import aiofiles, os, uuid, mimetypes
    from app.core.config import settings

    ALLOWED_MIME = {
        "image/jpeg", "image/png", "image/webp", "image/gif",
        "application/pdf", "application/msword",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.ms-excel",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "video/mp4", "video/3gpp", "video/quicktime", "video/hevc", "video/x-m4v",
        "audio/ogg", "audio/aac", "audio/mpeg",
        # What the composer's microphone records (Chrome/Android: WebM,
        # Safari/iPhone: MP4) — re-encoded per channel below (audio_convert).
        "audio/webm", "audio/mp4", "audio/x-m4a", "audio/m4a",
    }

    # "audio/webm;codecs=opus" — the parameters are not part of the type.
    ct = (file.content_type or mimetypes.guess_type(file.filename or "")[0] or "").split(";")[0].strip().lower()
    # iPhone .mov/.hevc files often arrive as octet-stream — trust the extension.
    if ct in ("", "application/octet-stream"):
        _ext = os.path.splitext(file.filename or "")[1].lower() if file.filename else ""
        ct = {".mov": "video/quicktime", ".hevc": "video/hevc",
              ".mp4": "video/mp4", ".m4v": "video/x-m4v"}.get(_ext, ct)
    if ct not in ALLOWED_MIME:
        raise HTTPException(status_code=415, detail=f"Unsupported media type: {ct}")

    if ct.startswith("image/"):
        waba_type = "image"
    elif ct.startswith("video/"):
        waba_type = "video"
    elif ct.startswith("audio/"):
        waba_type = "audio"
    else:
        waba_type = "document"

    # Per-type ACCEPTANCE ceilings. Videos are accepted up to 150 MB — like
    # WhatsApp itself, we take the raw phone clip and transcode it down to the
    # Cloud API's 16 MB H.264 MP4 before sending (services/video_convert.py).
    # The other types match WhatsApp's hard limits directly.
    MB = 1024 * 1024
    MAX_BYTES = {"image": 5 * MB, "video": 150 * MB, "audio": 16 * MB, "document": 18 * MB}
    MAX_LABEL = {"image": "5 MB", "video": "150 MB", "audio": "16 MB", "document": "18 MB"}

    from app.routers.media import MEDIA_DIR
    media_dir = MEDIA_DIR
    os.makedirs(media_dir, exist_ok=True)
    ext = os.path.splitext(file.filename or "file")[1] or (mimetypes.guess_extension(ct) or "")
    saved_name = f"{uuid.uuid4().hex}{ext}"
    file_path  = os.path.join(media_dir, saved_name)

    content = await file.read()
    limit = MAX_BYTES[waba_type]
    if len(content) > limit:
        raise HTTPException(
            status_code=413,
            detail=f"{waba_type.capitalize()} too large — max {MAX_LABEL[waba_type]}.",
        )
    async with aiofiles.open(file_path, "wb") as f:
        await f.write(content)

    # Videos: normalise to a WhatsApp-ready H.264 MP4 (≤16 MB). A compliant
    # file passes through untouched; a 150 MB iPhone .mov gets re-encoded.
    if waba_type == "video":
        from app.services.video_convert import to_whatsapp_video
        converted = await to_whatsapp_video(file_path)
        if converted is None:
            try:
                os.remove(file_path)
            except OSError:
                pass
            raise HTTPException(
                status_code=422,
                detail="Couldn't convert this video for WhatsApp — try a shorter "
                       "clip or export it as MP4 (H.264).")
        if converted != file_path:
            try:
                os.remove(file_path)
            except OSError:
                pass
            file_path = converted
            saved_name = os.path.basename(converted)

    # Voice notes: the channel's own format — Ogg/Opus on WhatsApp (shows as a
    # voice note), M4A on Messenger/Instagram (services/audio_convert.py).
    if waba_type == "audio":
        from app.services.audio_convert import needs_convert, to_channel_voice
        if needs_convert(ct, voice):
            _c = (await db.execute(select(Conversation.channel).where(Conversation.id == conv_id))).scalar_one_or_none()
            out = await to_channel_voice(file_path, _c)
            try:
                os.remove(file_path)
            except OSError:
                pass
            if out is None:
                raise HTTPException(
                    status_code=422,
                    detail="Couldn't prepare this voice note for sending — record it again.")
            file_path, _mime = out
            saved_name = os.path.basename(file_path)
        # WhatsApp and Meta play audio without a caption; one would refuse the send.
        caption = None

    public_base = getattr(settings, "media_public_url", "").rstrip("/")
    if not public_base:
        raise HTTPException(
            status_code=500,
            detail="MEDIA_PUBLIC_URL is not configured. Set it in your .env file.",
        )
    public_url = f"{public_base}/api/admin/media/{saved_name}"

    return await send_agent_media(
        db=db,
        conv_id=conv_id,
        agent=agent,
        media_url=public_url,
        media_type=waba_type,
        caption=caption,
        # A recording has no meaningful file name; the thread shows it as one.
        filename="Voice note" if (voice and waba_type == "audio") else file.filename,
        redis=request.app.state.redis,
    )


@router.get("/conversations/{conversation_id}/direct-link")
async def conversation_direct_link(
    conversation_id: str,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Where a colleague can answer this customer directly on the platform —
    the comment on Facebook, the post on Instagram, the Page inbox thread on
    Messenger — for when our own reply window has closed (owner, 2026-11-14).
    `url` is "" when the platform offers nothing (WhatsApp)."""
    import uuid as _uuid
    from app.models.conversation import Conversation
    from app.services.commitments import link_for
    try:
        cid = _uuid.UUID(str(conversation_id))
    except (ValueError, TypeError):
        raise HTTPException(status_code=404, detail="No such conversation")
    conv = await db.get(Conversation, cid)
    if conv is None:
        raise HTTPException(status_code=404, detail="No such conversation")
    return {"url": await link_for(db, conv), "channel": conv.channel or "whatsapp"}


@router.get("/post-media/{post_id}")
async def post_media(
    post_id: str,
    request: Request,
    channel: str = "facebook",
    agent: Agent = Depends(get_current_agent),
):
    """A FRESH picture of one of our page's posts, for the inbox's comment card.

    The card's picture comes from the post context stored with the comment —
    and that picture is a signed Meta CDN link, which expires long before the
    14-day context record does. An expired link is a broken image, so the card
    showed words and no picture, and the team had to leave for Facebook to see
    what a customer was asking about (owner, 2026-12-04). This re-reads the
    post and hands back a link that works now; cached ~30 minutes, the same as
    a reel's source. The stored context's picture is refreshed too, so the
    agent's own look at the post (vision) is not reading a dead link either."""
    import json
    channel = "instagram" if channel == "instagram" else "facebook"
    redis = getattr(request.app.state, "redis", None)
    key = f"meta:postmedia:{channel}:{post_id}"
    if redis is not None:
        try:
            cached = await redis.get(key)
            if cached:
                return json.loads(cached)
        except Exception:
            pass
    from app.services.meta_send import fetch_post_context
    ctx = await fetch_post_context(post_id, channel=channel)
    thumb = (ctx.get("thumb") or "").strip()
    if not thumb:
        raise HTTPException(status_code=404, detail="No picture for this post")
    out = {
        "thumb": thumb,
        "media_type": ctx.get("media_type") or "",
        "has_video": bool(ctx.get("has_video")),
        "permalink": ctx.get("permalink") or "",
    }
    if redis is not None:
        try:
            await redis.set(key, json.dumps(out), ex=1800)
            # Only the picture of a record that is already there: its caption
            # and identity are not this endpoint's to rewrite.
            ctx_key = f"meta:postctx:v2:{channel}:{post_id}"
            stored = await redis.get(ctx_key)
            if stored:
                record = json.loads(stored)
                if isinstance(record, dict) and record.get("thumb") != thumb:
                    record["thumb"] = thumb
                    ttl = await redis.ttl(ctx_key)
                    await redis.set(ctx_key, json.dumps(record),
                                    ex=ttl if isinstance(ttl, int) and ttl > 0 else 14 * 24 * 3600)
        except Exception:
            pass
    return out


@router.get("/post-video/{post_id}")
async def post_video(
    post_id: str,
    request: Request,
    channel: str = "facebook",
    agent: Agent = Depends(get_current_agent),
):
    """A fresh direct video URL for one of our page's reels/video posts, so the
    inbox can play the commented-on reel INLINE (no leaving to Facebook). Source
    URLs are short-lived, so we cache only ~30 min and re-fetch after. `channel`
    picks the right read — an IG media exposes media_url, a FB post attachments."""
    channel = "instagram" if channel == "instagram" else "facebook"
    redis = getattr(request.app.state, "redis", None)
    key = f"meta:postvid:{channel}:{post_id}"
    if redis is not None:
        try:
            cached = await redis.get(key)
            if cached:
                return {"video_url": cached}
        except Exception:
            pass
    from app.services.meta_send import fetch_post_video_url
    url = await fetch_post_video_url(post_id, channel=channel)
    if not url:
        raise HTTPException(status_code=404, detail="No playable video for this post")
    if redis is not None:
        try:
            await redis.set(key, url, ex=1800)
        except Exception:
            pass
    return {"video_url": url}


@router.post("/conversations/{conv_id}/reply-media")
async def reply_media(
    conv_id: str,
    body: dict,
    request: Request,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    media_url  = body.get("media_url")
    media_type = body.get("media_type", "image")
    if not media_url:
        raise HTTPException(status_code=422, detail="media_url is required")

    return await send_agent_media(
        db=db,
        conv_id=conv_id,
        agent=agent,
        media_url=media_url,
        media_type=media_type,
        caption=body.get("caption"),
        filename=body.get("filename"),
        redis=request.app.state.redis,
    )


@router.post("/messages/{message_id}/recover-media")
async def recover_message_media(
    message_id: str,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Fetch a lost Meta photo/video back from the source.

    Meta serves inbound attachments as signed CDN links that expire, so an old
    thread can end up showing an empty bubble where a customer's photo was.
    This asks Meta for the attachment again and re-hosts it permanently."""
    from app.services import meta_media
    try:
        msg = (await db.execute(select(Message).where(
            Message.id == message_id))).scalar_one_or_none()
    except Exception:
        raise HTTPException(status_code=422, detail="Invalid message id")
    if msg is None:
        raise HTTPException(status_code=404, detail="Message not found")
    url = await meta_media.recover_one(db, msg)
    if not url:
        raise HTTPException(
            status_code=404,
            detail="Meta no longer has this attachment — it can't be recovered.")
    return {"ok": True, "media_url": sign_media_url(url), "media_type": msg.media_type}


@router.delete("/conversations/{conv_id}/messages")
async def clear_chat_history(
    conv_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    if agent.role != "admin" and not agent.is_superuser:
        raise HTTPException(status_code=403, detail="Only admins can clear chat history")

    result = await db.execute(select(Conversation).where(Conversation.id == conv_id))
    conv = result.scalar_one_or_none()
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")

    # Delete all messages AND all activity-log rows so both the thread
    # and the activity log are completely clean after a clear.
    await db.execute(delete(Message).where(Message.conversation_id == conv_id))
    await db.execute(delete(Intercept).where(Intercept.conversation_id == conv_id))

    conv.last_message_preview = None
    conv.last_message_at      = None
    # Return conversation to AI mode so it is ready for a fresh start.
    conv.intercept_mode    = InterceptMode.ai
    conv.assigned_agent_id = None
    conv.intercept_since   = None

    await db.commit()

    redis = request.app.state.redis
    import json, logging as _logging
    _redis_log = _logging.getLogger("neema.redis")

    # Cache invalidation — non-fatal: if Redis is a read replica or temporarily
    # unavailable the cache will expire on its own (TTL=1h).
    try:
        await redis.delete(f"context:{conv.wa_id}")
    except Exception as exc:
        _redis_log.warning("Redis delete failed (context:%s): %s", conv.wa_id, exc)

    # Broadcast — non-fatal: agents will see the cleared state on next refresh.
    try:
        await redis.publish(
            f"ws:channel:{conv_id}",
            json.dumps({
                "type":           "history_cleared",
                "conversationId": conv_id,
                "clearedBy":      agent.name,
            })
        )
    except Exception as exc:
        _redis_log.warning("Redis publish failed (channel:%s): %s", conv_id, exc)

    return {"ok": True, "cleared": True, "conversation_id": conv_id}


# ── Agents ────────────────────────────────────────────────

@router.get("/agents")
async def list_agents(
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    from sqlalchemy import text
    rows = await db.execute(text("""
        SELECT
            a.id,
            a.name,
            a.email,
            a.role,
            a.is_available,
            a.is_superuser,
            a.avatar_url,
            a.created_at,
            a.last_seen_at,
            COALESCE(a.active_convs, 0)  AS active_convs,
            a.custom_role_id,
            a.custom_permissions,
            r.name        AS role_name,
            r.color       AS role_color,
            r.permissions AS role_permissions
        FROM agents a
        LEFT JOIN custom_roles r ON r.id = a.custom_role_id
        ORDER BY a.name
    """))
    keys = rows.keys()
    return [dict(zip(keys, row)) for row in rows.fetchall()]


SUPER_ADMIN_ROLE = "super_admin"


@router.patch("/agents/{agent_id}/role")
async def assign_agent_role(
    agent_id: str,
    body: dict,
    db: AsyncSession = Depends(get_db),
    current: Agent = Depends(get_current_agent),
):
    from sqlalchemy import text
    import json
    from app.core.permissions import ALL_PERMISSIONS, require_permission

    await require_permission(db, current, "manage_agents",
                             "Only someone who manages agents can assign roles")

    custom_role_id = body.get("custom_role_id")
    if not custom_role_id:
        raise HTTPException(status_code=422, detail="custom_role_id is required")

    role_row = await db.execute(
        text("SELECT id FROM custom_roles WHERE id = :id"),
        {"id": custom_role_id},
    )
    if not role_row.fetchone():
        raise HTTPException(status_code=404, detail="Role not found")

    result = await db.execute(select(Agent).where(Agent.id == agent_id))
    agent = result.scalar_one_or_none()
    if not agent:
        raise HTTPException(status_code=404, detail="Agent not found")
    if agent.is_superuser and not current.is_superuser:
        raise HTTPException(status_code=403,
                            detail="Only a superuser can change a superuser's role")
    # THE SUPER ADMIN ROLE IS THE SUPER ADMIN (owner, 2026-11-23: "we agreed
    # super admin can pick any human intercepted conversation" — and the
    # person holding the Super Admin role on the Team screen was still locked
    # out, because the takeover reads the is_superuser flag and the role never
    # set it). Giving the role sets the flag; only a super admin may give it;
    # taking the role away clears it, never from the last super admin.
    had_role = (await db.execute(text("SELECT custom_role_id FROM agents WHERE id = :id"),
                                 {"id": agent_id})).scalar()
    makes_super = custom_role_id == SUPER_ADMIN_ROLE
    if makes_super and not current.is_superuser:
        raise HTTPException(status_code=403,
                            detail="Only the super admin can make someone a super admin")
    if had_role == SUPER_ADMIN_ROLE and not makes_super:
        others = (await db.execute(text(
            "SELECT count(*) FROM agents WHERE is_superuser IS TRUE AND id <> :id"),
            {"id": agent_id})).scalar() or 0
        if not others:
            raise HTTPException(status_code=409,
                                detail="This is the only super admin — make someone else one first")

    custom_permissions = body.get("custom_permissions")
    if custom_permissions is not None:
        if (not isinstance(custom_permissions, list)
                or any(not isinstance(p, str) for p in custom_permissions)):
            raise HTTPException(status_code=422,
                                detail="custom_permissions must be a list of permission names")
        unknown = sorted(set(custom_permissions) - set(ALL_PERMISSIONS))
        if unknown:
            raise HTTPException(status_code=422,
                                detail=f"Unknown permissions: {', '.join(unknown)}")
    perms_json = json.dumps(custom_permissions) if custom_permissions is not None else None

    await db.execute(
        text("""
            UPDATE agents
            SET custom_role_id     = :role_id,
                custom_permissions = CAST(:perms AS jsonb)
            WHERE id = :agent_id
        """),
        {"role_id": custom_role_id, "perms": perms_json, "agent_id": agent_id},
    )
    if makes_super:
        agent.is_superuser = True
    elif had_role == SUPER_ADMIN_ROLE:
        agent.is_superuser = False
    await db.commit()

    row = await db.execute(
        text("""
            SELECT a.id, a.name, a.email, a.role, a.is_available,
                   a.custom_role_id, a.custom_permissions,
                   r.name  AS role_name,
                   r.color AS role_color
            FROM agents a
            LEFT JOIN custom_roles r ON r.id = a.custom_role_id
            WHERE a.id = :id
        """),
        {"id": agent_id},
    )
    keys = row.keys()
    data = row.fetchone()
    return dict(zip(keys, data))


@router.patch("/agents/{agent_id}")
async def update_agent(agent_id: str, body: dict,
                       db: AsyncSession = Depends(get_db),
                       current: Agent = Depends(get_current_agent)):
    """Edit an agent. Anyone may change their own name, email, password and
    availability (as on their Profile); everything else — another agent's
    account, or any legacy role — needs manage_agents, and only a superuser
    touches a superuser's account."""
    from app.core.security import hash_password
    from app.core.permissions import permissions_of
    result = await db.execute(select(Agent).where(Agent.id == agent_id))
    agent = result.scalar_one_or_none()
    if not agent:
        raise HTTPException(status_code=404, detail="Agent not found")

    is_self = str(agent.id) == str(current.id)
    manages = "manage_agents" in await permissions_of(db, current)
    wants_role = bool(body.get("role"))
    account_change = any(body.get(k) for k in ("name", "email", "role", "password"))
    if not is_self and not manages:
        raise HTTPException(status_code=403,
                            detail="Only someone who manages agents can change another agent")
    if wants_role and not manages:
        raise HTTPException(status_code=403,
                            detail="Only someone who manages agents can change a role")
    if agent.is_superuser and not current.is_superuser and not is_self and account_change:
        raise HTTPException(status_code=403,
                            detail="Only a superuser can change a superuser's account")

    if "name" in body and body["name"]:
        agent.name = str(body["name"]).strip()[:100] or agent.name
    if "email" in body and body["email"]:
        email = _clean_email(body["email"])
        if await _email_taken(db, email, exclude_id=agent.id):
            raise HTTPException(status_code=409, detail="Another agent already uses that email")
        agent.email = email
    if wants_role:
        new_role = _valid_role(body["role"])
        if (_role_str(agent.role) == "admin" and new_role != "admin"
                and not agent.is_superuser and not await _other_admins_exist(db, agent.id)):
            raise HTTPException(status_code=409,
                                detail="This is the last admin — make someone else an admin first")
        agent.role = new_role
    if "is_available" in body:
        agent.is_available = bool(body["is_available"])
    if "password" in body and body["password"]:
        agent.password_hash = hash_password(_valid_password(body["password"]))
    await db.commit()
    return {"ok": True}


# ── Agent-account helpers ──────────────────────────────────────────────────────

def _role_str(role) -> str:
    return getattr(role, "value", role) or ""


def _valid_role(role) -> str:
    from app.models.agent import AgentRole
    value = str(role).strip().lower()
    if value not in {r.value for r in AgentRole}:
        raise HTTPException(status_code=422,
                            detail="role must be one of: admin, agent, readonly")
    return value


def _valid_password(password) -> str:
    password = str(password)
    if len(password) < 8:
        raise HTTPException(status_code=422, detail="Password must be at least 8 characters")
    return password


def _clean_email(email) -> str:
    email = str(email).strip()
    if "@" not in email or len(email) > 200:
        raise HTTPException(status_code=422, detail="Enter a valid email address")
    return email


async def _email_taken(db: AsyncSession, email: str, exclude_id=None) -> bool:
    """Case-insensitive: two accounts that differ only in capitals are one
    person's typo, and sign-in would pick whichever matched exactly."""
    from sqlalchemy import func
    q = select(Agent.id).where(func.lower(Agent.email) == email.lower())
    if exclude_id is not None:
        q = q.where(Agent.id != exclude_id)
    return (await db.execute(q.limit(1))).first() is not None


async def _other_admins_exist(db: AsyncSession, excluding_id) -> bool:
    """Is there still someone who can run the team without this agent?"""
    from app.models.agent import AgentRole
    q = select(Agent.id).where(
        Agent.id != excluding_id,
        (Agent.role == AgentRole.admin) | (Agent.is_superuser.is_(True)),
    ).limit(1)
    return (await db.execute(q)).first() is not None


# ── Orders ────────────────────────────────────────────────────────────────────

@router.get("/orders")
async def list_orders(
    status: str | None = None,
    wa_id: str | None = None,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    if "view_orders" not in await permissions_of(db, agent):
        raise HTTPException(status_code=403, detail="Order access required")
    from app.models.order_event import OrderEvent
    q = select(OrderEvent).order_by(OrderEvent.created_at.desc())
    if status:
        q = q.where(OrderEvent.status == status)
    if wa_id:
        q = q.where(OrderEvent.wa_id == wa_id)
    result = await db.execute(q)
    return result.scalars().all()


@router.get("/orders/checkout-attention")
async def checkout_attention_queue(
    cursor: str | None = None,
    limit: int = 25,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Checkout issues visible to staff who already manage orders and view Inbox."""
    from app.services.checkout import checkout_attention

    if not {"view_conversations", "view_orders", "manage_orders"} <= await permissions_of(db, agent):
        raise HTTPException(status_code=403, detail="Inbox and order management access required")
    before = None
    if cursor:
        decoded = _decode_cursor(cursor) if len(cursor) <= 256 else None
        if not decoded or decoded[0] == _NEG_INF or decoded[0].tzinfo is None:
            raise HTTPException(status_code=400, detail="Invalid checkout cursor")
        try:
            before = (decoded[0], UUID(decoded[1]))
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid checkout cursor") from None
    items, has_more = await checkout_attention(db, before=before, limit=max(1, min(limit, 50)))
    next_cursor = _encode_cursor(items[-1]["created_at"], items[-1]["id"]) if has_more else None
    return {"items": items, "next_cursor": next_cursor}


@router.get("/orders/{order_id}")
async def get_order(
    order_id: str,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    if "view_orders" not in await permissions_of(db, agent):
        raise HTTPException(status_code=403, detail="Order access required")
    from app.models.order_event import OrderEvent
    result = await db.execute(
        select(OrderEvent).where(OrderEvent.id == order_id)
    )
    order = result.scalar_one_or_none()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    return order


@router.patch("/orders/{order_id}")
async def update_order(
    order_id: str,
    body: dict,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    if "view_orders" not in await permissions_of(db, agent):
        raise HTTPException(status_code=403, detail="Order access required")
    from app.models.order_event import OrderEvent
    result = await db.execute(
        select(OrderEvent).where(OrderEvent.id == order_id)
    )
    order = result.scalar_one_or_none()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    allowed = {"status", "payment_status", "fulfillment_status", "reply_text"}
    for k, v in body.items():
        if k in allowed:
            setattr(order, k, v)
    await db.commit()
    return order


# ── Catalog ───────────────────────────────────────────────────────────────────

@router.get("/catalog/audit")
async def catalog_price_audit(
    request: Request,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Where the hub's prices disagree with themselves.

    Two kinds of finding, both hub-data problems Neema can only repeat: a USD
    row that is not KES / rate (a hand-set dollar column with a $10 floor put
    a KES 10 cup at $10 and a KES 36,000 tray set at $600), and a pack good
    priced per single piece with no quantity in its name. Nothing here changes
    a price — it says which rows to fix in the hub.
    """
    from app.core.config import settings
    from app.services import messaging as svc
    from app.services.price_audit import audit
    items = await svc.catalog_items(db, request.app.state.redis)
    return audit(items, settings.usd_kes_rate or 100)


@router.get("/catalog")
async def list_catalog(
    request: Request,
    category: str | None = None,
    search: str | None = None,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Operator catalogue view.

    Reads the SAME source the AI sells from — the Bethany House hub when
    `catalog_source=hub` (live prices + stock). Read-only here: products are maintained
    in the hub, so operators see exactly what the agent quotes.
    """
    from app.services import messaging as svc
    items = await svc.catalog_items(db, request.app.state.redis)
    if category:
        items = [i for i in items if (i.get("category") or "") == category]
    if search:
        needle = search.lower()
        items = [
            i for i in items
            if needle in (i.get("name") or "").lower()
            or needle in (i.get("sku") or "").lower()
            or any(needle in str(a).lower() for a in (i.get("aliases") or []))
        ]
    return items


def _hub_owns_the_catalogue() -> None:
    """THE HUB IS THE CATALOGUE (owner, 2026-11-16). Neema's own product table
    is reserved for explicitly selected development environments. The
    production catalogue is administered in Hub."""
    from app.core.config import settings
    if settings.environment == "production" or (settings.catalog_source or "").lower() == "hub":
        raise HTTPException(
            status_code=409,
            detail="Products are managed in the hub. Change the product there and Neema "
                   "follows within about ten minutes.")


@router.post("/catalog")
async def create_catalog_item(
    body: dict,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    _hub_owns_the_catalogue()
    from app.models.catalog import Catalog
    from decimal import Decimal, InvalidOperation
    if not body.get("name"):
        raise HTTPException(status_code=422, detail="name is required")
    try:
        price = Decimal(str(body["price"])) if "price" in body else Decimal("0")
    except (InvalidOperation, KeyError):
        raise HTTPException(status_code=422, detail="price must be a valid number")
    item = Catalog(
        sku=body.get("sku", ""),
        name=body["name"],
        price=price,
        unit=body.get("unit"),
        category=body.get("category"),
        description=body.get("description"),
        aliases=body.get("aliases", []),
        in_stock=body.get("in_stock", True),
    )
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return item


@router.patch("/catalog/{item_id}")
async def update_catalog_item(
    item_id: str,
    body: dict,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    _hub_owns_the_catalogue()
    from app.models.catalog import Catalog
    from decimal import Decimal, InvalidOperation
    result = await db.execute(
        select(Catalog).where(Catalog.id == item_id)
    )
    item = result.scalar_one_or_none()
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")
    allowed = {"name", "price", "unit", "category", "description", "aliases", "in_stock", "sku"}
    for k, v in body.items():
        if k in allowed:
            if k == "price":
                try:
                    setattr(item, k, Decimal(str(v)))
                except (InvalidOperation, ValueError):
                    raise HTTPException(status_code=422, detail="price must be a valid number")
            else:
                setattr(item, k, v)
    await db.commit()
    await db.refresh(item)
    return item


@router.delete("/catalog/{item_id}")
async def delete_catalog_item(
    item_id: str,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    _hub_owns_the_catalogue()
    from app.models.catalog import Catalog
    result = await db.execute(
        select(Catalog).where(Catalog.id == item_id)
    )
    item = result.scalar_one_or_none()
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")
    await db.delete(item)
    await db.commit()
    return {"ok": True}


# ── Stats ─────────────────────────────────────────────────────────────────────

@router.get("/performance")
async def performance_view(
    days: int = 7,
    request: Request = None,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """The executive performance view (intelligence programme §7): every
    metric says whether it is measured, partial or not yet measured, with
    its denominator, interval and the instrumentation it still needs."""
    from app.services.performance import collect
    redis = getattr(request.app.state, "redis", None) if request is not None else None
    return await collect(db, redis, days=days)


@router.get("/stats")
async def overview_stats(
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Headline counts, counted by the DATABASE.

    This used to load every conversation, agent, order and catalogue row as a
    Python object and count them in a loop — 14,000 conversations per call. It
    is also what the inbox's totals must now come from: once the list is
    paginated, a count taken over the rows the browser happens to hold is a
    count of one page.

    Every field keeps its exact previous meaning, NULLs included: an order
    whose status is NULL was "not cancelled" to the Python and still is.

    channel_breakdown used to walk a hard-coded list — whatsapp, messenger,
    instagram, tiktok, email, sms — with no "facebook". Facebook comment
    threads are 55% of all conversations, so the server-side breakdown dropped
    more than half the inbox. It now groups by whatever channels exist.
    """
    from app.models.order_event import OrderEvent
    from app.models.catalog import Catalog
    from app.models.conversation import ConvStatus, InterceptMode
    from sqlalchemy import func, or_

    open_c, human_c, ai_c = (await db.execute(select(
        func.count().filter(Conversation.status == ConvStatus.open),
        func.count().filter(Conversation.intercept_mode == InterceptMode.human),
        func.count().filter(Conversation.intercept_mode == InterceptMode.ai),
    ))).one()

    active_a, total_a = (await db.execute(select(
        func.count().filter(Agent.is_available.is_(True)),
        func.count(),
    ).select_from(Agent))).one()

    not_cancelled = or_(OrderEvent.status.is_(None), OrderEvent.status != "cancelled")
    (revenue, total_o, pending_o, delivered_o, confirmed_o, cancelled_o) = (await db.execute(select(
        func.coalesce(func.sum(OrderEvent.subtotal).filter(not_cancelled), 0),
        func.count(),
        func.count().filter(OrderEvent.status.in_(("open", "pending"))),
        func.count().filter(OrderEvent.status == "delivered"),
        func.count().filter(OrderEvent.status == "confirmed"),
        func.count().filter(OrderEvent.status == "cancelled"),
    ).select_from(OrderEvent))).one()

    in_stock, total_items = (await db.execute(select(
        func.count().filter(Catalog.in_stock.is_(True)),
        func.count(),
    ).select_from(Catalog))).one()

    by_channel = (await db.execute(
        select(
            Conversation.channel,
            func.count(),
            func.count().filter(Conversation.status == ConvStatus.open),
        ).group_by(Conversation.channel)
    )).all()
    # Known channels keep their familiar order; anything new follows by name.
    order = ("whatsapp", "messenger", "facebook", "instagram", "tiktok", "email", "sms", "web")
    by_channel = sorted(
        by_channel,
        key=lambda r: (order.index(r[0]) if r[0] in order else len(order), r[0] or ""),
    )

    return {
        "open_conversations":   int(open_c),
        "human_conversations":  int(human_c),
        "ai_conversations":     int(ai_c),
        "active_agents":        int(active_a),
        "total_agents":         int(total_a),
        "total_revenue":        float(revenue or 0),
        "total_orders":         int(total_o),
        "pending_orders":       int(pending_o),
        "delivered_orders":     int(delivered_o),
        "confirmed_orders":     int(confirmed_o),
        "cancelled_orders":     int(cancelled_o),
        "in_stock_items":       int(in_stock),
        "total_items":          int(total_items),
        "channel_breakdown":    [
            {"channel": ch, "count": int(cnt), "open": int(opn)}
            for ch, cnt, opn in by_channel
            if cnt > 0
        ],
    }


# ── Me (current agent profile) ────────────────────────────────────────────────

@router.get("/me")
async def get_me(agent: Agent = Depends(get_current_agent)):
    from app.core.permissions import agent_public
    return agent_public(agent)


@router.patch("/me")
async def update_me(
    body: dict,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    from app.core.security import hash_password
    from app.core.permissions import agent_public
    if "name" in body:
        name = str(body["name"] or "").strip()
        if not name:
            raise HTTPException(status_code=422, detail="Name can't be empty")
        agent.name = name[:100]
    if "email" in body:
        email = _clean_email(body["email"] or "")
        if await _email_taken(db, email, exclude_id=agent.id):
            raise HTTPException(status_code=409, detail="Another agent already uses that email")
        agent.email = email
    if "password" in body:
        agent.password_hash = hash_password(_valid_password(body["password"] or ""))
    await db.commit()
    await db.refresh(agent)
    return agent_public(agent)


# ── Agents CRUD ───────────────────────────────────────────────────────────────

@router.post("/agents")
async def create_agent(
    body: dict,
    db: AsyncSession = Depends(get_db),
    current: Agent = Depends(get_current_agent),
):
    from sqlalchemy.exc import IntegrityError
    from app.core.security import hash_password
    from app.core.permissions import agent_public, require_permission
    await require_permission(db, current, "manage_agents",
                             "Only someone who manages agents can add one")
    missing = [f for f in ("name", "email", "password") if not body.get(f)]
    if missing:
        raise HTTPException(status_code=422, detail=f"Missing required fields: {', '.join(missing)}")
    email = _clean_email(body["email"])
    if await _email_taken(db, email):
        raise HTTPException(status_code=409, detail="An agent with that email already exists")
    agent = Agent(
        name=str(body["name"]).strip()[:100],
        email=email,
        password_hash=hash_password(_valid_password(body["password"])),
        role=_valid_role(body.get("role") or "agent"),
        is_available=True,
    )
    db.add(agent)
    try:
        await db.commit()
    except IntegrityError:
        # Two adds racing past the check above: the unique index decides.
        await db.rollback()
        raise HTTPException(status_code=409, detail="An agent with that email already exists")
    await db.refresh(agent)
    return agent_public(agent)


@router.delete("/agents/{agent_id}")
async def delete_agent(
    agent_id: str,
    db: AsyncSession = Depends(get_db),
    current: Agent = Depends(get_current_agent),
):
    from app.core.permissions import require_permission
    await require_permission(db, current, "manage_agents",
                             "Only someone who manages agents can remove one")
    result = await db.execute(select(Agent).where(Agent.id == agent_id))
    agent = result.scalar_one_or_none()
    if not agent:
        raise HTTPException(status_code=404, detail="Agent not found")
    if str(agent.id) == str(current.id):
        raise HTTPException(status_code=409, detail="You can't remove your own account")
    if agent.is_superuser and not current.is_superuser:
        raise HTTPException(status_code=403, detail="Only a superuser can remove a superuser")
    if ((_role_str(agent.role) == "admin" or agent.is_superuser)
            and not await _other_admins_exist(db, agent.id)):
        raise HTTPException(status_code=409,
                            detail="This is the last admin — make someone else an admin first")
    await db.delete(agent)
    await db.commit()
    return {"ok": True}

# ── Meta profile backfill ─────────────────────────────────────────────────────
# Retro-enrich "Unknown" Messenger/Instagram/Facebook contacts now that the Meta
# app is approved for the Profile API. Operator-triggered (safe, bounded); a
# gated pass also runs on startup (see main.py) so the backlog drains on its own.
@router.post("/meta/backfill-profiles")
async def backfill_meta_profiles(
    limit: int = 50,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    from app.services.meta_enrich import backfill_unknown_profiles
    return await backfill_unknown_profiles(db, limit=min(max(limit, 1), 200))


@router.post("/whatsapp-invite")
async def whatsapp_invite(
    body: dict,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Open a WhatsApp thread with a customer who reached us on Messenger/Facebook,
    by sending the approved `whatsapp_invite` template to their number. Meta
    requires a template to message first (no open session). Records the outbound
    invite on the WhatsApp conversation so it shows in the inbox; their reply lands
    via the WABA webhook and continues the thread. Returns {ok, wa_id}."""
    from app.core.phone import is_plausible_phone
    from app.services.identity import resolve_or_create_person
    from app.services.channel import get_or_create_conversation
    from app.services import messaging as bridge
    from app.models.message import Message, MsgDirection, MsgSender
    from app.core.config import settings

    phone = str(body.get("phone") or "").strip()
    name = str(body.get("name") or "").strip()
    wa_id = phone.lstrip("+").strip()
    if not is_plausible_phone(wa_id):
        raise HTTPException(status_code=400, detail="A valid phone number is required to invite to WhatsApp.")
    if not settings.waba_token or not settings.waba_phone_number_id:
        raise HTTPException(status_code=503, detail="WhatsApp sending is not configured.")

    first = (name.split()[0] if name else "there")

    # The template must fit the conversation it lands in (owner, 2026-10-27:
    # Prof Irungu, mid-chat on WhatsApp with 18h of the window left, was sent
    # "we saw your message on Facebook/Messenger").
    from app.models.conversation import Conversation
    from app.services.conversation import messaging_window
    wrote_on_whatsapp = False
    existing = (await db.execute(select(Conversation).where(
        Conversation.channel == "whatsapp", Conversation.wa_id == wa_id))).scalars().first()
    if existing is not None:
        win = await messaging_window(db, existing)
        if win.get("mode") == "open":
            # Inside 24h a plain reply is delivered — a template here only
            # interrupts the conversation with canned words.
            raise HTTPException(status_code=409, detail=(
                f"{first}'s WhatsApp chat is open — just type your reply. A template "
                "is only needed once the 24-hour window has closed."))
        wrote_on_whatsapp = bool(win.get("last_inbound_at"))
    # "We saw your message on Facebook/Messenger" is true only for someone who
    # reached us there: a WhatsApp identity whose person has no Messenger /
    # Instagram / Facebook handle wrote or called us on WhatsApp. No identity
    # at all is the invite's own case — started from a Messenger chat.
    from app.models.person import Identity
    wa_ident = (await db.execute(select(Identity).where(
        Identity.channel == "whatsapp", Identity.external_id == wa_id))).scalars().first()
    came_from_meta = wa_ident is None and not wrote_on_whatsapp
    if wa_ident is not None and wa_ident.person_id is not None:
        came_from_meta = (await db.execute(select(Identity.id).where(
            Identity.person_id == wa_ident.person_id,
            Identity.channel.in_(("messenger", "instagram", "facebook"))))).first() is not None
    if wrote_on_whatsapp or not came_from_meta:
        # They reached us ON WhatsApp: the Messenger invite would tell them
        # something untrue. Re-open with the follow-up template, or say why not.
        if not settings.wa_followup_template:
            raise HTTPException(status_code=409, detail=(
                f"{first} reached us on WhatsApp, not Messenger, so the invite would say "
                "the wrong thing. Ask an admin to approve a follow-up template in WhatsApp "
                "Manager and set WA_FOLLOWUP_TEMPLATE — until then, call them or wait "
                "for their next message."))
        template = settings.wa_followup_template
        full_body = settings.wa_followup_body.replace("{first}", first)
    else:
        template = settings.wa_invite_template
        # The FULL message the customer receives — recorded verbatim so the
        # Neema chat view shows the whole invite, not a truncated placeholder.
        # Mirrors the approved `whatsapp_invite` template body (keep in sync if
        # the template edits).
        full_body = (
            f"Hello {first}, this is Bethany House. We saw your message on "
            "Facebook/Messenger. May we continue here on WhatsApp to finalise your "
            "order? Reply and we'll help right away."
        )
    try:
        await bridge.send_wa_template(
            wa_id, template, settings.wa_invite_lang,
            body_params=[first],
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"WhatsApp invite failed: {exc}")

    # Record it so the WhatsApp thread appears with the full invite already sent,
    # and TAG the customer `whatsapp-invited` so the inbox tag filter can show
    # everyone we've invited (the "[WhatsApp invite sent]" marker becomes a
    # filterable label instead of inline text).
    try:
        ident = await resolve_or_create_person(db, "whatsapp", wa_id,
                                               display_name=name or None,
                                               source="whatsapp_invite",
                                               name_source="platform")
        conv = await get_or_create_conversation(db, "whatsapp", wa_id,
                                                person_id=ident.person_id, wa_id=wa_id)
        db.add(Message(
            channel="whatsapp", external_id=wa_id, wa_id=wa_id,
            person_id=ident.person_id, conversation_id=conv.id,
            direction=MsgDirection.outbound, sender=MsgSender.human_agent,
            text=full_body, agent_id=agent.id,
        ))
        # Tag on the WhatsApp User row (the inbox tag filter reads user.state.tags).
        from sqlalchemy.orm.attributes import flag_modified
        u = (await db.execute(select(User).where(User.wa_id == wa_id))).scalar_one_or_none()
        if u is None:
            u = User(wa_id=wa_id, phone=wa_id, name=name or None, person_id=ident.person_id)
            db.add(u)
        st = dict(u.state or {})
        tags = list(st.get("tags") or [])
        if "whatsapp-invited" not in tags:
            tags.append("whatsapp-invited")
        st["tags"] = tags
        u.state = st
        flag_modified(u, "state")
        await db.commit()
    except Exception:
        await db.rollback()   # the template already went out; recording is best-effort

    return {"ok": True, "wa_id": wa_id}


# ── WhatsApp voice calling — the softphone's backend ─────────────────────────
# services/call_log.py owns the statuses and the live events; these routes are
# the agent's side of each transition. Every change reaches every agent at once
# (ws:channel:calls), so two phones never disagree about a call.

def _redis(request: Request):
    return getattr(request.app.state, "redis", None)


def _call_error(status: int, detail: str, code: str, action: str, **extra):
    """A calling route's refusal. Body `{detail, code, action, …}` — `detail`
    stays the human sentence older clients show; `code` (Meta's error code, or
    ours: template_required, …) and `action` (retry | request_permission |
    wait | admin | none) are what newer clients key on. `X-Neema-Reason`
    mirrors `code`."""
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=status,
                        content={"detail": detail, "code": code, "action": action, **extra},
                        headers={"X-Neema-Reason": code})


def _digits(v) -> str:
    return "".join(ch for ch in str(v or "") if ch.isdigit())[:20]


_HANG_UP_CLAIMS = ("declined", "callback")


def _parse_claim(value) -> tuple[str | None, str | None, str | None]:
    """The answer-lock holds "<agent id>|<agent name>" (older: the id), or
    "<agent id>|<agent name>|declined|callback" when an agent's decline /
    call-back claimed the ringing call. → (agent id, name, kind)."""
    if not value:
        return None, None, None
    v = value.decode() if isinstance(value, bytes) else str(value)
    parts = v.split("|")
    kind = parts[-1] if len(parts) >= 3 and parts[-1] in _HANG_UP_CLAIMS else None
    name = "|".join(parts[1:-1] if kind else parts[1:]) or None
    return parts[0] or None, name, kind


def _answered_by(value) -> str | None:
    return _parse_claim(value)[1]


# Redis unavailable AND no row to claim on: this process only (bounded).
_local_claims: dict[str, str] = {}


async def _claim_call(redis, call_id: str, agent: Agent, kind: str | None = None):
    """Claim a ringing call for one agent — the answer lock (or a decline's).
    Redis first; when redis can't answer, a conditional UPDATE on the ringing
    inbound row (agent_id still empty) is the lock, so two agents can never
    both reach Meta. → (won, holder id, holder name, holder kind)."""
    from app.database import AsyncSessionLocal
    lock = f"wa:call:answered:{call_id}"
    value = f"{agent.id}|{agent.name or ''}" + (f"|{kind}" if kind else "")
    if redis is not None:
        try:
            if await redis.set(lock, value, nx=True, ex=3600):
                return True, None, None, None
            return (False, *_parse_claim(await redis.get(lock)))
        except Exception as exc:
            logging.getLogger("neema.wa").warning("answer lock unavailable (%s) — claiming on the row", exc)
    try:
        async with AsyncSessionLocal() as db:
            res = await db.execute(
                update(Call).where(Call.call_id == call_id, Call.status == "ringing",
                                   Call.agent_id.is_(None),
                                   Call.direction.is_(None) | (Call.direction != "outbound"))
                .values(agent_id=agent.id).returning(Call.id))
            won = res.first() is not None
            await db.commit()
            if won:
                return True, None, None, None
            r = (await db.execute(select(Call.agent_id).where(Call.call_id == call_id))).first()
            if r is not None:
                holder = r.agent_id
                return (False, str(holder) if holder else None,
                        await _agent_display(db, holder) if holder else None, None)
    except Exception:
        pass
    held = _local_claims.get(call_id)
    if held is None:
        if len(_local_claims) > 5000:
            _local_claims.pop(next(iter(_local_claims)))
        _local_claims[call_id] = value
        return True, None, None, None
    return (False, *_parse_claim(held))


async def _release_call(redis, call_id: str, agent: Agent) -> None:
    """Give a claim back (Meta refused): a colleague may try. Only our own."""
    from app.database import AsyncSessionLocal
    lock = f"wa:call:answered:{call_id}"
    if redis is not None:
        try:
            if _parse_claim(await redis.get(lock))[0] in (str(agent.id), None):
                await redis.delete(lock)
        except Exception:
            pass
    try:
        async with AsyncSessionLocal() as db:
            await db.execute(update(Call).where(
                Call.call_id == call_id, Call.status == "ringing", Call.agent_id == agent.id,
                Call.direction.is_(None) | (Call.direction != "outbound")).values(agent_id=None))
            await db.commit()
    except Exception:
        pass
    if _parse_claim(_local_claims.get(call_id))[0] == str(agent.id):
        _local_claims.pop(call_id, None)


async def _redis_set(redis, key: str, value: str, ex: int) -> None:
    """A best-effort redis write — a route that already did its Meta work must
    never 500 over a cache."""
    if redis is None:
        return
    try:
        await redis.set(key, value, ex=ex)
    except Exception as exc:
        logging.getLogger("neema.wa").warning("redis write %s failed: %s", key, exc)


MESSENGER = "messenger"


def _messenger_off():
    return _call_error(409, "Messenger calling is switched off — call them on WhatsApp instead.",
                       "messenger_calling_off", "none", channel=MESSENGER)


def _call_channels() -> dict:
    """Which channels can take / place a call right now — so a client never
    offers a call the server can't make. `sdp` = what the softphone builds for
    a customer's call: WhatsApp sends an offer (we answer); Messenger sends
    none (we offer, Meta answers). Voice only everywhere."""
    from app.services import messenger_calling
    m = messenger_calling.enabled() and messenger_calling.configured()
    return {"whatsapp": {"inbound": True, "outbound": True, "video": False, "sdp": "answer"},
            MESSENGER: {"inbound": m, "outbound": m, "video": False, "sdp": "offer"},
            "instagram": {"inbound": False, "outbound": False, "video": False}}


def _wants_messenger(body) -> bool:
    return str((body or {}).get("channel") or "").lower() == MESSENGER


def _psid(v) -> str:
    """A PSID: digits only (it keys a redis entry)."""
    return "".join(ch for ch in str(v or "") if ch.isdigit())[:40]


async def _call_meta(request: Request, call_id: str) -> dict:
    """{channel, external_id, page_id} for a call: its row, else the webhook's
    ring stash. WhatsApp when neither says otherwise."""
    import json
    from app.database import AsyncSessionLocal
    out = {"channel": "whatsapp", "external_id": None, "page_id": None}
    try:
        async with AsyncSessionLocal() as db:
            r = (await db.execute(select(Call.channel, Call.external_id)
                                  .where(Call.call_id == call_id))).first()
        if r is not None:
            out.update(channel=r.channel or "whatsapp", external_id=r.external_id)
    except Exception:
        pass
    redis = _redis(request)
    stash = {}
    if redis is not None:
        try:
            raw = await redis.get(f"wa:call:offer:{call_id}")
            stash = json.loads(raw) if raw else {}
        except Exception:
            stash = {}
    if out["external_id"] is None and stash.get("channel") == MESSENGER:
        out.update(channel=MESSENGER, external_id=stash.get("from"))
    if out["channel"] == MESSENGER:
        page = None
        if redis is not None:
            try:
                page = await redis.get(f"wa:call:page:{call_id}")
                page = page.decode() if isinstance(page, bytes) else page
            except Exception:
                page = None
        from app.services import messenger_calling
        out["page_id"] = await messenger_calling.page_for(out["external_id"], page or stash.get("page_id"))
    return out


@router.get("/calls/ice-config")
async def calls_ice_config(agent: Agent = Depends(get_current_agent)):
    """ICE servers (coturn + STUN) for the softphone's RTCPeerConnection, plus
    whether the softphone should record the call (server-side kill switch) and
    whether recordings get transcribed (so the UI never promises a summary the
    server won't write)."""
    from app.services.wa_calling import ice_servers
    from app.core.config import settings
    from app.services.wa_calling import relay_configured
    return {"ice_servers": ice_servers(), "record": settings.call_recording_enabled,
            # is OUR relay among them (not only the public fallback)?
            "relay": relay_configured(),
            "transcribe": bool(settings.whisper_enabled),
            "auto_transcribe": bool(settings.whisper_enabled and settings.whisper_auto),
            # Meta transcribes the call itself (opt-in): "Summary in a minute".
            "meta_transcription": bool(settings.call_meta_transcription),
            "channels": _call_channels()}


@router.get("/calls/channels")
async def calls_channels(agent: Agent = Depends(get_current_agent)):
    """Which channels can call (see _call_channels)."""
    return _call_channels()


@router.get("/calls/permission")
async def calls_permission(
    request: Request,
    wa_id: str = "",
    channel: str = "whatsapp",
    psid: str = "",
    agent: Agent = Depends(get_current_agent),
):
    """Whether this customer allowed business calls: granted | denied |
    requested | unknown (never asked — a call may still go through). Meta's
    answer is the truth (cached ~60 s); our store fills in requested / denied
    and stands in when Meta can't be reached (`source`). Plus the limits
    (`can_request`, `request_available_at`, `calls_left_today`) and the
    `unanswered_streak` (WhatsApp revokes permission after 4)."""
    from app.services import call_log
    from app.database import AsyncSessionLocal
    if channel.lower() == MESSENGER:
        # `?channel=messenger&psid=` — Meta's messenger_call_permissions + our store.
        from app.services import messenger_calling
        if not messenger_calling.enabled():
            return _messenger_off()
        p = _psid(psid)
        if not p:
            raise HTTPException(status_code=400, detail="psid is required")
        out = await call_log.permission(_redis(request), call_log.perm_key(MESSENGER, external_id=p))
        out = call_log.messenger_permission_shape(out, p)
        out["unanswered_streak"] = 0
        return out
    if not wa_id:
        raise HTTPException(status_code=422, detail="wa_id is required")
    # Digits only: the number keys a redis entry.
    from app.core.whatsapp_recipient import account_id
    wa = account_id(wa_id) or _digits(wa_id)
    out = await call_log.permission(_redis(request), wa)
    try:
        async with AsyncSessionLocal() as db:
            out["unanswered_streak"] = await call_log.unanswered_streak(db, wa)
    except Exception:
        out["unanswered_streak"] = 0
    return out


# ── The call-permission template (outside the 24 h window) ──────────────────

PERMISSION_TEMPLATE_KEY = "call_permission_template"
DEFAULT_PERMISSION_TEMPLATE = "neema_call_permission"
DEFAULT_PERMISSION_TEMPLATE_BODY = ("Hi {{1}}, Bethany House would like to call you on WhatsApp "
                                    "about your order. Tap Allow to let us call you.")


async def _permission_template(db) -> dict | None:
    """{name, language, source} of the template requests use, or None."""
    from app.core.config import settings
    if settings.call_permission_template:
        return {"name": settings.call_permission_template,
                "language": settings.call_permission_template_lang or "en", "source": "env"}
    import json as _json
    from app.services.app_settings import get_value
    try:
        data = _json.loads(await get_value(db, PERMISSION_TEMPLATE_KEY) or "{}")
    except Exception:
        data = {}
    if isinstance(data, dict) and data.get("name"):
        return {"name": data["name"], "language": data.get("language") or "en", "source": "app"}
    return None


@router.get("/calls/permission-template")
async def calls_permission_template(
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(requires("manage_settings")),
):
    """Is the call-permission template configured, does it exist at Meta, and
    is it approved? Meta being unreachable leaves `exists`/`status` null."""
    from app.core.config import settings
    from app.services import wa_calling
    tpl = await _permission_template(db)
    out = {"configured": tpl is not None, "name": (tpl or {}).get("name"),
           "language": (tpl or {}).get("language"), "source": (tpl or {}).get("source"),
           "waba_configured": bool(settings.waba_business_account_id),
           "exists": None, "status": None, "category": None}
    if tpl and settings.waba_business_account_id:
        try:
            found = await wa_calling.find_template(tpl["name"], tpl["language"])
            out["exists"] = found is not None
            if found:
                out["status"] = str(found.get("status") or "").lower() or None
                out["category"] = found.get("category")
        except Exception as exc:
            out["error"] = wa_calling.classify_error(exc)
    return out


@router.post("/calls/permission-template")
async def calls_create_permission_template(
    body: dict,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(requires("manage_settings")),
):
    """Create the UTILITY template with the `call_permission_request` component
    (Meta reviews it). `{name?, language?, body_text?}` — the body must carry
    exactly one {{1}} (the customer's first name)."""
    import json as _json
    import re as _re
    from app.core.config import settings
    from app.services import wa_calling
    from app.services.app_settings import set_value
    body = body or {}
    name = str(body.get("name") or settings.call_permission_template or DEFAULT_PERMISSION_TEMPLATE).strip()
    lang = str(body.get("language") or settings.call_permission_template_lang or "en").strip()
    text = str(body.get("body_text") or DEFAULT_PERMISSION_TEMPLATE_BODY).strip()
    if not _re.fullmatch(r"[a-z0-9_]{1,512}", name):
        raise HTTPException(status_code=400, detail="Template names use lowercase letters, digits and _ only.")
    if not _re.fullmatch(r"[A-Za-z_]{2,8}", lang):
        raise HTTPException(status_code=400, detail="A language code like en or en_US is required.")
    if text.count("{{1}}") != 1 or _re.search(r"\{\{[2-9]", text) or len(text) > 1024:
        raise HTTPException(status_code=400,
                            detail="The message needs exactly one {{1}} (the customer's first name).")
    if not settings.waba_business_account_id:
        return _call_error(409, "Set WABA_BUSINESS_ACCOUNT_ID on the server to create templates.",
                           "not_configured", "admin")
    try:
        resp = await wa_calling.create_permission_template(name, lang, text)
    except Exception as exc:
        info = wa_calling.classify_error(exc)
        detail = str(exc) if "(4" in str(exc) and info["code"] == "unknown" else info["reason"]
        return _call_error(502, f"Couldn't create the template: {detail}", info["code"], info["action"])
    if not settings.call_permission_template:
        try:
            await set_value(db, PERMISSION_TEMPLATE_KEY, _json.dumps({"name": name, "language": lang}))
        except Exception:
            await db.rollback()
    return {"ok": True, "name": name, "language": lang, "id": resp.get("id"),
            "status": str(resp.get("status") or "pending").lower()}


# ── Calling settings (Meta's /<PNID>/settings `calling` object) ──────────────

_ENABLED = ("ENABLED", "DISABLED")
_CALL_SETTING_ENUMS = {
    "status": _ENABLED,
    "call_icon_visibility": ("DEFAULT", "DISABLE_ALL", "HIDE_IN_CHAT"),
    "callback_permission_status": _ENABLED,
}


def _holidays(items) -> list[dict]:
    """Holiday rows with Meta's sample spelling (start_time / end_time); the
    reference table's open_time / close_time is accepted too."""
    out = []
    for h in items or []:
        if not isinstance(h, dict):
            continue
        out.append({"date": h.get("date"),
                    "start_time": h.get("start_time", h.get("open_time")),
                    "end_time": h.get("end_time", h.get("close_time"))})
    return out


def _settings_view(calling: dict) -> dict:
    calling = calling or {}
    hours = calling.get("call_hours")
    if isinstance(hours, dict):
        hours = {**hours, "holiday_schedule": _holidays(hours.get("holiday_schedule"))}
    vm = calling.get("voicemail")
    restrictions = ((calling.get("restrictions") or {}).get("restrictions_list")) or []
    return {
        "status": calling.get("status"),
        "call_icon_visibility": calling.get("call_icon_visibility"),
        "callback_permission_status": calling.get("callback_permission_status"),
        "call_hours": hours if isinstance(hours, dict) else None,
        "voicemail": ({k: vm.get(k) for k in ("status", "triggers", "timeout_seconds")}
                      if isinstance(vm, dict) else None),
        "restrictions": restrictions,
    }


async def _latest_call_account_events(redis) -> dict:
    import json as _json
    from app.routers.whatsapp_webhook import CALL_RESTRICTION_KEY, CALL_SETTINGS_EVENT_KEY
    out = {"last_settings_event": None, "last_restriction_event": None}
    if redis is None:
        return out
    for field, key in (("last_settings_event", CALL_SETTINGS_EVENT_KEY),
                       ("last_restriction_event", CALL_RESTRICTION_KEY)):
        try:
            raw = await redis.get(key)
            out[field] = _json.loads(raw) if raw else None
        except Exception:
            pass
    return out


@router.get("/calls/settings")
async def calls_get_settings(
    request: Request,
    agent: Agent = Depends(requires("manage_settings")),
):
    """The number's WhatsApp calling settings: status, call icons, callback
    permission, call hours, voicemail, plus Meta's restrictions (read-only)."""
    from app.services import wa_calling
    try:
        calling = await wa_calling.get_settings()
    except Exception as exc:
        info = wa_calling.classify_error(exc)
        return _call_error(502, f"Couldn't read calling settings: {info['reason']}",
                           info["code"], info["action"])
    return {**_settings_view(calling), **await _latest_call_account_events(_redis(request))}


@router.post("/calls/settings")
async def calls_update_settings(
    body: dict,
    request: Request,
    agent: Agent = Depends(requires("manage_settings")),
):
    """Change only the calling fields given. `call_hours` / `voicemail` are
    merged over the current ones, so the holiday schedule (which Meta deletes
    when omitted) and the voicemail announcement are always re-sent."""
    from app.services import wa_calling
    body = body or {}
    change: dict = {}
    for key, allowed in _CALL_SETTING_ENUMS.items():
        if key in body:
            v = str(body[key] or "").upper()
            if v not in allowed:
                raise HTTPException(status_code=400, detail=f"{key} must be one of {', '.join(allowed)}.")
            change[key] = v
    hours = body.get("call_hours")
    vm = body.get("voicemail")
    if hours is not None and not isinstance(hours, dict):
        raise HTTPException(status_code=400, detail="call_hours must be an object.")
    if vm is not None and not isinstance(vm, dict):
        raise HTTPException(status_code=400, detail="voicemail must be an object.")
    if isinstance(vm, dict):
        if "status" in vm and str(vm["status"] or "").upper() not in _ENABLED:
            raise HTTPException(status_code=400, detail="voicemail.status must be ENABLED or DISABLED.")
        trig = vm.get("triggers")
        if trig is not None and (not isinstance(trig, list)
                                 or any(str(t).upper() not in ("REJECT", "TIMEOUT") for t in trig)):
            raise HTTPException(status_code=400, detail="voicemail.triggers may hold REJECT and TIMEOUT.")
        if "timeout_seconds" in vm:
            try:
                ts = int(vm["timeout_seconds"])
            except (TypeError, ValueError):
                ts = -1
            if not 0 <= ts <= 30:
                raise HTTPException(status_code=400, detail="voicemail.timeout_seconds must be 0–30.")
    if isinstance(hours, dict):
        if len(hours.get("holiday_schedule") or []) > 20:
            raise HTTPException(status_code=400, detail="At most 20 holidays.")
        if "status" in hours and str(hours["status"] or "").upper() not in _ENABLED:
            raise HTTPException(status_code=400, detail="call_hours.status must be ENABLED or DISABLED.")
    if hours is not None or vm is not None:
        try:
            current = await wa_calling.get_settings()
        except Exception as exc:
            info = wa_calling.classify_error(exc)
            # Never write blind: Meta deletes a holiday schedule we don't re-send.
            return _call_error(503, "Couldn't read the current calling settings from WhatsApp, so "
                               "nothing was changed (the holiday schedule would be lost) — try again.",
                               info["code"], "retry")
        if isinstance(hours, dict):
            merged = {**(current.get("call_hours") or {}), **hours}
            if "status" in merged:
                merged["status"] = str(merged["status"]).upper()
            merged["holiday_schedule"] = _holidays(
                hours["holiday_schedule"] if "holiday_schedule" in hours
                else (current.get("call_hours") or {}).get("holiday_schedule"))
            change["call_hours"] = merged
        if isinstance(vm, dict):
            merged_vm = {**(current.get("voicemail") or {}), **vm}
            if "status" in merged_vm:
                merged_vm["status"] = str(merged_vm["status"]).upper()
            if merged_vm.get("triggers") is not None:
                merged_vm["triggers"] = [str(t).upper() for t in merged_vm["triggers"]]
            change["voicemail"] = merged_vm
    if not change:
        raise HTTPException(status_code=400, detail="Nothing to change.")
    sent = change
    try:
        await wa_calling.update_settings(change)
    except Exception as exc:
        info = wa_calling.classify_error(exc)
        # Meta's "invalid parameter" (100) on a one-field change (owner,
        # 2026-10-10: switching callback permission on was "rejected — try
        # again"): Meta's own sample always sends the WHOLE calling object, so
        # send it once that way — the current settings with this change on top,
        # the holiday schedule re-sent so it is not deleted — before giving up.
        retried = False
        if info["code"] == "100" and "call_hours" not in change and "voicemail" not in change:
            try:
                current = await wa_calling.get_settings()
                sent = _whole_calling(current, change)
                retried = bool(sent)
                if retried:
                    await wa_calling.update_settings(sent)
            except Exception as exc2:
                info, exc, retried = wa_calling.classify_error(exc2), exc2, False
        if not retried:
            words = wa_calling.meta_message(exc)
            return _call_error(502, "WhatsApp refused the calling settings: "
                               + (words or info["reason"]), info["code"], info["action"],
                               meta_message=words or None)
    try:
        fresh = _settings_view(await wa_calling.get_settings())
    except Exception:
        fresh = None
    return {"ok": True, "sent": sent, "settings": fresh}


_WHOLE_VOICEMAIL_KEYS = ("status", "triggers", "timeout_seconds", "audio")


def _whole_calling(current: dict, change: dict) -> dict:
    """The calling object as Meta's sample sends it — status, the call button,
    callback permission, call hours (holidays re-sent) and voicemail from the
    current settings, with `change` on top. Read-only parts (restrictions)
    and what is not ours (sip, audio codecs, call_icons) are left out. {}
    when the current settings are empty (nothing to send whole)."""
    current = current or {}
    out: dict = {}
    for key in _CALL_SETTING_ENUMS:
        v = current.get(key)
        if v:
            out[key] = str(v).upper()
    hours = current.get("call_hours")
    if isinstance(hours, dict) and hours.get("weekly_operating_hours"):
        merged = dict(hours)
        if "status" in merged:
            merged["status"] = str(merged["status"]).upper()
        merged["holiday_schedule"] = _holidays(hours.get("holiday_schedule"))
        out["call_hours"] = merged
    vm = current.get("voicemail")
    if isinstance(vm, dict) and vm.get("status"):
        merged_vm = {k: vm[k] for k in _WHOLE_VOICEMAIL_KEYS if vm.get(k) is not None}
        merged_vm["status"] = str(merged_vm["status"]).upper()
        if merged_vm.get("triggers") is not None:
            merged_vm["triggers"] = [str(t).upper() for t in merged_vm["triggers"]]
        out["voicemail"] = merged_vm
    if not out:
        return {}
    out.update(change)
    return out


@router.get("/calls/{call_id}/offer")
async def calls_get_offer(
    call_id: str,
    request: Request,
    agent: Agent = Depends(get_current_agent),
):
    """The caller's SDP offer, stashed by the webhook on `connect`. The softphone
    sets this as its remote description before building an answer."""
    redis = _redis(request)
    if redis is None:
        raise HTTPException(status_code=503, detail="calling unavailable")
    meta = await _call_meta(request, call_id)
    if meta["channel"] == MESSENGER:
        # Messenger sends no offer: the softphone builds one and posts it to
        # /answer; Meta's answer comes back in that response.
        from app.services import messenger_calling
        if not messenger_calling.enabled():
            return _messenger_off()
        return {"call_id": call_id, "sdp": None, "from": meta["external_id"],
                "channel": MESSENGER, "offer_required": True}
    raw = await redis.get(f"wa:call:offer:{call_id}")
    if not raw:
        raise HTTPException(status_code=404, detail="call offer expired or not found")
    import json
    data = json.loads(raw)
    return {"call_id": call_id, "sdp": data.get("sdp"), "from": data.get("from")}


@router.post("/calls/{call_id}/answer")
async def calls_answer(
    call_id: str,
    body: dict,
    request: Request,
    agent: Agent = Depends(get_current_agent),
):
    """Accept the call with the softphone's SDP answer. One agent wins a call via
    a redis lock so two phones can't both answer; the loser's 409 names the
    winner, and every other phone stops ringing on the `call_answered` event.

    Messenger: `sdp` is the softphone's OFFER (Messenger sends none); the
    response carries Meta's answer `{sdp, sdp_type: "answer", renegotiation}`
    — apply the answer, then the renegotiation offer when present."""
    sdp = (body or {}).get("sdp")
    meta = await _call_meta(request, call_id)
    messenger = meta["channel"] == MESSENGER
    if messenger:
        from app.services import messenger_calling
        if not messenger_calling.enabled():
            return _messenger_off()
    if not sdp:
        raise HTTPException(status_code=400,
                            detail="sdp offer is required" if messenger else "sdp answer is required")
    from app.services import wa_calling, call_log
    from app.database import AsyncSessionLocal
    st = await call_log.status_of(call_id)
    if st is not None and st not in call_log.LIVE:
        # Over already (the caller gave up, a colleague declined it): say so
        # instead of asking Meta to accept a call that no longer exists.
        raise HTTPException(status_code=410, detail="This call has already ended.")
    redis = _redis(request)
    lock = f"wa:call:answered:{call_id}"
    won, _hid, who, kind = await _claim_call(redis, call_id, agent)
    if not won:
        if kind in _HANG_UP_CLAIMS or (await call_log.status_of(call_id)) in call_log.TERMINAL:
            raise HTTPException(status_code=410, detail="This call has already ended.")
        raise HTTPException(status_code=409,
                            detail=f"call already answered by {who}" if who else "call already answered")
    if messenger:
        return await _answer_messenger(request, call_id, sdp, meta, agent, lock)
    conv_id = None
    try:
        async with AsyncSessionLocal() as db:
            wa = (await db.execute(select(Call.wa_id).where(Call.call_id == call_id))).scalar_one_or_none()
            conv_id = (await call_log.conversation_ids_for(db, [wa] if wa else [])).get(wa or "")
    except Exception:
        conv_id = None
    try:
        # accept directly with the SDP answer. (pre_accept+accept back-to-back
        # raced and 502'd — accept alone establishes media fine.) Never retried.
        await wa_calling.accept(call_id, sdp, biz_opaque=wa_calling.opaque(agent.id, conv_id))
    except Exception as exc:
        await _release_call(redis, call_id, agent)   # let another try
        info = wa_calling.classify_error(exc)
        return _call_error(502, f"accept failed: {info['reason']}", info["code"], info["action"])
    ended = await _announce_answer(redis, call_id, agent)
    if ended is not None:
        return ended
    return {"ok": True, "call_id": call_id}


async def _announce_answer(redis, call_id: str, agent: Agent):
    """After Meta accepted: ringing → answered, and tell everyone. When Meta's
    terminate got in first (the caller hung up as we picked up), the call is
    already logged over: never announce an answer after its end — the answer
    is recorded on the row and the phone gets a 410."""
    from app.services import call_log
    # Moving it announces `call_answered` (under the row lock, before any end).
    moved = await call_log.mark_answered(call_id, agent.id, redis, agent_name=agent.name)
    if moved is None:
        st = await call_log.status_of(call_id)
        if st in call_log.TERMINAL:
            await call_log.note_answerer(call_id, agent.id)
            await call_log.publish_update(redis, call_id)
            return _ended_410()
        if st == "answered":
            return None   # already answered and announced (Meta's own event got here first)
        # The row couldn't be written (database down): still stop every other phone.
        await call_log.publish(redis, {
            "type": "call_answered", "call_id": call_id,
            "agent_id": str(agent.id), "agent_name": agent.name, "direction": "inbound",
        })
    return None


def _ended_410():
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=410, content={"detail": "This call has already ended."})


async def _answer_messenger(request: Request, call_id: str, sdp_offer: str, meta: dict,
                            agent: Agent, lock: str):
    """The Messenger half of /answer: `accept` with our offer (never retried),
    then the same answered-transition and event as WhatsApp."""
    from app.services import messenger_calling, call_log
    redis = _redis(request)
    try:
        sess = await messenger_calling.accept(call_id, sdp_offer, page_id=meta["page_id"])
    except Exception as exc:
        await _release_call(redis, call_id, agent)   # let another try
        info = messenger_calling.classify_error(exc)
        return _call_error(502, f"accept failed: {info['reason']}", info["code"], info["action"],
                           channel=MESSENGER)
    ended = await _announce_answer(redis, call_id, agent)
    if ended is not None:
        return ended
    return {"ok": True, "call_id": call_id, "channel": MESSENGER,
            "sdp": sess.get("answer"), "sdp_type": "answer",
            "renegotiation": sess.get("renegotiation")}


@router.post("/calls/request-permission")
async def calls_request_permission(
    body: dict,
    request: Request,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Ask a customer for permission to call them. Inside the 24 h window
    (their last message or inbound call) it is the free-form interactive
    request; outside it, the approved template (409 `template_required` when
    there is none). Returns `{permission, route: free_form | template}`; the
    customer's answer arrives as `call_permission`. Only ever sent because an
    agent asked; Meta's 1-a-day / 2-a-week limit is respected (409 `138009`)."""
    if _wants_messenger(body):
        return await _request_permission_messenger(body, request, agent)
    from app.core.phone import is_plausible_phone
    from app.services import wa_calling, call_log
    from app.models.message import Message, MsgDirection
    to = str((body or {}).get("to") or "").lstrip("+").strip()
    from app.core.whatsapp_recipient import account_id
    if not account_id(to) and not is_plausible_phone(to):
        raise HTTPException(status_code=400, detail="A valid WhatsApp recipient is required.")
    redis = _redis(request)

    full = str((body or {}).get("name") or "").strip() or None
    if not full:
        try:
            full = (await db.execute(
                select(Message.name).where(Message.channel == "whatsapp",
                                           or_(Message.wa_id == to, Message.external_id == to),
                                           Message.direction == MsgDirection.inbound, Message.name.isnot(None))
                .order_by(Message.created_at.desc()).limit(1))).scalar_one_or_none()
            full = full or (await db.execute(
                select(Call.caller_name).where(call_log.whatsapp_call_matches(to), Call.caller_name.isnot(None))
                .order_by(Call.started_at.desc()).limit(1))).scalar_one_or_none()
        except Exception:
            await db.rollback()
            full = None
    first = (full or "").split()[0] if (full or "").split() else None
    who = first or "This customer"

    # Meta already told us (cached) that asking can't work, or isn't needed.
    cached = await call_log.cached_meta_permission(redis, to)
    if cached and cached.get("meta_status") == "permanent":
        perm = await call_log.set_permission(redis, to, "granted", permanent=True)
        return {"ok": True, "permission": perm, "route": None, "already_permitted": True}
    if cached and cached.get("can_request") is False:
        reason, _ = wa_calling._CALL_ERRORS["138009"]
        return _call_error(409, reason, "138009", "wait",
                           request_available_at=cached.get("request_available_at"))

    # One request per customer at a time; after one went out, WhatsApp's
    # 1-a-day limit is known — ten agents tapping at once send ONE request.
    claimed, available_at = await call_log.claim_permission_request(redis, to)
    if not claimed:
        reason, _ = wa_calling._CALL_ERRORS["138009"]
        return _call_error(409, reason, "138009", "wait", request_available_at=available_at)
    sent = False
    try:
        try:
            in_window = await call_log.in_service_window(db, to)
        except Exception:
            await db.rollback()
            # Can't tell: the template when there is one (it works either side of the
            # window), else the free-form request (as before).
            in_window = (await _permission_template(db)) is None
        if in_window:
            route = "free_form"
            send = wa_calling.request_call_permission(to)
        else:
            tpl = await _permission_template(db)
            if tpl is None:
                return _call_error(
                    409, f"{who} hasn't messaged in 24 hours — WhatsApp only allows a call request "
                         "by template then. An admin can create it in Settings → WhatsApp calling.",
                    "template_required", "admin", route="template")
            route = "template"
            send = wa_calling.request_call_permission_template(
                to, tpl["name"], tpl["language"], wa_calling.template_params(first, full))
        try:
            try:
                await send
            except Exception as exc:
                # Our window read was wrong (131047: more than 24 h since they wrote):
                # the template still reaches them, when there is one.
                tpl = await _permission_template(db) if route == "free_form" and "131047" in str(exc) else None
                if tpl is None:
                    raise
                route = "template"
                await wa_calling.request_call_permission_template(
                    to, tpl["name"], tpl["language"], wa_calling.template_params(first, full))
        except Exception as exc:
            info = wa_calling.classify_error(exc)
            if info["code"] == "138017":
                # A permanent permission already exists: nothing to ask — call.
                perm = await call_log.set_permission(redis, to, "granted", permanent=True)
                await call_log.publish(redis, {"type": "call_permission", **perm})
                return {"ok": True, "permission": perm, "route": route, "already_permitted": True}
            if info["code"] == "138009":
                await call_log.forget_meta_permission(redis, to)
                live = await call_log.permission(redis, to)
                return _call_error(409, info["reason"], "138009", "wait",
                                   request_available_at=live.get("request_available_at"), route=route)
            return _call_error(502, f"permission request failed: {info['reason']}",
                               info["code"], info["action"], route=route)
        sent = True
        perm = await call_log.set_permission(redis, to, "requested")
        await call_log.publish(redis, {"type": "call_permission", **perm})
        return {"ok": True, "permission": perm, "route": route}
    finally:
        await call_log.finish_permission_request(redis, to, sent=sent,
                                                 gap_s=call_log.PERMISSION_REQUEST_GAP)


async def _request_permission_messenger(body: dict, request: Request, agent: Agent):
    """`{channel: "messenger", psid}`: send the `calling_optin` template (Accept
    / Decline). Messenger allows 2 per thread per day (409 `request_limit`)
    and only inside the 24 h window (409 `outside_window`). The answer arrives
    as `call_permission {channel, external_id, status}`."""
    from app.services import messenger_calling, call_log
    if not messenger_calling.enabled():
        return _messenger_off()
    psid = _psid((body or {}).get("psid"))
    if not psid:
        raise HTTPException(status_code=400, detail="psid is required")
    redis = _redis(request)
    key = call_log.perm_key(MESSENGER, external_id=psid)
    cached = await call_log.cached_meta_permission(redis, key)
    if cached and cached.get("status") == "granted" and cached.get("can_call") is not False:
        perm = call_log.messenger_permission_shape(await call_log.permission(redis, key), psid)
        return {"ok": True, "permission": perm, "route": "calling_optin", "already_permitted": True}
    if cached and cached.get("can_request") is False:
        return _call_error(409, "You've already asked twice today — Messenger allows 2 call "
                                "requests a day. Try again tomorrow.", "request_limit", "wait",
                           channel=MESSENGER)
    claimed, _at = await call_log.claim_permission_request(redis, key)
    if not claimed:
        return _call_error(409, "A call request to them is already on its way.", "request_limit", "wait",
                           channel=MESSENGER)
    try:
        await messenger_calling.request_call_permission(psid)
    except Exception as exc:
        info = messenger_calling.classify_error(exc)
        status = 409 if info["code"] in ("outside_window", "4", "613") else 502
        detail = info["reason"] if status == 409 else f"permission request failed: {info['reason']}"
        return _call_error(status, detail, info["code"], info["action"], channel=MESSENGER,
                           route="calling_optin")
    finally:
        # Messenger allows 2 a day: only the in-flight claim is held.
        await call_log.finish_permission_request(redis, key, sent=False)
    data = await call_log.set_permission(redis, key, "requested")
    perm = call_log.messenger_permission_shape(data, psid)
    await call_log.publish(redis, {"type": "call_permission", **perm})
    return {"ok": True, "permission": perm, "route": "calling_optin"}


async def _connect_messenger(body: dict, request: Request, db: AsyncSession, agent: Agent):
    """`{channel: "messenger", psid, sdp, name?}`: place a Messenger call with
    the softphone's offer. Meta's answer comes back at once:
    `{call_id, channel, sdp, sdp_type: "answer"}`; after the customer picks
    up a `media_update` event carries the renegotiation offer. 409
    `no_permission` (`request_permission`) when they haven't allowed calls —
    checked with Meta first, since Meta documents no code for that refusal."""
    from app.services import messenger_calling, call_log
    if not messenger_calling.enabled():
        return _messenger_off()
    psid = _psid((body or {}).get("psid"))
    sdp = (body or {}).get("sdp")
    name = str((body or {}).get("name") or "").strip() or None
    if not psid:
        raise HTTPException(status_code=400, detail="psid is required")
    if not sdp:
        raise HTTPException(status_code=400, detail="sdp offer is required")
    redis = _redis(request)
    key = call_log.perm_key(MESSENGER, external_id=psid)
    perm = await call_log.permission(redis, key)
    if perm.get("source") == "meta" and not perm.get("can_call"):
        return _call_error(409, messenger_calling.NO_PERMISSION_REASON, "no_permission",
                           "request_permission", channel=MESSENGER,
                           permission=call_log.messenger_permission_shape(perm, psid))
    page = await messenger_calling.page_for(psid)
    try:
        # Never retried: a second connect would ring them twice.
        resp = await messenger_calling.connect(psid, sdp, page_id=page)
    except Exception as exc:
        info = messenger_calling.classify_error(exc)
        if info["code"] == "no_permission":
            await call_log.drop_stale_grant(redis, key)
            return _call_error(409, info["reason"], "no_permission", "request_permission",
                               channel=MESSENGER)
        return _call_error(502, f"call failed: {info['reason']}", info["code"], info["action"],
                           channel=MESSENGER)
    call_id = resp.get("id")
    if not call_id:
        return _call_error(502, "Meta did not return a call id", "meta_unavailable", "retry",
                           channel=MESSENGER)
    await _redis_set(redis, f"wa:call:answered:{call_id}", f"{agent.id}|{agent.name or ''}", 3600)
    await _redis_set(redis, f"wa:call:page:{call_id}", page, 86400)
    pid = await call_log.messenger_person_id(db, psid)
    try:
        await db.commit()
    except Exception:
        await db.rollback()
    await call_log.upsert_outbound(call_id, None, agent_id=agent.id, name=name, person_id=pid,
                                   channel=MESSENGER, external_id=psid)
    await call_log.apply_early(redis, call_id)
    await call_log.publish_update(redis, call_id)
    return {"ok": True, "call_id": call_id, "channel": MESSENGER,
            "sdp": resp.get("answer"), "sdp_type": "answer",
            "renegotiation": resp.get("renegotiation")}


@router.post("/calls/connect")
async def calls_connect(
    body: dict,
    request: Request,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Business-initiated call: the softphone hands us its SDP offer; we ask Meta
    to place the call. Returns {call_id}. The customer's SDP answer arrives on the
    calls webhook and is relayed to the phone. Records an outbound Call row so
    it shows in the Calls log."""
    if _wants_messenger(body):
        return await _connect_messenger(body, request, db, agent)
    from app.core.phone import is_plausible_phone
    from app.services import call_log
    to = str((body or {}).get("to") or "").lstrip("+").strip()
    sdp = (body or {}).get("sdp")
    name = str((body or {}).get("name") or "").strip() or None
    from app.core.whatsapp_recipient import account_id
    if not account_id(to) and not is_plausible_phone(to):
        raise HTTPException(status_code=400, detail="A valid WhatsApp recipient is required.")
    if not sdp:
        raise HTTPException(status_code=400, detail="sdp offer is required")
    from app.services import wa_calling
    redis = _redis(request)
    try:
        conv_id = (await call_log.conversation_ids_for(db, [to])).get(to)
    except Exception:
        await db.rollback()
        conv_id = None
    try:
        # Never retried: a second connect would place a second call (138003).
        resp = await wa_calling.connect(to, sdp, biz_opaque=wa_calling.opaque(agent.id, conv_id))
    except Exception as exc:
        info = wa_calling.classify_error(exc)
        if info["code"] == "138006":
            # Meta's "no call permission": whatever grant we had on file is stale
            # (marked, never overwritten — a revoke landing now must survive).
            await call_log.drop_stale_grant(redis, to)
            return _call_error(409, "This customer hasn't allowed calls yet. Send them a call "
                                    "request — you can call as soon as they tap Allow.",
                               "138006", "request_permission")
        return _call_error(502, f"call failed: {info['reason']}", info["code"], info["action"])
    call_id = ((resp.get("calls") or [{}])[0]).get("id")
    if not call_id:
        return _call_error(502, "Meta did not return a call id", "meta_unavailable", "retry")
    # We own it: nobody else can "answer" our outbound call.
    await _redis_set(redis, f"wa:call:answered:{call_id}", f"{agent.id}|{agent.name or ''}", 3600)
    pid = None
    try:
        if account_id(to):
            from app.services.identity import resolve_or_create_person
            identity = await resolve_or_create_person(db, "whatsapp", to, display_name=name,
                                                       source="whatsapp_call", confidence="deterministic")
            pid = identity.person_id
        else:
            from app.services.identity import resolve_person_id_for_wa_id
            pid = await resolve_person_id_for_wa_id(db, to, source="whatsapp_call")
        await db.commit()
    except Exception:
        await db.rollback()
    # A webhook carrying our opaque data may already have written the row.
    if account_id(to):
        await call_log.upsert_outbound(call_id, None, agent_id=agent.id, name=name, person_id=pid, external_id=to)
    else:
        await call_log.upsert_outbound(call_id, to, agent_id=agent.id, name=name, person_id=pid)
    # The customer's answer (or Meta's terminate) may have beaten this row.
    await call_log.apply_early(redis, call_id)
    await call_log.publish_update(redis, call_id)
    return {"ok": True, "call_id": call_id}


@router.get("/calls")
async def list_calls(
    request: Request,
    limit: int = 50,
    wa_id: str | None = None,
    view: str | None = None,
    channel: str | None = None,
    psid: str | None = None,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Recent calls (newest first) for the Calls view — like a phone's
    recents. `wa_id` (or `psid`, a Messenger customer) narrows to one
    customer; `channel` to one platform; `view=follow_up` to the missed and
    callback calls nobody has returned yet."""
    from app.services import call_log
    await call_log.sweep_stale(db, _redis(request))
    q = select(Call)
    if wa_id:
        from app.core.whatsapp_recipient import account_id
        q = q.where(call_log.whatsapp_call_matches(account_id(wa_id) or _digits(wa_id)))
    if psid:
        q = q.where(Call.channel == MESSENGER, Call.external_id == _psid(psid))
    if channel:
        q = q.where(Call.channel == channel.lower())
    if view == "follow_up":
        q = q.where(Call.status.in_(call_log.FOLLOW_UP), Call.follow_up_done_at.is_(None))
    rows = (await db.execute(
        q.order_by(Call.started_at.desc()).limit(min(max(limit, 1), 200))
    )).scalars().all()
    out = await call_log.serialize_rows(db, rows)
    if view == "follow_up":
        out = [r for r in out if r["follow_up_open"]]
    return out


@router.get("/calls/{call_id}")
async def get_call(
    call_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """One call's current row — what a phone that lost its connection reads to
    learn how the call on its screen really ended."""
    from app.services import call_log
    # A phone polling a ringing call must learn it's over even when nobody
    # opens the Calls view (the other place stale rings are swept).
    await call_log.sweep_stale(db, _redis(request))
    r = await call_log.row(db, call_id)
    if r is None:
        raise HTTPException(status_code=404, detail="Call not found")
    return r


@router.post("/calls/{call_id}/conversation")
async def open_whatsapp_call_conversation(
    call_id: str,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Open a WhatsApp account's inbox thread from the verified call recipient."""
    from app.core.permissions import require_permission
    from app.core.whatsapp_recipient import account_id
    from app.services.channel import get_or_create_conversation
    from app.services.identity import resolve_or_create_person

    await require_permission(db, agent, "view_conversations", "Inbox access required")
    call = (await db.execute(select(Call).where(Call.call_id == call_id))).scalar_one_or_none()
    recipient = account_id(call.external_id) if call and call.channel == "whatsapp" and not call.wa_id else None
    if recipient is None:
        raise HTTPException(status_code=404, detail="No verified WhatsApp account on this call.")
    identity = await resolve_or_create_person(db, "whatsapp", recipient, display_name=call.caller_name,
                                               source="whatsapp_call", confidence="deterministic")
    conv = await get_or_create_conversation(db, "whatsapp", recipient, person_id=identity.person_id)
    await db.commit()
    return {"conversation_id": str(conv.id)}


async def _refuse_if_colleagues_call(request: Request, call_id: str, agent: Agent,
                                     kind: str | None = None) -> bool:
    """A decline / call-back tapped a moment after a colleague answered must not
    cut off their live conversation: WhatsApp's terminate ends the call for
    everyone. The colleague's answer is the answer lock (set before Meta is
    even asked) or the row already answered by someone else.

    With `kind` (declined | callback) a ringing inbound call is also CLAIMED
    with the same lock before Meta is asked, so a decline and a colleague's
    answer can never both reach Meta. Returns True when this request claimed
    it (release it if Meta refuses)."""
    from app.database import AsyncSessionLocal
    from app.services import call_log
    redis = _redis(request)
    holder = None
    raw = None
    if redis is not None:
        try:
            raw = await redis.get(f"wa:call:answered:{call_id}")
        except Exception:
            raw = None
        hid, hname, hkind = _parse_claim(raw)
        if raw and hid != str(agent.id) and hkind is None:
            holder = hname or "a colleague"
    c = None
    try:
        async with AsyncSessionLocal() as db:
            c = (await db.execute(select(Call.status, Call.agent_id, Call.direction)
                                  .where(Call.call_id == call_id))).first()
            if c is not None and c.status == "answered" and c.agent_id and c.agent_id != agent.id:
                holder = holder or await _agent_display(db, c.agent_id) or "a colleague"
    except Exception:
        c = None
    if c is not None and c.status not in call_log.LIVE:
        return False           # over anyway: terminating it is harmless
    if holder:
        raise HTTPException(status_code=409, detail=f"call already answered by {holder}")
    if kind and not raw and c is not None and c.status == "ringing" and \
            (c.direction or "inbound") != "outbound":
        won, hid, hname, hkind = await _claim_call(redis, call_id, agent, kind)
        if not won and hid and hid != str(agent.id) and hkind is None:
            raise HTTPException(status_code=409,
                                detail=f"call already answered by {hname or 'a colleague'}")
        return won
    return False


async def _agent_display(db: AsyncSession, agent_id) -> str | None:
    return (await db.execute(select(Agent.name).where(Agent.id == agent_id))).scalar_one_or_none()


async def _hang_up_messenger(call_id: str, meta: dict) -> Exception | None:
    """End a Messenger call the documented way: `reject` a customer's call
    still ringing, `terminate` anything else. Returns the error, if any."""
    from app.services import messenger_calling
    from app.database import AsyncSessionLocal
    try:
        async with AsyncSessionLocal() as db:
            r = (await db.execute(select(Call.status, Call.direction)
                                  .where(Call.call_id == call_id))).first()
    except Exception:
        r = None
    ringing_in = r is not None and r.status == "ringing" and (r.direction or "inbound") != "outbound"
    try:
        if ringing_in:
            await messenger_calling.reject(call_id, page_id=meta["page_id"])
        else:
            await messenger_calling.terminate(call_id, page_id=meta["page_id"])
    except Exception as exc:
        return exc
    return None


@router.post("/calls/{call_id}/diagnostics")
async def calls_diagnostics_report(call_id: str, request: Request, body: dict | None = None,
                                   agent: Agent = Depends(get_current_agent)):
    """A device reports what it saw when a call's audio failed to connect
    (services/call_diagnostics). Stored as a short fixed record; never a
    reason to fail the caller's flow."""
    from app.services import call_diagnostics, call_log
    redis = _redis(request)
    row = await call_diagnostics.record(redis, call_id, agent, body)
    if (body or {}).get("audio_setup_failed") is True and row["stage"] in (
        "connect_guard", "ice_failed", "ended_before_audio",
    ):
        info = await call_log.mark_audio_failed(call_id, agent.id, after_provider_end=True)
        if info is not None:
            info.pop("wa_id", None)
            await call_log.publish(redis, {"type": "call_ended", **info})
    return {"ok": True, "reading": row["reading"]}


@router.get("/calls-diagnostics")
async def calls_diagnostics_recent(request: Request, limit: int = 50,
                                   agent: Agent = Depends(get_current_agent)):
    """The recent audio-failure reports, newest first, with a count per
    plain-language reading."""
    from app.services import call_diagnostics
    from app.services.wa_calling import relay_configured
    out = await call_diagnostics.recent(_redis(request), limit)
    out["relay"] = relay_configured()
    return out


@router.post("/calls/{call_id}/terminate")
async def calls_terminate(
    call_id: str,
    request: Request,
    body: dict | None = None,
    agent: Agent = Depends(get_current_agent),
):
    """Hang up, decline or cancel. What it meant is decided by where the call is:
    a ringing inbound call is declined (for the whole team — the caller hears it
    end), our ringing outbound call is cancelled (or failed, with
    `{"reason": "failed"}` when our side couldn't connect), a live call is
    completed."""
    from app.services import wa_calling, call_log
    from app.database import AsyncSessionLocal
    meta = await _call_meta(request, call_id)
    if meta["channel"] == MESSENGER:
        from app.services import messenger_calling
        if not messenger_calling.enabled():
            return _messenger_off()
    claimed = await _refuse_if_colleagues_call(request, call_id, agent, kind="declined")
    if meta["channel"] == MESSENGER:
        err = await _hang_up_messenger(call_id, meta)
        if err is not None:
            if claimed:
                await _release_call(_redis(request), call_id, agent)
            info = messenger_calling.classify_error(err)
            return _call_error(502, f"terminate failed: {info['reason']}", info["code"], info["action"],
                               channel=MESSENGER)
    else:
        try:
            await wa_calling.terminate(call_id)      # retried once on 429 / 5xx inside
        except Exception as exc:
            if claimed:
                await _release_call(_redis(request), call_id, agent)   # it still rings: others may answer
            info = wa_calling.classify_error(exc)
            return _call_error(502, f"terminate failed: {info['reason']}", info["code"], info["action"])
    status, direction = None, None
    try:
        async with AsyncSessionLocal() as db:
            c = (await db.execute(select(Call).where(Call.call_id == call_id))).scalar_one_or_none()
            status, direction = (c.status, c.direction) if c else (None, None)
    except Exception:
        pass
    reason = str((body or {}).get("reason") or "")
    info = None
    if status == "ringing" and direction == "outbound" and reason == "failed":
        # Our side couldn't connect the media before they answered.
        info = await call_log.mark_failed(call_id)
    elif status == "ringing" and direction == "outbound":
        info = await call_log.mark_cancelled(call_id, agent.id)
    elif status == "ringing":
        info = await call_log.mark_declined(call_id, agent.id)
    elif status == "answered" and reason == "failed":
        # Answered, but the audio never formed (the device's 20 s guard): that
        # is a failed call, not a completed one — it stays a follow-up.
        info = await call_log.mark_audio_failed(call_id, agent.id)
    elif status == "answered":
        info = await call_log.mark_ended(call_id)
    if info is not None:
        info.pop("wa_id", None)
        await call_log.publish(_redis(request), {"type": "call_ended", **info})
        return {"ok": True, "call_id": call_id, "outcome": info.get("outcome")}
    # Meta's terminate webhook (or a colleague) closed it first: say how it ended.
    st = await call_log.status_of(call_id)
    return {"ok": True, "call_id": call_id,
            "outcome": call_log.normalize_status(st) if st in call_log.TERMINAL else None}


@router.post("/calls/{call_id}/callback")
async def calls_callback(
    call_id: str,
    request: Request,
    agent: Agent = Depends(get_current_agent),
):
    """Decline now, but flag the customer for a call-back — ends the ringing call
    and marks it `callback` so it surfaces in the Calls view as a follow-up."""
    from app.services import wa_calling, call_log
    meta = await _call_meta(request, call_id)
    if meta["channel"] == MESSENGER:
        from app.services import messenger_calling
        if not messenger_calling.enabled():
            return _messenger_off()
    await _refuse_if_colleagues_call(request, call_id, agent, kind="callback")
    if meta["channel"] == MESSENGER:
        await _hang_up_messenger(call_id, meta)   # may already be gone; still record the intent
    else:
        try:
            await wa_calling.terminate(call_id)
        except Exception:
            pass   # may already be gone; still record the intent
    info = await call_log.mark_callback(call_id, agent.id)
    if info is None:
        # Already over (the caller gave up first): still owe them the call.
        from app.database import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            c = (await db.execute(select(Call).where(Call.call_id == call_id))).scalar_one_or_none()
            if c is not None and c.status == "missed":
                c.status = "callback"
                c.agent_id = agent.id
                await db.commit()
        await call_log.publish_update(_redis(request), call_id)
    else:
        info.pop("wa_id", None)
        await call_log.publish(_redis(request), {"type": "call_ended", **info})
    return {"ok": True, "call_id": call_id}


@router.post("/calls/{call_id}/follow-up-done")
async def calls_follow_up_done(
    call_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Clear a missed / callback call from the follow-up list (handled in chat,
    or not worth a call)."""
    from app.services import call_log
    if not await call_log.mark_follow_up_done(db, call_id):
        raise HTTPException(status_code=404, detail="Call not found")
    await call_log.publish_update(_redis(request), call_id)
    return {"ok": True, "call_id": call_id}


@router.post("/calls/{call_id}/recording")
async def calls_upload_recording(
    call_id: str,
    request: Request,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """The softphone uploads the recorded call audio (both sides mixed) on hangup.
    Saved to disk; then (if whisper_auto) transcription is scheduled immediately,
    otherwise it waits for an on-demand /transcribe. Gated by call_recording_enabled."""
    import aiofiles, os, uuid
    from app.core.config import settings
    from app.models.call import Call
    from app.routers.media import MEDIA_DIR

    if not settings.call_recording_enabled:
        raise HTTPException(status_code=403, detail="Call recording is disabled.")

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Empty recording.")
    MB = 1024 * 1024
    if len(content) > 60 * MB:
        raise HTTPException(status_code=413, detail="Recording too large — max 60 MB.")

    # A second upload for the same call (the softphone retrying after a lost
    # answer, two tabs) must not re-transcribe — or note the call twice —
    # while the first is queued, being transcribed, or done. Only a call with
    # no recording yet, or whose transcription failed, takes a new one.
    existing = (await db.execute(select(Call).where(Call.call_id == call_id)
                                 .with_for_update())).scalar_one_or_none()
    if existing is not None and existing.recording_url and \
            (existing.transcript_status or "none") in ("recorded", "pending", "queued", "processing", "done"):
        return {"ok": True, "call_id": call_id, "will_transcribe": False, "duplicate": True}

    os.makedirs(MEDIA_DIR, exist_ok=True)
    # The stored name is ours; only an audio extension is kept from the
    # client's (the media dir is served — never ".html" from an upload).
    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in (".webm", ".ogg", ".opus", ".oga", ".m4a", ".mp3", ".mp4", ".wav", ".aac", ".mpga"):
        ext = ".webm"
    saved_name = f"call_{uuid.uuid4().hex}{ext}"
    file_path = os.path.join(MEDIA_DIR, saved_name)
    async with aiofiles.open(file_path, "wb") as f:
        await f.write(content)

    public_base = getattr(settings, "media_public_url", "").rstrip("/")
    recording_url = f"{public_base}/api/admin/media/{saved_name}" if public_base else saved_name

    auto = bool(settings.whisper_enabled and settings.whisper_auto)
    c = existing
    if c is None:
        # A recording implies the call happened; keep a row so it can be transcribed.
        c = Call(call_id=call_id, status="completed")
        db.add(c)
    replaced = c.recording_url
    c.recording_url = recording_url
    c.transcript_status = "queued" if auto else "recorded"
    await db.commit()
    # The failed recording this one replaces: referenced by nothing now, yet
    # still served by its old URL — removed (cycle 9 audit). Only our own
    # call_* files inside the media dir.
    if replaced:
        old_name = os.path.basename(replaced.rstrip("/"))
        old_path = os.path.join(MEDIA_DIR, old_name)
        if old_name.startswith("call_") and old_name != saved_name and os.path.isfile(old_path):
            try:
                os.remove(old_path)
            except OSError as exc:
                _log.warning("could not remove replaced recording %s: %s", old_name, exc)

    if auto:
        from app.services.call_transcribe import schedule_transcription
        schedule_transcription(call_id)
    from app.services import call_log
    await call_log.publish_update(getattr(request.app.state, "redis", None), call_id)
    return {"ok": True, "call_id": call_id, "will_transcribe": auto}


@router.get("/calls/{call_id}/transcript")
async def calls_get_transcript(
    call_id: str,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """The transcript + AI summary + insights + status for a call."""
    c = (await db.execute(select(Call).where(Call.call_id == call_id))).scalar_one_or_none()
    if c is None:
        raise HTTPException(status_code=404, detail="Call not found")
    from app.services import transcribe as stt
    return {
        "call_id": c.call_id,
        "status": c.transcript_status,
        # none | recorded | queued | processing | done | failed — the stored
        # status folded to its kind (legacy `pending` = queued), plus the
        # failure in words the team can act on ("today's … budget is used up").
        "state": stt.status_kind(c.transcript_status),
        "failure": (stt.describe(c.transcript_status)
                    if stt.status_kind(c.transcript_status) == "failed" else None),
        "transcript": c.transcript,
        "summary": c.summary,
        "insights": c.insights,
        "language": c.transcript_lang,
        "has_recording": bool(c.recording_url),
        "recording_url": sign_media_url(c.recording_url),
    }


@router.post("/calls/{call_id}/transcribe")
async def calls_transcribe(
    call_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Transcribe + summarise a recorded call on demand (or retry a failed one).
    Needs a recording and the engine on (WHISPER_ENABLED). A call already done
    answers with its result — the same recording is never paid for twice."""
    from app.core.config import settings
    from app.services import call_log
    if not settings.whisper_enabled:
        raise HTTPException(
            status_code=409,
            detail="Transcription isn't enabled yet. Set WHISPER_ENABLED=true (and "
                   "WHISPER_PROVIDER=openai) on the server to turn it on.")
    c = (await db.execute(select(Call).where(Call.call_id == call_id))).scalar_one_or_none()
    if c is None:
        raise HTTPException(status_code=404, detail="Call not found")
    if not c.recording_url:
        raise HTTPException(status_code=409, detail="No recording was captured for this call.")
    if c.transcript_status in ("pending", "queued", "processing"):
        return {"ok": True, "call_id": call_id, "status": c.transcript_status}
    if c.transcript_status == "done" and (c.transcript or c.summary):
        return {"ok": True, "call_id": call_id, "status": "done"}
    c.transcript_status = "queued"
    await db.commit()
    from app.services.call_transcribe import schedule_transcription
    schedule_transcription(call_id)
    await call_log.publish_update(getattr(request.app.state, "redis", None), call_id)
    return {"ok": True, "call_id": call_id, "status": "queued"}


# ── App crash reports ─────────────────────────────────────
# The Android app saves a report when it closes unexpectedly (or a background
# job fails) and sends it here once someone is signed in. Kept for the owner
# (Settings → App crash reports) and logged, so "the app closed" comes with
# the exact stack trace. The same report may arrive twice (a retry after a
# lost answer): report_id makes the second a no-op.

_CRASH_KINDS = {"crash", "nonfatal", "native", "anr"}


def _crash_str(body: dict, key: str, limit: int) -> str:
    v = body.get(key)
    return (v if isinstance(v, str) else ("" if v is None else str(v)))[:limit]


@router.post("/client-crashes")
async def client_crash_report(
    body: dict,
    agent: Agent = Depends(get_current_agent),
    db: AsyncSession = Depends(get_db),
):
    report_id = _crash_str(body, "id", 64).strip()
    if not report_id:
        raise HTTPException(status_code=422, detail="A crash report needs its id")
    kind = _crash_str(body, "kind", 20)
    kind = kind if kind in _CRASH_KINDS else "crash"
    exists = await db.execute(select(ClientCrash.id).where(ClientCrash.report_id == report_id))
    if exists.scalar_one_or_none() is not None:
        return {"ok": True, "duplicate": True}
    sdk = body.get("sdk")
    row = ClientCrash(
        report_id=report_id, agent_id=str(agent.id), agent_name=(agent.name or "")[:120] or None,
        kind=kind, occurred_at=_crash_str(body, "at", 40) or None,
        summary=_crash_str(body, "summary", 500), trace=_crash_str(body, "trace", 60_000),
        thread=_crash_str(body, "thread", 120) or None,
        app_version=_crash_str(body, "app_version", 40), build=_crash_str(body, "build", 40),
        device=_crash_str(body, "device", 120), sdk=sdk if isinstance(sdk, int) else 0,
    )
    db.add(row)
    try:
        await db.commit()
    except Exception:
        await db.rollback()  # a concurrent duplicate: the first one is kept
        return {"ok": True, "duplicate": True}
    _log.warning("android %s from %s (build %s, %s, API %s): %s", kind, agent.name, row.build,
                 row.device, row.sdk, row.summary)
    return {"ok": True}


@router.post("/push/register")
async def push_register(
    body: dict,
    agent: Agent = Depends(get_current_agent),
    db: AsyncSession = Depends(get_db),
):
    """This phone rings for incoming calls even with the app closed: keep its
    Firebase token against the signed-in agent (services/push.py). The same
    token signed in as someone else moves to them — one phone, one owner."""
    token = _crash_str(body, "token", 512).strip()
    if len(token) < 20:
        raise HTTPException(status_code=422, detail="A push registration needs the device token")
    platform = _crash_str(body, "platform", 16).strip().lower() or "android"
    from datetime import datetime, timezone
    row = (await db.execute(select(PushDevice).where(PushDevice.token == token))).scalar_one_or_none()
    now = datetime.now(timezone.utc)
    if row is None:
        row = PushDevice(token=token, agent_id=str(agent.id))
        db.add(row)
    row.agent_id = str(agent.id)
    row.platform = platform if platform in ("android", "ios") else "android"
    row.app_version = _crash_str(body, "app_version", 40)
    row.device = _crash_str(body, "device", 120)
    row.last_seen_at = now
    await db.commit()
    from app.services import push
    return {"ok": True, "push": push.configured()}


@router.post("/push/unregister")
async def push_unregister(
    body: dict,
    agent: Agent = Depends(get_current_agent),
    db: AsyncSession = Depends(get_db),
):
    """Signing out: this phone stops ringing for calls. Only the agent's own
    phone can be taken off (a token is not a secret worth trusting alone)."""
    token = _crash_str(body, "token", 512).strip()
    if token:
        await db.execute(delete(PushDevice).where(PushDevice.token == token,
                                                  PushDevice.agent_id == str(agent.id)))
        await db.commit()
    return {"ok": True}


@router.get("/client-crashes")
async def client_crash_list(
    limit: int = 30,
    agent: Agent = Depends(requires("manage_settings")),
    db: AsyncSession = Depends(get_db),
):
    rows = (await db.execute(
        select(ClientCrash).order_by(ClientCrash.created_at.desc()).limit(max(1, min(limit, 100)))
    )).scalars().all()
    return [{
        "id": r.report_id, "kind": r.kind, "at": r.occurred_at, "received_at": r.created_at.isoformat(),
        "agent_name": r.agent_name, "summary": r.summary, "trace": r.trace, "thread": r.thread,
        "app_version": r.app_version, "build": r.build, "device": r.device, "sdk": r.sdk,
    } for r in rows]


@router.get("/recovery/preview")
async def recovery_preview(
    request: Request,
    job: str | None = None,
    agent: Agent = Depends(requires("manage_settings")),
):
    """What the daily recovery sweeps would send if they ran now — counts and
    up to 3 sample messages per job (handles masked). Sends nothing and claims
    no guard; composes at most 3 messages per job. The owner reads this before
    switching a job on (RECOVERY_*_ENABLED)."""
    from app.services import recovery_jobs
    if job is not None and job not in recovery_jobs.JOBS:
        raise HTTPException(status_code=422, detail=f"Unknown job — one of {sorted(recovery_jobs.JOBS)}")
    redis = getattr(request.app.state, "redis", None)
    return {"jobs": await recovery_jobs.preview(redis, [job] if job else None),
            "history": await recovery_jobs.health_view(redis)}

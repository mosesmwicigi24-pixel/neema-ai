"""Native WhatsApp ingestion — THE WhatsApp pipeline, in-process.

Every WhatsApp webhook comes through here (routers/whatsapp_webhook →
handle_webhook); there is no flag and no other path. The stages:
  · receive + parse        → parse_events() on the raw Cloud API payload
  · message persistence    → svc.upsert_message(): conversation upsert,
                             provision_user (name + country), previews,
                             broadcasts, and the selective video/document
                             escalation
  · debounce               → a redis token buffer: rapid-fire messages are
                             combined for WHATSAPP_DEBOUNCE_SECONDS and
                             answered ONCE
  · should the agent reply → reconcile_waref + runtime.schedule_reply directly
                             (pause + dedup guards included)
  · voice notes            → call_transcribe's provider dispatch
                             (faster-whisper when installed, OpenAI whisper-1
                             fallback when a key exists)
  · images                 → Claude vision reads the image NATIVELY in run_turn
  · TTS audio replies      → DEFERRED (deliberate): voice notes get a text
                             reply. Revisit if customers miss it.

The wamid lands on the Message row through the existing front-door redis tap that
upsert_message already recovers — replies can quote customer messages.
"""
from __future__ import annotations

import asyncio
import logging
import os
import uuid
from datetime import datetime, timezone

from sqlalchemy import select

from app.core.config import settings
from app.core.whatsapp_recipient import account_id, contact_profiles

_log = logging.getLogger("neema.wa_native")

_bg_tasks: set = set()

# ── Parsing ──────────────────────────────────────────────────────────────────


def _text_of(msg: dict) -> str:
    """The customer-visible text of one webhook message, whatever its type.
    (services/inbound_kinds.py owns the words; this stays for its callers.)"""
    from app.services.inbound_kinds import describe_safely
    d = describe_safely(msg)
    if d["meta"] and d["meta"].get("payload"):
        # Still logged (neema.wa_native is surfaced at INFO): the row now keeps
        # the same facts in messages.raw_meta, so this is a convenience only.
        _log.info("wa unhandled message type %r keys=%s errors=%s",
                  msg.get("type"), sorted(msg.keys()), msg.get("errors"))
    return d["text"]


def parse_events(payload: dict) -> list[dict]:
    """Flatten a Cloud API webhook payload into inbound message events.

    Delivery statuses (sent/delivered/read/failed) are read by parse_statuses
    and stamped onto the outbound rows they belong to."""
    out: list[dict] = []
    for entry in payload.get("entry", []) or []:
        for change in entry.get("changes", []) or []:
            if change.get("field") != "messages":
                continue
            value = change.get("value") or {}
            profiles = contact_profiles(value.get("contacts") or [])
            for msg in value.get("messages", []) or []:
                wa_id = (msg.get("from") or account_id(msg.get("from_user_id")) or "").strip()
                wamid = msg.get("id")
                if not wa_id or not wamid:
                    continue
                mtype = msg.get("type")
                media = None
                if mtype in ("image", "audio", "video", "document", "sticker"):
                    m = msg.get(mtype) or {}
                    media = {"kind": "image" if mtype == "sticker" else mtype,
                             "media_id": m.get("id"),
                             "mime_type": m.get("mime_type"),
                             "filename": m.get("filename"),
                             "caption": (m.get("caption") or "").strip() or None}
                try:
                    ts_ms = int(msg.get("timestamp", "0")) * 1000
                except (TypeError, ValueError):
                    ts_ms = None
                from app.services.inbound_kinds import describe_safely
                d = describe_safely(msg)
                if d["meta"] and d["meta"].get("payload"):
                    _log.info("wa unhandled message type %r keys=%s errors=%s",
                              mtype, sorted(msg.keys()), msg.get("errors"))
                meta = d["meta"]
                context = msg.get("context") or {}
                if context.get("forwarded") or context.get("frequently_forwarded"):
                    meta = {**(meta or {}), "forwarded": True}
                # WhatsApp voicemail: an inbound audio whose id is the call's
                # WACID. Marked so the dashboard folds it into that call's card.
                if mtype == "audio" and str(wamid).startswith("wacid."):
                    meta = {"v": 1, "type": "audio", "kind": "voicemail", "call_id": wamid}
                # Prefer the exact account/phone match. A batch can contain
                # several customers, so another entry is never a fallback.
                profile = profiles.get(wa_id) or profiles.get(wa_id.lstrip("+")) or {}
                out.append({"wa_id": wa_id, "wamid": wamid,
                            "name": profile.get("name"), "contact_profile": profile, "type": mtype,
                            "text": d["text"], "agent_text": d["agent_text"],
                            "wake": d["wake"], "meta": meta,
                            "media": media, "ts_ms": ts_ms,
                            # Click-to-WhatsApp-ad attribution rides the message.
                            "referral": msg.get("referral") or None,
                            # WhatsApp reply-quote: the wamid they replied to.
                            "context_wamid": context.get("id")})
    return out


def parse_statuses(payload: dict) -> list[dict]:
    """[{wamid, status, at, recipient, error}] for every message status in a
    Cloud API payload — the provider's own account of what happened to a
    message we sent (audit, 2026-11-05: until now "sent" meant only that Graph
    answered 200)."""
    out: list[dict] = []
    for entry in payload.get("entry", []) or []:
        for change in entry.get("changes", []) or []:
            if change.get("field") != "messages":
                continue
            for st in (change.get("value") or {}).get("statuses", []) or []:
                if not isinstance(st, dict) or st.get("type") == "call":
                    continue
                wamid, status = st.get("id"), (st.get("status") or "").lower()
                if not wamid or status not in ("sent", "delivered", "read", "failed", "deleted"):
                    continue
                at = None
                try:
                    at = datetime.fromtimestamp(int(st.get("timestamp") or 0),
                                                tz=timezone.utc).isoformat()
                except (TypeError, ValueError, OSError):
                    pass
                err = None
                errors = st.get("errors") or []
                if errors and isinstance(errors[0], dict):
                    e = errors[0]
                    err = f"{e.get('code')}: {e.get('title') or e.get('message') or ''}".strip()
                out.append({"wamid": wamid, "status": status, "at": at,
                            "recipient": st.get("recipient_id"), "error": err})
    return out


def _current_referral(ref: dict | None) -> dict:
    """Provider referral on this inbound row, distinct from first-touch marketing."""
    if not isinstance(ref, dict):
        return {}
    source = str(ref.get("source_type") or "").lower()
    if source not in ("ad", "post"):
        return {}
    source_id = str(ref.get("source_id") or "")[:200]
    if not source_id or not all(c.isascii() and (c.isdigit() or c == "_") for c in source_id):
        return {}
    out = {"source": source, "platform": "facebook"}
    out["ad_id" if source == "ad" else "post_id"] = source_id
    if isinstance(ref.get("headline"), str) and ref["headline"].strip():
        out["headline"] = ref["headline"].strip()[:200]
    return out


async def _capture_referral(db, wa_id: str, ref: dict) -> None:
    """First-touch ad attribution. A message that arrives via a Click-to-WhatsApp
    ad carries a `referral` block (source_type ad/post, source_id, source_url,
    headline). Record where this customer ACTUALLY came from — once; an
    established lead_source or stored ad is never overwritten."""
    from sqlalchemy.orm.attributes import flag_modified
    from app.models.user import User
    from app.models.person import Person

    src_type = (ref.get("source_type") or "").lower()
    source = "facebook_ad" if src_type == "ad" else "facebook"
    # Ad details only for genuine ads (a post referral is organic — it must not
    # render as "Came via ad" in the panel).
    details = {}
    if src_type == "ad":
        details = {k: ref[k] for k in ("source_type", "source_id", "source_url", "headline")
                   if ref.get(k)}

    user = (await db.execute(select(User).where(User.wa_id == wa_id))).scalar_one_or_none()
    if user is None:
        return
    changed = False
    state = dict(user.state or {})
    if not state.get("lead_source"):
        state["lead_source"] = source
        changed = True
    # ad_ref is coupled to the origin: stored only while the recorded origin IS
    # an ad (first touch, or backfilling details for an ad-attributed origin).
    if details and not state.get("ad_ref") and \
            str(state.get("lead_source") or "").endswith("_ad"):
        state["ad_ref"] = details
        changed = True
    if changed:
        user.state = state
        flag_modified(user, "state")
    # The person store MIRRORS the user store's final values (never a different
    # decision), so the panel's user-first read and the person record agree.
    final_source = state.get("lead_source")
    final_ad = state.get("ad_ref")
    if user.person_id:
        p = await db.get(Person, user.person_id)
        if p is not None:
            ps = dict(p.state or {})
            p_changed = False
            if final_source and not ps.get("lead_source"):
                ps["lead_source"] = final_source
                p_changed = True
            if final_ad and not ps.get("ad_ref"):
                ps["ad_ref"] = final_ad
                p_changed = True
            if p_changed:
                p.state = ps
                flag_modified(p, "state")
                changed = True
    if changed:
        await db.commit()
        _log.info("native: %s attributed to %s", wa_id, final_source)


# ── Media: download from the Graph, rehost, transcribe ───────────────────────


async def download_media(media_id: str) -> tuple[str | None, str | None]:
    """(public_url, local_path) for a WhatsApp media id — fetched from the Graph
    with the WABA token and rehosted in our served media dir (Meta's CDN links
    expire). None on any failure; the message still lands, just without media."""
    import httpx
    if not media_id or not settings.waba_token:
        return None, None
    try:
        base = f"https://graph.facebook.com/{settings.waba_api_version}"
        headers = {"Authorization": f"Bearer {settings.waba_token}"}
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
            meta = await client.get(f"{base}/{media_id}", headers=headers)
            if not meta.is_success:
                _log.warning("media meta %s → %s", media_id, meta.status_code)
                return None, None
            info = meta.json()
            blob = await client.get(info.get("url", ""), headers=headers)
            if not blob.is_success or not blob.content:
                _log.warning("media fetch %s → %s", media_id, blob.status_code)
                return None, None
        from app.routers.media import MEDIA_DIR
        os.makedirs(MEDIA_DIR, exist_ok=True)
        ext = media_ext(info.get("mime_type"))
        name = f"wa_{media_id}{ext}"
        path = os.path.join(MEDIA_DIR, name)
        import aiofiles
        async with aiofiles.open(path, "wb") as f:
            await f.write(blob.content)
        public = (settings.media_public_url or "").rstrip("/")
        return (f"{public}/api/admin/media/{name}" if public else name), path
    except Exception as exc:
        _log.warning("media download failed for %s: %s", media_id, exc)
        return None, None


def media_ext(mime: str | None) -> str:
    """The file extension for a WhatsApp media mime type. NEVER trusts
    `mimetypes.guess_extension` alone: on the slim Python image (no
    /etc/mime.types) it answers None for audio/ogg — every voice note was
    saved as a bare `wa_<id>` from the native cutover (2026-07-30) until
    2026-10-05, and OpenAI refuses a file whose name carries no format. The
    table in routers/media._mime_to_ext is the authority; the stdlib
    is only the fallback for types that table doesn't know."""
    import mimetypes
    from app.routers.media import _mime_to_ext
    base = (mime or "").split(";")[0].strip().lower()
    ext = _mime_to_ext(base) if base else ".bin"
    if ext != ".bin":
        return ext
    return (mimetypes.guess_extension(base) or "") if base else ""


async def transcribe_voice_note(path: str | None, redis=None):
    """A voice note → services/transcribe.Transcript (status + words +
    language). The engine never raises; the status says what happened."""
    from app.services import transcribe as stt
    return await stt.transcribe_file(path, kind="voice_note", redis=redis)


# ── Human presence: blue ticks + "typing…" while Neema composes ──────────────


async def _mark_read_and_typing(wamid: str | None) -> None:
    """Mark the customer's last message read AND show the typing indicator —
    what a human at the shop's phone looks like. One Cloud API call; the
    indicator clears itself when the reply lands (or after ~25s). Best-effort:
    presence must never delay or break the actual reply."""
    if not (wamid and settings.waba_token and settings.waba_phone_number_id):
        return
    import httpx
    url = (f"https://graph.facebook.com/{settings.waba_api_version}"
           f"/{settings.waba_phone_number_id}/messages")
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            await client.post(
                url,
                headers={"Authorization": f"Bearer {settings.waba_token}"},
                json={"messaging_product": "whatsapp", "status": "read",
                      "message_id": wamid,
                      "typing_indicator": {"type": "text"}},
            )
    except Exception as exc:
        _log.info("typing indicator failed: %s", exc)


# ── Debounce: rapid-fire messages get ONE considered reply ───────────────────


def _buf_key(wa_id: str) -> str:
    return f"wa:native:buf:{wa_id}"


async def reply_wait(redis, first_key: str, window: int) -> float:
    """How long THIS message waits before the combined turn is answered.

    The window restarts with each new message (a customer still typing is not
    answered mid-thought), but the whole wait is capped from the FIRST message
    of the burst: `reply_window_max_seconds`. `first_key` holds when the burst
    began; it is set by the first message and cleared when the burst is
    answered. Never raises; with no redis it is the plain window."""
    import time
    window = max(int(window or 0), 1)
    cap = int(getattr(settings, "reply_window_max_seconds", 0) or 0)
    if redis is None or cap <= 0:
        return float(window)
    try:
        now = time.time()
        await redis.set(first_key, str(now), nx=True, ex=max(cap * 3, 600))
        raw = await redis.get(first_key)
        first = float(raw.decode() if isinstance(raw, bytes) else raw)
        return float(max(1.0, min(window, cap - (now - first))))
    except Exception:
        return float(window)


def _tok_key(wa_id: str) -> str:
    return f"wa:native:tok:{wa_id}"


async def _enqueue(redis, wa_id: str, text: str, media: dict | None,
                   msg_id: str | None = None) -> int | None:
    """Buffer one message and bump the debounce token. Returns the token, or None
    when redis is down (caller then replies immediately — no debounce, no loss).
    `msg_id` is the stored row's id: the turn that answers this buffer learns
    exactly which rows it is answering (audit, 2026-11-05)."""
    if redis is None:
        return None
    import json
    try:
        await redis.rpush(_buf_key(wa_id), json.dumps({"text": text, "media": media,
                                                       "id": msg_id}))
        await redis.expire(_buf_key(wa_id), 600)
        tok = await redis.incr(_tok_key(wa_id))
        await redis.expire(_tok_key(wa_id), 600)
        return int(tok)
    except Exception:
        return None


async def _drain(redis, wa_id: str, token: int) -> tuple[str, dict | None, list[str]] | None:
    """The combined buffered turn (text, media, the ids of the rows it answers)
    — or None when a newer message superseded this flush (its own flush will
    carry the whole buffer)."""
    import json
    try:
        current = await redis.get(_tok_key(wa_id))
        if current is None or int(current) != token:
            return None
        raw = await redis.lrange(_buf_key(wa_id), 0, -1)
        await redis.delete(_buf_key(wa_id))
    except Exception:
        return None
    texts, media, ids = [], None, []
    images: list[dict] = []
    for r in raw:
        try:
            item = json.loads(r)
        except Exception:
            continue
        if (item.get("text") or "").strip():
            texts.append(item["text"].strip())
        # Prefer an image so the agent SEES what they sent; else keep the latest.
        if item.get("media") and (media is None or item["media"].get("type") == "image"):
            media = item["media"]
        # EVERY photo of the burst (the Melchizkek thread, 2026-11-15: two
        # cassocks sent together, "make these two for me", and the turn was
        # handed one picture — "thank you for the photo… if this photo shows
        # a different piece"). In the order they were sent, each once.
        m = item.get("media")
        if m and m.get("type") == "image" and m.get("url") and \
                all(m["url"] != x.get("url") for x in images):
            images.append(m)
        if item.get("id"):
            ids.append(str(item["id"]))
    if media is not None and len(images) > 1:
        cap = max(int(getattr(settings, "turn_photos_max", 4) or 4), 1)
        images = images[-cap:]
        media = dict(images[0], more=images[1:])
    return "\n".join(texts), media, ids


def _is_doc_request(text: str | None) -> bool:
    """The customer wants a FILE we can't auto-produce (a PDF, a brochure, a
    price list…) — a human sends those. Matches the document half of the
    media-request vocabulary (incl. its Swahili terms); PHOTO requests are NOT matched here
    because Neema now sends product-photo cards herself."""
    import re
    low = (text or "").lower()
    if not low:
        return False
    doc_words = ("pdf", "catalogue", "catalog", "brochure", "flyer", "lookbook",
                 "price list", "pricelist", "document", "invoice", "quotation",
                 "katalogi", "brosha")
    if not any(w in low for w in doc_words):
        return False
    # Only when they're ASKING for it, not merely mentioning it.
    return bool(re.search(
        r"(send|share|attach|forward|drop|give|email|whatsapp|nitumie|tuma|need|want|have)",
        low))


async def _escalate_doc_request(redis, wa_id: str, text: str) -> None:
    """Flip the conversation to a human with a visible reason."""
    from datetime import datetime, timezone
    from app.database import AsyncSessionLocal
    from app.models.conversation import Conversation, InterceptMode
    from app.models.intercept import Intercept, InterceptAction

    async with AsyncSessionLocal() as db:
        conv = (await db.execute(select(Conversation).where(
            Conversation.wa_id == wa_id))).scalar_one_or_none()
        if conv is None or conv.intercept_mode == InterceptMode.human:
            return
        conv.intercept_mode = InterceptMode.human
        conv.assigned_agent_id = None
        conv.intercept_since = datetime.now(timezone.utc)
        reason = "Customer requested a document/file — a human should send it"
        db.add(Intercept(conversation_id=conv.id, agent_id=None,
                         action=InterceptAction.intercept, note=reason))
        await db.commit()
        conv_id = str(conv.id)
    if redis is not None:
        import json as _json
        try:
            await redis.publish("ws:channel:agents:all", _json.dumps({
                "event": "notification", "type": "media_escalation",
                "title": "📎 Media Request",
                "body": f"📎 {text[:120]} — conversation is ready for pickup",
                "wa_id": wa_id, "conv_id": conv_id}))
            await redis.publish(f"ws:channel:{conv_id}", _json.dumps({
                "type": "intercept_changed", "conversationId": conv_id,
                "mode": "human", "assignedAgentId": None,
                "eventKind": "intercept",
                "eventReason": "Customer requested a document/file"}))
        except Exception:
            pass
    _log.info("native: %s asked for a document — escalated to human", wa_id)


async def _reply_after_debounce(redis, wa_id: str, token: int | None,
                                text: str, media: dict | None,
                                msg_id: str | None = None) -> None:
    """Wait out the debounce window, then answer the COMBINED turn once."""
    from app.agent import runtime
    from app.database import AsyncSessionLocal

    inbound_ids: list[str] = [msg_id] if msg_id else []
    if token is not None:
        _first = f"wa:native:first:{wa_id}"
        await asyncio.sleep(await reply_wait(redis, _first, settings.whatsapp_debounce_seconds))
        drained = await _drain(redis, wa_id, token)
        if drained is None:
            return                            # superseded — a later flush owns it
        try:
            await redis.delete(_first)        # the burst is answered: the next one starts fresh
        except Exception:
            pass
        text, media, inbound_ids = drained
    # Voice notes: their tokens become the customer's words (or the reason
    # they couldn't be heard) — waited for, bounded, if still transcribing.
    try:
        from app.services import voice_notes
        text = await voice_notes.resolve(text, channel="whatsapp", key=wa_id)
    except Exception as exc:
        _log.warning("native: voice-note resolution failed for %s: %s", wa_id, exc)
        from app.services.voice_notes import TOKEN_RE
        text = TOKEN_RE.sub("(the customer sent a voice note)", text or "")
    # Videos: their tokens become what the video shows and says, and its
    # stills become the turn's picture (waited for, bounded, like a note).
    try:
        from app.services import video_notes
        text, media = await video_notes.resolve(text, media, channel="whatsapp", key=wa_id, redis=redis)
    except Exception as exc:
        _log.warning("native: video resolution failed for %s: %s", wa_id, exc)
        from app.services.video_notes import TOKEN_RE as _VTOK, turn_line as _vline
        text = _VTOK.sub(_vline({"status": "failed:error"}), text or "")
    if not (text or media):
        return

    # A request for a FILE (pdf/brochure/price list) goes to a human — Neema can
    # send product photos herself, but not produce documents.
    from app.services import quotation_intake
    formal_quote = settings.hub_quotation_intake_enabled and quotation_intake.classify_request(text or "")
    if settings.hub_quotation_intake_enabled and settings.hub_quotation_automation_enabled and not formal_quote:
        from app.services import quotation_automation
        formal_quote = quotation_automation.parse(text or "") is not None
    if media is None and _is_doc_request(text) and not formal_quote:
        await _escalate_doc_request(redis, wa_id, text)
        return

    # A human has this conversation → the AI stays silent (parity with /profile).
    try:
        from app.models.conversation import Conversation, InterceptMode
        async with AsyncSessionLocal() as db:
            conv = (await db.execute(select(Conversation).where(
                Conversation.wa_id == wa_id))).scalar_one_or_none()
            if conv is not None and conv.intercept_mode != InterceptMode.ai and not formal_quote:
                _log.info("native: %s is %s — not replying", wa_id,
                          conv.intercept_mode.value)
                # Copilot: draft a suggestion for the human + keep capturing
                # facts (plan C2/C3). Never a customer-facing send.
                try:
                    from app.services import copilot
                    copilot.schedule_human_held(redis, wa_id, "whatsapp", text)
                except Exception:
                    pass
                return
            # Cross-channel bridge: a wa.me deep-link ref in the text links this
            # number to the social contact + rebuilds their cart (parity).
            try:
                from app.services.identity import reconcile_waref
                await reconcile_waref(db, redis, wa_id, text)
            except Exception:
                pass
    except Exception as exc:
        _log.warning("native pre-reply checks failed for %s: %s", wa_id, exc)

    # Human presence: blue-tick their message and show "typing…" while the
    # reply composes (the agent turn takes seconds — silence there feels dead).
    if redis is not None:
        try:
            last = await redis.get(f"wa:native:lastwamid:{wa_id}")
            if isinstance(last, bytes):
                last = last.decode()
            await _mark_read_and_typing(last)
        except Exception:
            pass

    dedup = f"native:{wa_id}:{token if token is not None else text[:32]}"
    await runtime.schedule_reply(redis, wa_id, text, dedup, media=media,
                                 inbound_ids=inbound_ids)


# ── Entry point ──────────────────────────────────────────────────────────────


async def _ingest_one(event: dict, redis) -> None:
    wa_id, wamid = event["wa_id"], event["wamid"]
    # Track the latest inbound wamid — the read/typing presence call needs it.
    if redis is not None:
        try:
            await redis.set(f"wa:native:lastwamid:{wa_id}", wamid, ex=86400)
        except Exception:
            pass
    # Idempotency: Meta retries webhooks — each wamid is processed once. The
    # permanent `seen` mark is set only AFTER the message is persisted; until
    # then a short `inflight` guard absorbs concurrent duplicate deliveries.
    # A crash mid-ingest releases the guard and propagates (the front door then
    # returns 502), so Meta redelivers — a message is never acked-and-lost.
    if redis is not None:
        try:
            if await redis.get(f"wa:native:seen:{wamid}"):
                return
            if not await redis.set(f"wa:native:inflight:{wamid}", "1", nx=True, ex=120):
                return
        except Exception:
            pass
    try:
        await _ingest_guarded(event, redis)
    except Exception:
        if redis is not None:
            try:
                await redis.delete(f"wa:native:inflight:{wamid}")
            except Exception:
                pass
        raise
    if redis is not None:
        try:
            await redis.set(f"wa:native:seen:{wamid}", "1", ex=24 * 3600)
            await redis.delete(f"wa:native:inflight:{wamid}")
        except Exception:
            pass


async def _store_account_message(db, redis, event: dict, text: str, media_url: str | None, meta: dict | None):
    """Put phone-free replies in the human inbox without inventing a phone-number user."""
    from sqlalchemy.dialects.postgresql import insert
    from app.models.message import Message, MsgDirection, MsgSender
    from app.services.channel import get_or_create_conversation
    from app.services.identity import resolve_or_create_person
    from app.services.messaging import _broadcast

    recipient, wamid = event["wa_id"], event["wamid"]
    name = event.get("name")
    identity = await resolve_or_create_person(db, "whatsapp", recipient, display_name=name,
                                               raw_profile={"contact_profile": event["contact_profile"]}
                                               if event.get("contact_profile") else None,
                                               source="whatsapp_inbound", confidence="deterministic")
    conv = await get_or_create_conversation(db, "whatsapp", recipient, person_id=identity.person_id)
    medium = event.get("media") or {}
    message_id = uuid.uuid5(uuid.NAMESPACE_URL, "neema:whatsapp-account-message:" + wamid)
    now = datetime.now(timezone.utc)
    result = await db.execute(insert(Message).values(
        id=message_id, channel="whatsapp", external_id=recipient, conversation_id=conv.id,
        person_id=identity.person_id, name=name[:100] if name else None,
        direction=MsgDirection.inbound, sender=MsgSender.user, text=text,
        waba_msg_id=wamid, ts_ms=event.get("ts_ms"), media_url=media_url,
        media_type=medium.get("kind"), media_caption=medium.get("caption"), raw_meta=meta,
    ).on_conflict_do_nothing(index_elements=["id"]).returning(Message.id))
    if result.scalar_one_or_none() is None:
        await db.rollback()
        return
    from app.services.messaging import _record_self_introduction
    await _record_self_introduction(db, identity.person_id,
                                   text if event.get("type") == "text"
                                   and not (meta or {}).get("forwarded") and not (meta or {}).get("kind") else None)
    if event.get("type") == "text":
        from app.services import reported_contact
        await reported_contact.record(db, identity.person_id, text=text, channel="whatsapp", at=now, meta=meta, conversation_id=conv.id)
    conv.last_message_at = now
    conv.last_message_preview = text[:100]
    await db.commit()
    if event.get("type") == "text":
        from app.services import copilot
        copilot.schedule_account_capture(redis, recipient, text, str(message_id))
    try:
        await _broadcast(redis, str(conv.id), {"type": "message", "conversationId": str(conv.id),
                         "channel": "whatsapp", "direction": "inbound", "sender": "user",
                         "id": str(message_id), "text": text, "created_at": now.isoformat(),
                         "media_type": medium.get("kind"), "media_url": media_url})
    except Exception:
        _log.warning("WhatsApp account reply saved but live delivery failed", exc_info=True)


async def _ingest_guarded(event: dict, redis) -> None:
    """The actual ingest work — runs under _ingest_one's wamid guard."""
    from app.database import AsyncSessionLocal
    from app.schemas.bridge import MessageDto
    from app.services import messaging as svc

    wa_id, wamid = event["wa_id"], event["wamid"]
    from app.services import voice_notes
    # Typed text never carries a voice token (defence in depth — resolution
    # checks ownership too).
    text = voice_notes.strip_tokens(event.get("text") or "")
    from app.services import video_notes as _vn
    text = _vn.strip_tokens(text)
    from app.services import web_handoff
    original = text
    text, proof = web_handoff.strip_proofs(text)
    handoff_message = text != original and not event.get("media")
    if handoff_message and not text:
        text = "I'd like help continuing my website enquiry."
    media = event.get("media")
    meta = dict(event["meta"]) if isinstance(event.get("meta"), dict) else None
    current_referral = _current_referral(event.get("referral"))
    if current_referral:
        meta = {**(meta or {}), "current_referral": current_referral}
    media_url, media_path = None, None
    # A reaction names the message it reacts to: keep a snippet of it so the
    # thread reads "Reacted ❤️ to “the brass chalice is KES 12,000”".
    if meta and meta.get("kind") == "reaction" and meta.get("to_wamid"):
        try:
            from app.models.message import Message as _RMsg
            from app.database import AsyncSessionLocal as _RASL
            async with _RASL() as _rdb:
                target = (await _rdb.execute(select(_RMsg).where(
                    _RMsg.waba_msg_id == meta["to_wamid"])
                    .order_by(_RMsg.created_at.desc()).limit(1))).scalar_one_or_none()
            if target is not None:
                snippet = (target.text or "").strip()[:90] or (
                    f"[{target.media_type}]" if target.media_type else "")
                if snippet:
                    meta["to_text"] = snippet
                meta["to_sender"] = getattr(target.sender, "value", str(target.sender or "")) or None
        except Exception:
            pass
    if media and media.get("media_id"):
        media_url, media_path = await download_media(media["media_id"])
    if account_id(wa_id):
        async with AsyncSessionLocal() as db:
            await _store_account_message(db, redis, event, text, media_url, meta)
        return
    # A VOICE NOTE IS THE MESSAGE. Saved now as `queued` (the thread shows
    # "Transcribing…"), transcribed in the background — Meta's webhook never
    # waits on a provider — and the turn carries a token the reply resolves
    # into the customer's words after the debounce window (services/voice_notes).
    voice_id = uuid.uuid4() if (media and media.get("kind") == "audio") else None
    # Every inbound row's id is chosen here so the reply turn can name the
    # exact rows it answers (a second message that lands while a turn composes
    # must not be answered twice — audit, 2026-11-05).
    row_id = voice_id or uuid.uuid4()
    # A VIDEO IS READ: a few stills and its sound, in the background, exactly
    # as a voice note is transcribed (services/video_notes; owner, 2026-12-14).
    from app.services import video_notes
    video_id = row_id if (media and media.get("kind") == "video" and media_path
                          and settings.video_reading) else None
    if handoff_message:
        row_id = uuid.uuid5(uuid.NAMESPACE_URL, "neema:web-handoff:" + wamid)

    dto = MessageDto(
        wa_id=wa_id, name=event.get("name"), direction="inbound",
        text=text, ts_ms=event.get("ts_ms"), docid=wamid,
        media_type=(media or {}).get("kind"), media_url=media_url,
        media_id=(media or {}).get("media_id"),
        media_caption=(media or {}).get("caption"),
        mime_type=(media or {}).get("mime_type"),
        filename=(media or {}).get("filename"),
        raw_meta=meta,
    )
    # WhatsApp-native quote: resolve which of OUR messages they replied to, so
    # the thread shows the quote (with thumbnail) and the agent knows exactly
    # what "this one" means. Best-effort.
    quoted = None
    if event.get("context_wamid"):
        try:
            from app.models.message import Message as _Msg
            from app.database import AsyncSessionLocal as _ASL
            async with _ASL() as _qdb:
                quoted = (await _qdb.execute(select(_Msg).where(
                    _Msg.waba_msg_id == event["context_wamid"])
                    .order_by(_Msg.created_at.desc()).limit(1))).scalar_one_or_none()
        except Exception:
            quoted = None
    if quoted is not None:
        q = (quoted.text or "").strip()[:120] or f"[{quoted.media_type or 'message'}]"
        text = f'[replying to your message: "{q}"] {text}'.strip()

    async with AsyncSessionLocal() as db:
        if handoff_message:
            from app.models.message import Message
            # The proof and the provider message must commit together. This
            # also deduplicates deliveries when Redis is unreachable.
            await web_handoff.lock_browser(db, "wa-handoff:" + wamid)
            if await db.get(Message, row_id) is not None:
                return
            if settings.web_handoff_enabled and proof and event.get("type") == "text" and not media:
                linked = await web_handoff.redeem(db, proof, svc._normalize_wa_id(wa_id), wamid)
                if linked and linked.cart_code:
                    dto.text = f"{dto.text}\nCart {linked.cart_code}."
                    text = f"{text}\nCart {linked.cart_code}."
        # Genuinely first contact? (Checked against the Conversation table, so
        # the new-customer notification fires once, not on every text.)
        from app.models.conversation import Conversation
        is_new = (await db.execute(select(Conversation.id).where(
            Conversation.wa_id == svc._normalize_wa_id(wa_id)))).scalar_one_or_none() is None
        # The one persistence path: conversation upsert, provision_user
        # (name + country), previews, broadcast, video/document escalation.
        if handoff_message:
            await svc.upsert_message(db, redis, dto, message_id=row_id, provider_message_id=wamid,
                                     contact_profile=event.get("contact_profile"))
        else:
            await svc.upsert_message(db, redis, dto, message_id=row_id,
                                     transcript_status="queued" if voice_id else None,
                                     video_read=video_id is not None, contact_profile=event.get("contact_profile"))
        if quoted is not None:
            try:
                from app.models.message import Message as _Msg
                _row = (await db.execute(select(_Msg).where(
                    _Msg.waba_msg_id == wamid)
                    .order_by(_Msg.created_at.desc()).limit(1))).scalar_one_or_none()
                if _row is not None and _row.reply_to_id is None:
                    _row.reply_to_id = quoted.id
                    _row.reply_to_text = (quoted.text or "")[:300]
                    _row.reply_to_sender = "ai"
                    await db.commit()
            except Exception:
                pass
        # Click-to-WhatsApp-ad attribution (best-effort, never blocks ingest).
        if event.get("referral"):
            try:
                await _capture_referral(db, svc._normalize_wa_id(wa_id), event["referral"])
            except Exception as exc:
                _log.warning("referral capture failed for %s: %s", wa_id, exc)
    if is_new and redis is not None:
        import json as _json
        try:
            await redis.publish("ws:channel:agents:all", _json.dumps({
                "event": "notification", "type": "new_conversation",
                "title": f"New chat from {event.get('name') or wa_id}",
                "body": (text or f"[{(media or {}).get('kind', 'message')}]")[:160],
                "wa_id": wa_id}))
        except Exception:
            pass

    if voice_id is not None:
        voice_notes.schedule(voice_id, path=media_path, redis=redis)
    if video_id is not None:
        video_notes.schedule(video_id, path=media_path, redis=redis,
                             owner=video_notes.owner_of("whatsapp", wa_id))

    # Presence and plumbing are not questions — a reaction, a sticker, a number
    # change, a call-permission tap, a deleted or edited message: show them in
    # the thread but never wake the agent (a 👍 must not earn a sales reply).
    # (inbound_kinds.describe decides; a reaction stays silent even when an
    # older event dict carries no `wake`.)
    if event.get("wake") is False or event.get("type") == "reaction":
        return

    # What the agent should respond to for THIS message.
    turn_media = None
    if media and media["kind"] == "image" and media_url:
        turn_media = {"type": "image", "url": media_url,
                      "caption": media.get("caption") or ""}
    turn_text = text
    # A type whose stored line is for people (a welcome, an unsupported
    # message) hands the agent its own instruction-free description instead.
    # (Never for a voice note — its words arrive through the token below.)
    agent_text = voice_notes.strip_tokens(event.get("agent_text") or "")
    if not handoff_message and agent_text and agent_text != event.get("text") and voice_id is None:
        turn_text = text.replace(event.get("text") or "", agent_text, 1) if event.get("text") else agent_text
    if voice_id is not None:
        turn_text = "\n".join(p for p in (text, voice_notes.token(voice_id)) if p)
    elif video_id is not None:
        # its caption (if any) and a token the reply turns into what the
        # video shows and says
        turn_text = "\n".join(p for p in (video_notes.strip_tokens(media.get("caption") or text),
                                          video_notes.token(video_id)) if p)
    elif not turn_text and media and not turn_media:
        turn_text = media.get("caption") or f"(the customer sent a {media['kind']})"

    token = await _enqueue(redis, wa_id, turn_text, turn_media, str(row_id))
    task = asyncio.create_task(
        _reply_after_debounce(redis, wa_id, token, turn_text, turn_media, str(row_id)))
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)


async def handle_webhook(payload: dict, redis) -> tuple[int, int]:
    """Process one raw webhook payload natively. Returns (ingested, failed).
    Failed events have released their wamid guard, so the front door returns
    non-200 for them and Meta redelivers. Never raises."""
    n = failed = 0
    try:
        statuses = parse_statuses(payload)
        if statuses:
            try:
                from app.database import AsyncSessionLocal
                from app.services import messaging as _svc
                async with AsyncSessionLocal() as db:
                    await _svc.record_delivery_statuses(db, statuses)
            except Exception as exc:
                _log.info("delivery statuses not recorded: %s", exc)
        for event in parse_events(payload):
            try:
                await _ingest_one(event, redis)
                n += 1
            except Exception as exc:
                failed += 1
                _log.exception("native ingest failed for %s (Meta will retry): %s",
                               event.get("wamid"), exc)
    except Exception as exc:
        failed += 1
        _log.exception("native webhook handling failed: %s", exc)
    return n, failed

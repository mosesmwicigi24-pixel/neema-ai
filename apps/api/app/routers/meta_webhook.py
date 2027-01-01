"""Meta Messenger + Instagram webhook — verification handshake + inbound capture.

This is the neema-hosted Callback URL for the Meta app's Messenger/Instagram
webhook (docs/MULTICHANNEL_IDENTITY_PLAN.md, Phase 1). It handles:

  * GET  /api/meta/webhook  — Meta's subscription handshake: echo `hub.challenge`
    iff `hub.verify_token` matches settings.meta_verify_token.
  * POST /api/meta/webhook  — inbound events: verify the X-Hub-Signature-256,
    then CAPTURE the sender as a person/identity (channel = messenger | instagram,
    external_id = PSID | IGSID) and log the event. Always acks 200 fast.

**Scope:** inbound DMs now land in the unified inbox — each event resolves the
sender to a person/identity, gets-or-creates the (channel, sender) conversation,
and stores the message (idempotent on the Meta message id). Outbound *replies*
(agent answering Messenger/IG) are the next slice (C4) — a Send-API sender.

The webhook is INERT until `meta_verify_token` is configured (handshake 403s),
so deploying this changes nothing until you switch it on in the Meta app.
"""
import hashlib
import hmac
import logging
import uuid

from fastapi import APIRouter, Form, Request, Response, Depends
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.database import get_db
from app.services.customer_photos import author_photo

router = APIRouter()
_log = logging.getLogger("neema.meta")


@router.get("/webhook")
async def verify_webhook(request: Request):
    """Meta subscription handshake. Returns the challenge as plain text on a
    matching verify token, else 403."""
    params = request.query_params
    mode = params.get("hub.mode")
    token = params.get("hub.verify_token")
    challenge = params.get("hub.challenge", "")

    if not settings.meta_verify_token:
        _log.warning("Meta webhook GET hit but META_VERIFY_TOKEN is unset — refusing.")
        return Response(status_code=403)
    if mode == "subscribe" and token and hmac.compare_digest(token, settings.meta_verify_token):
        return PlainTextResponse(challenge)
    return Response(status_code=403)


def _valid_signature(raw_body: bytes, header: str | None) -> bool:
    """Verify Meta's X-Hub-Signature-256 (HMAC-SHA256 of the raw body with the
    app secret). Skipped (returns True) when meta_app_secret is unset — dev only."""
    if not settings.meta_app_secret:
        return True
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(
        settings.meta_app_secret.encode(), raw_body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, header.split("=", 1)[1])


@router.post("/webhook")
async def receive_webhook(request: Request, db: AsyncSession = Depends(get_db)):
    """Receive Messenger/Instagram events. Verifies the signature, captures the
    sender identity, logs, and acks 200 (Meta retries on non-200). WhatsApp
    payloads misrouted here are delegated to the WhatsApp front door under ITS
    signature rules, and follow its ack/403/502 contract."""
    raw = await request.body()
    sig = request.headers.get("x-hub-signature-256")

    try:
        payload = await request.json()
    except Exception:
        payload = None

    if isinstance(payload, dict) and payload.get("object") == "whatsapp_business_account":
        # The Meta app's WhatsApp callback URL points here instead of
        # /api/wa/webhook. Handle it correctly anyway — one front door, wherever
        # Meta delivers — but say so loudly so the config gets fixed.
        # The WHATSAPP validator is authoritative for these payloads and must
        # pass BEFORE any processing: this route's own check may use the wrong
        # secret (WhatsApp product in a different Meta app → WHATSAPP_APP_SECRET)
        # or no secret at all (META_APP_SECRET unset) — an unverified payload
        # must never reach the pipeline.
        from app.routers import whatsapp_webhook as wa
        if not wa._valid_signature(raw, sig):
            _log.warning("WhatsApp payload on /api/meta/webhook rejected: bad signature")
            return Response(status_code=403)
        _log.warning("WhatsApp event arrived on /api/meta/webhook — set the "
                     "WhatsApp callback URL to /api/wa/webhook. Processing it natively.")
        return await wa.process_payload(request, raw, sig)

    if not _valid_signature(raw, sig):
        _log.warning("Meta webhook POST rejected: bad X-Hub-Signature-256")
        return Response(status_code=403)
    if payload is None:
        return PlainTextResponse("EVENT_RECEIVED")

    # object=page → Messenger; object=instagram → Instagram DM. Same event shape.
    channel = "instagram" if payload.get("object") == "instagram" else "messenger"

    redis = getattr(request.app.state, "redis", None)
    # Messenger calling (page `calls` / `call_permission_reply` fields). A tap:
    # best-effort, and it must never cost the messages in the same delivery.
    try:
        await _handle_messenger_calls(payload, redis)
    except Exception as exc:
        _log.warning("Messenger calls tap failed (continuing): %s", exc)
    try:
        await _capture_events(db, channel, payload, redis=redis)
    except Exception as exc:
        # As on the WhatsApp door (whatsapp_webhook.py): a failed capture is
        # answered 502 so Meta redelivers; the mid dedupe absorbs the repeat.
        # Acking a lost message was the one way a customer's text vanished
        # without a trace (W1, 2026-11-06).
        _log.warning("meta webhook capture failed (%s) — 502 so Meta redelivers: %s", channel, exc)
        return Response(status_code=502)
    try:
        await _capture_comment_events(db, channel, payload, redis=redis)
    except Exception as exc:
        _log.warning("meta comment capture failed (%s) — acking anyway: %s", channel, exc)
    if settings.meta_app_secret and payload.get("object") == "page":
        from app.services import facebook_reply_edits
        try:
            await facebook_reply_edits.capture(db, redis, payload, _own_page_ids())
        except Exception:
            await db.rollback()
            _log.exception("Facebook reply edit sync failed; Meta can redeliver")
            return Response(status_code=502)

    return PlainTextResponse("EVENT_RECEIVED")


def _event_text(message: dict) -> str:
    """Human-readable text for an inbound event — the message text, else a
    placeholder for an attachment (image/sticker/etc.)."""
    text = (message.get("text") or "").strip()
    if text:
        return text
    atts = message.get("attachments") or []
    if atts:
        return f"[{atts[0].get('type', 'attachment')}]"
    return ""


# Messenger's thumbs-up is a STICKER (the Like button), sent as an image
# attachment with a sticker_id — three sizes of the same thumb. It is not a
# photo of anything: it is "👍", the customer saying "ok, satisfied" (owner,
# 2026-09-25: "when a thumb up is done, which means satisfaction, you should
# not continue"). Any other sticker is a reaction too, never an item to price.
_LIKE_STICKERS = {"369239263222822", "369239343222814", "369239383222810"}


def _sticker(message: dict) -> str | None:
    """"👍" for Messenger's Like sticker, "[sticker]" for any other sticker,
    None when the message carries no sticker."""
    for att in (message.get("attachments") or []):
        payload = att.get("payload") or {}
        sid = payload.get("sticker_id")
        if sid is None:
            continue
        return "👍" if str(sid) in _LIKE_STICKERS else "[sticker]"
    return None


def _event_media(message: dict) -> tuple[str | None, str | None]:
    """Extract (media_type, media_url) from the first inbound attachment that
    carries a usable URL, else (None, None).

    Meta puts the URL under `payload.url` for image/video/audio/file, but for
    `fallback`/share/story attachments it often sits at the top level (`url`)
    with a null payload. A `fallback` that points at a real Meta CDN asset is a
    photo/video the customer sent (render it inline); one that points at an
    `l.facebook.com` redirect is a shared link (render it as a file/link)."""
    for att in (message.get("attachments") or []):
        payload = att.get("payload") or {}
        url = payload.get("url") or att.get("url")
        if not url:
            continue
        t = (att.get("type") or "").lower()
        if t in ("image", "video", "audio", "file"):
            return t, url
        # fallback / share / story / unsupported — guess from the URL.
        low = url.lower()
        is_redirect = "l.facebook.com" in low or "l.php" in low
        looks_cdn = any(s in low for s in ("fbcdn", "lookaside", "cdninstagram", "scontent"))
        return ("image" if (looks_cdn and not is_redirect) else "file"), url
    return None, None


async def _capture_ad_referral(db: AsyncSession, person_id, channel: str, ref: dict) -> None:
    """First-touch ad attribution for Messenger/IG. Meta's referral block carries
    source (ADS/SHORTLINK/…), ad_id, ref and ads_context_data.ad_title. Stored on
    the person's state once; an established lead_source / stored ad stays."""
    from sqlalchemy.orm.attributes import flag_modified
    from app.models.person import Person
    if person_id is None:
        return
    p = await db.get(Person, person_id)
    if p is None:
        return
    is_ad = bool(ref.get("ad_id")) or (ref.get("source") or "").upper() == "ADS"
    base = "instagram" if channel == "instagram" else "facebook"
    source = f"{base}_ad" if is_ad else base
    # Ad details are stored ONLY for genuine ads (an organic m.me shortlink must
    # never render as "Came via ad"), and only while the ORIGIN is that ad —
    # first touch, or backfilling an ad-attributed origin that lacks details.
    details = {}
    if is_ad:
        details = {k: ref[k] for k in ("source", "type", "ad_id", "ref") if ref.get(k)}
        title = (ref.get("ads_context_data") or {}).get("ad_title")
        if title:
            details["headline"] = title
    st = dict(p.state or {})
    changed = False
    if not st.get("lead_source"):
        st["lead_source"] = source
        changed = True
    ad_origin = str(st.get("lead_source") or "").endswith("_ad")
    if details and ad_origin and not st.get("ad_ref"):
        st["ad_ref"] = details
        changed = True
    if changed:
        p.state = st
        flag_modified(p, "state")
        _log.info("meta: person %s attributed to %s", person_id, source)


def _current_referral(ref: dict, page_id: str) -> dict:
    """A recent provider event, not customer identity or product verification."""
    if not isinstance(ref, dict):
        return {}
    title = (ref.get("ads_context_data") or {}).get("ad_title") if isinstance(ref.get("ads_context_data"), dict) else None
    entry = {name: str(value)[:200] for name, value in {
        "source": ref.get("source"), "ad_id": ref.get("ad_id"), "headline": title,
        "post_id": ref.get("post_id"), "page_id": page_id,
    }.items() if isinstance(value, (str, int)) and value}
    if entry.get("post_id") and not all(char.isascii() and (char.isdigit() or char == "_") for char in entry["post_id"]):
        entry.pop("post_id", None)
    return entry if entry.get("ad_id") or entry.get("headline") or entry.get("post_id") else {}


def _referral_event_key(channel: str, page_id: str, sender: str) -> str:
    return f"meta:referral-current:{channel}:{page_id}:{sender}"


async def _dm_profile(redis, channel: str, sender: str, page_id: str) -> dict:
    from app.services.meta_send import fetch_profile
    key = f"meta:prof:v2:{channel}:{page_id}:{sender}"
    if redis is not None:
        try:
            if not await redis.set(key, "1", nx=True, ex=900):
                return {}
        except Exception:
            _log.debug("Meta profile cache unavailable")
    prof = await fetch_profile(sender, channel, page_id=page_id)
    if prof and redis is not None:
        try:
            await redis.expire(key, 24 * 3600)
        except Exception:
            _log.debug("Could not extend Meta profile cache")
    return prof


async def _capture_events(db: AsyncSession, channel: str, payload: dict, redis=None) -> None:
    """For each inbound Messenger/IG event: resolve the sender to a person/identity,
    get-or-create the (channel, sender) conversation, and store the inbound
    message — so the DM lands in the unified inbox. Idempotent on the Meta message
    id (mid) so a redelivered webhook doesn't duplicate rows. Commits once; the
    caller always acks 200 regardless."""
    import json
    from datetime import datetime, timezone
    from sqlalchemy import select
    from app.services.identity import resolve_or_create_person
    from app.services.channel import get_or_create_conversation
    from app.models.message import Message, MsgDirection, MsgSender
    from app.models.conversation import InterceptMode

    broadcasts: list[tuple[str, dict]] = []
    replies: list[tuple] = []   # (sender, text, mid, page_id, media, row_id)
    media_rehosts: list[tuple[str, str, str]] = []    # (mid, cdn_url, media_type) to re-host
    voice_jobs: list = []                             # (message row id, cdn_url) to transcribe
    video_jobs: list = []                             # (message row id, cdn_url, sender) to read
    captured = 0
    attributed = False
    for entry in payload.get("entry", []):
        for event in entry.get("messaging", []) or entry.get("standby", []):
            sender = (event.get("sender") or {}).get("id")
            message = event.get("message") or {}
            if not sender or message.get("is_echo"):    # skip page echoes
                continue
            sender = str(sender)

            # Message-less events (messaging_referrals, postbacks, delivery/read
            # receipts) must NOT fall through the message path: they have no mid
            # (so Meta redelivery dodges the dedup), and used to insert a blank
            # Message row + phantom "[messenger message]" preview + broadcast.
            # Capture any ad referral they carry, then skip.
            if not event.get("message"):
                # Delivery and read receipts: stamped on the outbound rows they
                # cover (by watermark), as WhatsApp's statuses are — so
                # "delivered"/"read" is known on Messenger/Instagram too.
                for kind in ("delivery", "read"):
                    rc = event.get(kind)
                    if isinstance(rc, dict):
                        from app.services import messaging as _svc
                        await _svc.record_meta_receipt(
                            db, channel, sender, "delivered" if kind == "delivery" else "read",
                            rc.get("watermark"), page_id=str((event.get("recipient") or {}).get("id")
                                                           or entry.get("id") or "") or None,
                            message_ids=rc.get("mids"))
                referral = (event.get("referral")
                            or (event.get("postback") or {}).get("referral"))
                if referral:
                    try:
                        ident = await resolve_or_create_person(
                            db, channel, sender, source=f"{channel}_referral",
                            confidence="deterministic")
                        await _capture_ad_referral(db, ident.person_id, channel, referral)
                        current = _current_referral(referral, str(entry.get("id") or ""))
                        if current and redis is not None:
                            try:
                                await redis.set(_referral_event_key(channel, str(entry.get("id") or ""), sender),
                                                json.dumps(current), ex=600)
                            except Exception:
                                _log.info("Current referral event could not be cached", exc_info=True)
                        attributed = True
                    except Exception as exc:
                        _log.warning("ad referral capture failed (%s): %s", channel, exc)
                continue
            mid = message.get("mid")

            # Idempotency: a redelivered webhook must not create a duplicate.
            if mid:
                dup = (await db.execute(
                    select(Message.id).where(Message.channel == channel,
                                             Message.waba_msg_id == mid).limit(1)
                )).scalar_one_or_none()
                if dup is not None:
                    continue

            from app.services import voice_notes
            text = voice_notes.strip_tokens(_event_text(message))
            from app.services import video_notes as _video_tokens
            text = _video_tokens.strip_tokens(text)
            media_type, media_url = _event_media(message)
            # A sticker is a reaction, not a photo: the thumbs-up is "👍", and
            # no image is loaded, described or priced from it.
            sticker = _sticker(message)
            raw_meta = None
            if sticker:
                text, media_type, media_url = sticker, None, None
                raw_meta = {"v": 1, "type": "sticker", "kind": "sticker",
                            **({"emoji": "👍"} if sticker == "👍" else {})}
            else:
                # An unsent message, Meta's `is_unsupported`, a story mention, a
                # share without a usable link, a legacy location pin: words a
                # person understands + a record (services/inbound_kinds.py).
                from app.services.inbound_kinds import describe_meta_dm
                dm_text, raw_meta = describe_meta_dm(message, channel)
                if dm_text and (not text or text.startswith("[")
                                or raw_meta.get("kind") in ("deleted", "unsupported")):
                    text = dm_text
            # No caption on a media message → give it a clean placeholder that
            # matches the resolved media_type (so "[fallback]" becomes "[image]").
            if media_type and (not text or text.startswith("[")):
                text = f"[{media_type}]"
            # Never persist an empty row — an empty bubble reads as a bug and
            # hides that the customer said something we couldn't ingest. The
            # record keeps a redacted copy so the next one is identifiable.
            if not text and not media_type:
                from app.services.inbound_kinds import unsupported_social
                text, raw_meta = unsupported_social(channel, None, message)

            # Page-scoped IDs and expiring URLs. Retry an unavailable profile
            # on a later inbound DM without hammering Meta on every message.
            page_id = str(entry.get("id") or "")
            prof = await _dm_profile(redis, channel, sender, page_id)
            raw = {}
            if page_id:
                raw["page_id"] = page_id
            if text:
                raw["last_text"] = text
            if "profile_pic" in prof:
                raw["profile_pic"] = prof["profile_pic"]
            contact_profile = {key: prof[key] for key in ("name", "first_name", "last_name", "username", "locale")
                               if prof.get(key)}
            if contact_profile:
                raw["contact_profile"] = contact_profile
            ident = await resolve_or_create_person(
                db, channel, sender,
                source=f"{channel}_inbound", confidence="deterministic",
                display_name=(prof.get("name") or None),
                raw_profile=raw or None,
            )
            # Profile locale ("sw_KE") is a possible clue on the geography
            # record. It does not decide the person's country.
            if prof.get("locale"):
                from app.core.countries import iso_from_locale
                loc_iso = iso_from_locale(prof["locale"])
                if loc_iso:
                    from app.models.person import Person as _Person
                    _p = await db.get(_Person, ident.person_id)
                    # On the geography record it is a POSSIBLE reading — kept
                    # with its source, never deciding the market, and never
                    # overwriting what the customer said (services/geography).
                    if _p is not None:
                        from app.services import geography as _geo
                        await _geo.place(db, _p, [("probable_country", loc_iso,
                                                   {"by": "locale", "confidence": "possible",
                                                    "detail": str(prof["locale"])[:20]})])
            # Ad attribution: a DM opened from a Click-to-Messenger/IG ad carries
            # a referral block on the message itself (message-less referral events
            # are handled — and skipped — at the top of the loop). Record
            # first-touch origin on the person — never overwrite an established one.
            if message.get("referral"):
                try:
                    await _capture_ad_referral(db, ident.person_id, channel,
                                               message["referral"])
                    attributed = True
                except Exception as exc:
                    _log.warning("ad referral capture failed (%s): %s", channel, exc)
            current = _current_referral(message.get("referral"), page_id)
            if redis is not None:
                try:
                    ref_key = _referral_event_key(channel, page_id, sender)
                    cached = await redis.get(ref_key)
                    if cached and not current:
                        current = json.loads(cached)
                    if cached:
                        await redis.delete(ref_key)
                except Exception:
                    _log.info("Current referral event unavailable", exc_info=True)
            if current and isinstance(current, dict):
                raw_meta = {**(raw_meta or {}), "current_referral": current}

            conv = await get_or_create_conversation(db, channel, sender, person_id=ident.person_id)
            # "My name is Peter": their own word on their name (services/names).
            if not media_type and not message.get("is_forwarded") and not (raw_meta or {}).get("kind"):
                from app.services.messaging import _record_self_introduction
                await _record_self_introduction(db, ident.person_id, message.get("text"))

            # A voice note is transcribed in the background (services/
            # voice_notes) — the row carries its outcome from `queued` on.
            row_id = uuid.uuid4()
            row_at = datetime.now(timezone.utc)
            is_voice = bool(media_url and media_type == "audio")
            if message.get("is_forwarded"):
                raw_meta = {**(raw_meta or {}), "forwarded": True}
            if not media_type and isinstance(message.get("text"), str):
                from app.services import reported_contact
                reconsidered = await reported_contact.record(db, ident.person_id, text=message["text"],
                                                            channel=channel, at=row_at, meta=raw_meta,
                                                            conversation_id=conv.id)
                if reconsidered:
                    # Payment may have moved the thread to its WhatsApp person.
                    await db.refresh(ident)
                    await db.refresh(conv)
            db.add(Message(
                id=row_id,
                channel=channel, external_id=sender, wa_id=None,
                person_id=ident.person_id, conversation_id=conv.id,
                direction=MsgDirection.inbound, sender=MsgSender.user,
                text=text, waba_msg_id=mid,
                media_type=media_type, media_url=media_url,
                raw_meta=raw_meta,
                transcript_status="queued" if is_voice else None,
                created_at=row_at,
            ))
            from app.services import inbound_health
            await inbound_health.stamp(redis, channel)          # a customer message arrived
            if is_voice:
                voice_jobs.append((row_id, media_url))
            conv.last_message_at = datetime.now(timezone.utc)
            conv.last_message_preview = (text or f"[{channel} message]")[:100]
            broadcasts.append((str(conv.id), {
                "type": "new_message", "conversationId": str(conv.id),
                "id": str(row_id), "direction": "inbound",
                "created_at": row_at.isoformat(),
                "transcriptStatus": "queued" if is_voice else None,
                "channel": channel, "sender": "user", "text": text,
                "mediaType": media_type, "mediaUrl": media_url,
                "meta": ({k: v for k, v in raw_meta.items() if k != "payload"}
                         if raw_meta else None),
            }))
            # Meta CDN links expire — queue a background download so the row's
            # media_url is swapped to a permanently-served copy (needs the mid to
            # locate the row afterward).
            if media_url and mid:
                media_rehosts.append((mid, media_url, media_type))
            # Hand the agent every turn it can act on — text, a photo, or both
            # (the agent sees images natively; the caption rides along). Other
            # attachment types (video/audio/file) still need text to react to.
            # Only when the conversation is AI-mode (never talk over a human).
            # A sticker's turn text is the sticker ("👍"): the closer gate ends
            # the exchange there — satisfaction needs no reply.
            turn_text = (message.get("text") or "").strip() or (sticker or "")
            turn_media = ({"type": "image", "url": media_url, "caption": turn_text}
                          if media_url and media_type == "image" else None)
            if turn_media is None and media_url and media_type == "audio":
                # A voice note is a turn: its words (transcribed in the
                # background) are resolved on the send path
                # (runtime._run_and_send_meta), so the webhook stays fast.
                turn_media = {"type": "audio", "url": media_url,
                              "message_id": str(row_id)}
            if turn_media is None and media_url and media_type == "video" and settings.video_reading:
                # A video is a turn too (owner, 2026-12-14): a few stills and
                # its sound are read in the background (services/video_notes)
                # and resolved on the send path, like a voice note's words.
                turn_media = {"type": "video", "url": media_url, "message_id": str(row_id)}
                video_jobs.append((row_id, media_url, sender))
            if (turn_text or turn_media) and conv.intercept_mode == InterceptMode.ai:
                replies.append((sender, turn_text, mid, page_id, turn_media, str(row_id)))
            elif turn_text and conv.intercept_mode == InterceptMode.human:
                # Copilot (plan C2/C3): a human holds this thread — draft a
                # suggestion for them and keep the scribe capturing.
                try:
                    from app.services import copilot
                    copilot.schedule_human_held(redis, sender, channel, turn_text)
                except Exception:
                    pass
            captured += 1

    if captured or attributed:
        await db.commit()
    if captured:
        _log.info("meta webhook: captured %d %s message(s) into the inbox", captured, channel)
        if redis is not None:
            for conv_id, ev in broadcasts:
                try:
                    await redis.publish(f"ws:channel:{conv_id}", json.dumps(ev))
                except Exception:
                    pass   # broadcast is best-effort

        # ── Re-host attachments (Meta CDN links expire) ───────────────────────
        # Fires after the rows are committed so each task can locate its message
        # by (channel, mid) and rewrite media_url to a stable served copy.
        if voice_jobs:
            from app.services import voice_notes as _vn
            for row_id, cdn_url in voice_jobs:
                _vn.schedule(row_id, url=cdn_url, redis=redis)
        if video_jobs:
            from app.services import video_notes as _vid
            for row_id, cdn_url, who in video_jobs:
                _vid.schedule(row_id, url=cdn_url, redis=redis, owner=_vid.owner_of(channel, who))
        if media_rehosts:
            from app.services import meta_media
            for mid, cdn_url, mtype in media_rehosts:
                try:
                    meta_media.schedule_media_rehost(channel, mid, cdn_url, mtype)
                except Exception as exc:
                    _log.warning("meta media rehost failed to schedule for %s: %s", mid, exc)

        # ── Neema answers (gated by META_AGENT_REPLY) ─────────────────────────
        # Same Tier-2 agent, same KES hub catalogue; reply goes out via the Graph
        # Send API. Fires after the inbound is persisted; deduped on the Meta mid.
        if settings.meta_agent_reply:
            from app.agent import runtime
            for sender, text, mid, page_id, media, row_id in replies:
                try:
                    await runtime.schedule_meta_reply(redis, channel, sender, text, dedup_id=mid,
                                                      page_id=page_id or None, media=media,
                                                      inbound_id=row_id)
                except Exception as exc:
                    _log.warning("meta agent reply failed to schedule for %s: %s", sender, exc)


# ── Messenger voice calling (the page `calls` + `call_permission_reply` fields) ──
# Shapes: docs/research/META_CALLING_2026-09.md §7a. Call events arrive as
# `entry[].calls[]` (we also read a `changes[]` field "calls", in case Meta
# wraps them like other page fields); the permission reply sits on the entry
# itself in the docs' sample (also read from `messaging[]`, since the prose
# calls it a postback). Deduped on (call id, event) exactly like the WhatsApp
# tap, so a Meta retry never double-rings. With messenger_calling_enabled off
# every event is only logged: nobody is rung.

def _messenger_call_events(entry: dict) -> list[dict]:
    events = [c for c in (entry.get("calls") or []) if isinstance(c, dict)]
    for ch in entry.get("changes") or []:
        if isinstance(ch, dict) and ch.get("field") == "calls":
            v = ch.get("value") or {}
            if isinstance(v, dict):
                events.extend(c for c in (v.get("calls") or ([v] if v.get("event") else []))
                              if isinstance(c, dict))
    return events


def _messenger_permission_replies(entry: dict) -> list[tuple[str, dict]]:
    out: list[tuple[str, dict]] = []
    holders = [entry] + [m for m in (entry.get("messaging") or []) if isinstance(m, dict)]
    for ch in entry.get("changes") or []:
        if isinstance(ch, dict) and ch.get("field") == "call_permission_reply":
            v = ch.get("value") or {}
            if isinstance(v, dict):
                holders.append(v if "call_permission_reply" in v
                               else {"sender": v.get("sender"), "call_permission_reply": v})
    for h in holders:
        reply = h.get("call_permission_reply")
        psid = str((h.get("sender") or {}).get("id") or "")
        if isinstance(reply, dict) and psid:
            out.append((psid, reply))
    return out


def _psid_of(call: dict, page_id: str | None) -> str | None:
    """The customer on a Messenger call event. `from` is documented as the
    caller (PSID) and `to` as the Page; for our own call Meta may swap them,
    so: whichever side is not the Page. `recipient_id` on call_status."""
    for k in ("from", "to", "recipient_id"):
        v = str(call.get(k) or "")
        if v and v != (page_id or "") and v not in _own_page_ids():
            return v
    return None


async def _handle_messenger_calls(payload: dict, redis) -> None:
    if payload.get("object") != "page":
        return
    import json
    from app.services import call_log, messenger_calling
    on = messenger_calling.enabled()
    for entry in payload.get("entry", []) or []:
        if not isinstance(entry, dict):
            continue
        page_id = str(entry.get("id") or (entry.get("recipient") or {}).get("id") or "") or None
        for call in _messenger_call_events(entry):
            _log.warning("Messenger calls webhook (%s): %s", "on" if on else "calling off — logged only",
                         json.dumps(call)[:400])
            if on:
                await _messenger_call_event(redis, call, page_id)
        for psid, reply in _messenger_permission_replies(entry):
            _log.warning("Messenger call_permission_reply from %s: %s", psid, json.dumps(reply)[:200])
            await call_log.note_permission_reply(redis, psid, reply, channel="messenger")


async def _messenger_call_event(redis, call: dict, page_id: str | None) -> None:
    import json
    from app.services import call_log
    from app.routers.whatsapp_webhook import on_terminate
    cid = str(call.get("id") or "")
    event = str(call.get("event") or "").lower()
    if not cid or not event:
        return
    status = str(call.get("call_status") or "").lower()
    session = call.get("session") if isinstance(call.get("session"), dict) else {}
    dedup = event
    if event == "call_status":
        dedup = f"status:{status.upper()}"
    elif event == "media_update":
        dedup = f"media_update:{session.get('version')}"
    from app.routers.whatsapp_webhook import _first_delivery, _release
    dedup_key = f"wa:call:{cid}:{dedup}"
    if not await _first_delivery(redis, dedup_key):
        return
    psid = _psid_of(call, page_id)
    direction = str(call.get("call_direction") or "").lower()
    if page_id and redis is not None:
        try:   # the Page to act as for every later action on this call
            await redis.set(f"wa:call:page:{cid}", page_id, ex=86400)
        except Exception:
            pass

    if event == "connect" and direction == "business_initiated":
        # Our own call: /calls/connect writes the row from Meta's response.
        # Should this webhook beat it, write it now (the route fills the agent).
        if psid and not await call_log.known_call(cid):
            await call_log.upsert_outbound(cid, None, channel="messenger", external_id=psid)
            await call_log.apply_early(redis, cid)
        return

    if event == "connect":
        # A customer is calling. Never ring a call that is already over.
        if await call_log.ended_before_ring(redis, cid) is not None:
            if not await call_log.record_ringing(cid, None, None, channel="messenger", external_id=psid):
                await _release(redis, dedup_key)       # parked end kept for a redelivery
                return
            await call_log.apply_early(redis, cid)
            await call_log.publish_update(redis, cid)
            return
        if await call_log.known_call(cid):
            return
        if redis is not None:
            # Same key as WhatsApp's offer stash. Messenger sends no SDP: the
            # softphone builds the offer (sdp None, offer_required).
            try:
                await redis.set(f"wa:call:offer:{cid}", json.dumps({
                    "from": psid, "to": page_id, "page_id": page_id, "sdp": None,
                    "channel": "messenger", "timestamp": call.get("timestamp"),
                }), ex=300)
            except Exception as exc:
                _log.warning("Messenger call stash failed for %s: %s", cid, exc)
        await call_log.publish(redis, {
            "type": "incoming_call", "call_id": cid, "from": psid, "name": None,
            "at": call.get("timestamp"), "channel": "messenger", "external_id": psid,
        })
        _log.warning("Messenger published incoming_call ring for %s", cid)
        if not await call_log.record_ringing(cid, None, None, channel="messenger", external_id=psid):
            await _release(redis, dedup_key)           # database blip: a redelivery writes it
            return
        await call_log.apply_early(redis, cid)      # a terminate parked meanwhile
        await call_log.publish_update(redis, cid)   # the name, from the person
    elif event == "call_status":
        if status == "ringing":
            if await call_log.status_of(cid) not in call_log.TERMINAL:
                await call_log.publish(redis, {"type": "call_status", "call_id": cid, "status": "ringing"})
        elif status == "accepted":
            moved = await call_log.mark_answered(cid, None, redis)   # announces call_answered
            if moved is None and not await call_log.known_call(cid):
                await call_log.park(redis, "answer", cid)
    elif event == "media_update":
        # New SDP from the customer's side (they picked up our call, muted, …):
        # the softphone applies the highest version.
        reneg = session.get("sdp_renegotiation") or {}
        ev = {"type": "media_update", "call_id": cid, "channel": "messenger",
              "version": session.get("version"),
              "sdp_type": (reneg.get("sdp_type") if isinstance(reneg, dict) else None) or "offer",
              "sdp": reneg.get("sdp") if isinstance(reneg, dict) else reneg}
        if redis is not None:
            try:
                prev = await redis.get(f"wa:call:media:{cid}")
                if prev and int(json.loads(prev).get("version") or 0) > int(ev["version"] or 0):
                    return          # an older SDP that arrived late: never apply it
                await redis.set(f"wa:call:media:{cid}", json.dumps(ev), ex=3600)
            except Exception:
                pass
        await call_log.publish(redis, ev)
    elif event == "terminate":
        if not await on_terminate(redis, cid, call.get("duration"), call.get("status"),
                                  extra={"channel": "messenger"}):
            await _release(redis, dedup_key)       # database blip: a redelivery applies it


# ── Facebook/Instagram comment engagement ────────────────────────────────────
# Comments arrive as `entry[].changes[]` (a different shape from DM `messaging`
# events). On a NEW comment we log it to the inbox (attributed to the source
# post), then fire a public acknowledgement + a private reply that opens a DM.
# Inert unless META_COMMENT_REPLY is on.

def _own_page_ids() -> set[str]:
    return {p.strip() for p in (settings.meta_page_id or "").split(",") if p.strip()}


async def _post_context(post_id: str, redis=None, channel: str = "facebook") -> dict:
    """Source-post context for a comment ({post_id,title,permalink,thumb,…}),
    cached by (channel, post_id) in Redis (posts don't change) so a burst of
    comments on one post costs a single Graph call. The channel is part of the key
    because Facebook and Instagram return different shapes for the same read.
    Empty dict on no post id / fetch failure."""
    if not post_id:
        return {}
    # v2 (2026-09-26): the record now carries the caption whole — an older
    # record is simply left to expire and the post read once more.
    key = f"meta:postctx:v2:{channel}:{post_id}"
    if redis is not None:
        try:
            import json
            cached = await redis.get(key)
            if cached:
                return json.loads(cached)
        except Exception:
            pass
    from app.services.meta_send import fetch_post_context
    ctx = await fetch_post_context(post_id, channel=channel)
    if ctx and redis is not None:
        try:
            import json
            await redis.set(key, json.dumps(ctx), ex=14 * 24 * 3600)
        except Exception:
            pass
    return ctx


def _parse_comment(change: dict) -> dict | None:
    """Normalise a Facebook `feed` or Instagram `comments` change into a comment
    dict, or None if it isn't a new top-level comment we should act on."""
    field = change.get("field")
    value = change.get("value") or {}
    frm = value.get("from") or {}
    if field == "feed":
        if value.get("item") != "comment" or value.get("verb") != "add":
            return None      # ignore likes, edits, removes, posts, shares
        post_id = value.get("post_id") or value.get("parent_id") or ""
        parent = str(value.get("parent_id") or "")
        return {
            "comment_id": value.get("comment_id"),
            "text": (value.get("message") or "").strip(),
            "from_id": str(frm.get("id") or ""),
            "from_name": frm.get("name") or "",
            "profile_pic": author_photo(frm),
            "post_id": post_id,
            # A REPLY inside a thread: the comment it answers (Facebook sends
            # the post id as parent_id for a top-level comment — that is not a
            # parent). The engine reads that comment and our reply to it, so
            # "in Kenya shillings" under "How much is it?" — "$40" is the same
            # item in KES, not whatever this person last discussed elsewhere
            # (owner, 2026-09-23).
            "parent_id": parent if parent and parent != str(post_id) else "",
            # A photo / sticker / GIF comment carries the image here (no words).
            "photo": str(value.get("photo") or "") or None,
            "video": str(value.get("video") or "") or None,
        }
    if field == "comments":  # Instagram — every event is a new comment
        return {
            "comment_id": value.get("id"),
            "text": (value.get("text") or "").strip(),
            "from_id": str(frm.get("id") or ""),
            "from_name": frm.get("username") or "",
            "post_id": (value.get("media") or {}).get("id") or "",
            "parent_id": str(value.get("parent_id") or ""),
        }
    return None


async def _capture_comment_events(db: AsyncSession, channel: str, payload: dict, redis=None) -> None:
    """Log each new comment to the inbox (attributed to its source post) and
    schedule the public + private replies. Deduped on the comment id; skips our
    own Page's comments so Neema never answers itself. Inert unless enabled."""
    if not settings.meta_comment_reply:
        return
    from datetime import datetime, timezone
    from app.services.identity import resolve_or_create_person
    from app.services.channel import get_or_create_conversation
    from app.models.message import Message, MsgDirection, MsgSender

    # Comments get their OWN channel, distinct from DMs: a Facebook Page comment
    # is "facebook" (vs Messenger DMs = "messenger"); Instagram comments stay
    # "instagram". This keeps page-comment conversations on their own inbox tab.
    comment_channel = "instagram" if channel == "instagram" else "facebook"

    own = _own_page_ids()
    engage: list[dict] = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []) or []:
            c = _parse_comment(change)
            if not c or not c.get("comment_id") or not c.get("from_id"):
                continue
            c["page_id"] = str(entry.get("id") or "") or None   # owning page → right token
            # A reply inside a thread arrives with the Page's own name tagged in
            # front of it. Taken off HERE, before it is stored: the engine
            # already read the comment without it, but the stored row is what
            # the next turn reads back as the thread, and "Bethany House
            # Pentecostal Holiness Church" came back as the church's name
            # (giveaway run 43586975548, 2026-11-14).
            if c.get("parent_id") and c.get("text"):
                try:
                    from app.agent.runtime import _strip_page_tag
                    c["text"] = _strip_page_tag(c["text"], str(c["parent_id"]))
                except Exception:
                    pass
            if c["from_id"] in own:            # our own comment/reply — never self-answer
                continue
            if redis is not None:              # dedup on the comment id (fast path)
                try:
                    ok = await redis.set(f"meta:comment:{c['comment_id']}", "1",
                                         nx=True, ex=7 * 24 * 3600)
                    if not ok:
                        continue
                except Exception:
                    pass
            # Durable idempotency (verification 1.6, 2026-11-06): the redis mark
            # is best-effort, and a 502 from the DM capture above makes Meta
            # redeliver the whole payload, comments included. The comment's own
            # row carries its id (waba_msg_id), as a DM's does — so with redis
            # down the same comment is still never answered twice.
            from sqlalchemy import select as _select
            dup = (await db.execute(
                _select(Message.id).where(Message.channel == comment_channel,
                                          Message.waba_msg_id == c["comment_id"]).limit(1)
            )).scalar_one_or_none()
            if dup is not None:
                continue

            # Resolve WHAT this comment is replying to. A bare comment ("how much?"
            # / "where are you?") is meaningless without the post it sits under, so
            # we pull the source-post context and carry it on the message + into the
            # AI reply. Cached per post_id; best-effort (empty context → no card).
            ctx = await _post_context(c["post_id"], redis=redis, channel=comment_channel)
            # Is this comment arriving DURING a live broadcast? A live viewer is
            # greeting the room, and the "post" shows many products over an hour
            # rather than one — so the engage path must not price a product
            # guessed from a video frame, nor record one as the post's identity.
            #
            # Facebook only, and NOT by oversight: live_video_ids() reads the
            # Facebook Page's `live_videos` edge, while an Instagram comment's
            # post_id is an IG media id that can never appear in it. Instagram
            # would need its own source — IG Live comments arrive on the
            # `live_comments` webhook field, which we do not subscribe to, so
            # today they never reach this path at all.
            if comment_channel == "facebook":
                try:
                    from app.services.meta_send import live_video_ids, post_is_live
                    ctx = dict(ctx or {})
                    ctx["is_live"] = post_is_live(c["post_id"], await live_video_ids(redis))
                except Exception:
                    _log.warning("live check failed for %s — treating as a normal post",
                                 c.get("post_id"), exc_info=True)
            if c.get("page_id"):
                ctx = {**(ctx or {}), "page_id": c["page_id"]}
            c["post_context"] = ctx           # rides into the engage → AI reply path

            ident = await resolve_or_create_person(
                db, comment_channel, c["from_id"], source=f"{comment_channel}_comment",
                confidence="deterministic",
                display_name=(c["from_name"] or None),   # FB comments carry the name for free
                raw_profile={"source_post": c["post_id"], "comment": c["text"],
                             "name": c["from_name"],
                             **({"profile_pic": c["profile_pic"]} if c.get("profile_pic") else {}),
                             **({"page_id": c["page_id"]} if c.get("page_id") else {})},
            )
            conv = await get_or_create_conversation(db, comment_channel, c["from_id"],
                                                    person_id=ident.person_id)
            # Store the raw comment text (no "[comment]" prefix — the inbox now
            # shows a proper "commented on your post" context card instead) plus
            # the source-post context for that card.
            # A comment with no words (a photo, sticker or GIF comment) used to
            # land EMPTY — "Message can't be displayed" on the dashboard. The
            # stored line says what it was; the engage path keeps c["text"].
            stored_text = c["text"] or (
                "📷 Commented with a photo or sticker" if c.get("photo")
                else "🎥 Commented with a video" if c.get("video")
                else "💬 Commented without words (a sticker or GIF)")
            c_meta = None if c["text"] else {
                "v": 1, "type": "comment", "kind": "comment_media",
                **({"photo": c["photo"]} if c.get("photo") else {}),
                **({"video": c["video"]} if c.get("video") else {})}
            # WHO OWES THIS COMMENT A REPLY is written on it, in this same
            # commit (services/comment_ledger): the reply is scheduled in
            # memory below, and a restart in between must not leave a comment
            # nobody will ever answer or recover.
            from app.services import comment_ledger
            c_meta = {**(c_meta or {"v": 1}), comment_ledger.KEY: comment_ledger.opening(
                own, c.get("page_id"), c.get("parent_id"), c.get("post_id"))}
            db.add(Message(
                channel=comment_channel, external_id=c["from_id"], wa_id=None,
                person_id=ident.person_id, conversation_id=conv.id,
                direction=MsgDirection.inbound, sender=MsgSender.user,
                text=stored_text, raw_meta=c_meta,
                waba_msg_id=c["comment_id"],   # the comment id, so a reply can target it
                comment_context=(ctx or None),
            ))
            from app.services import inbound_health
            await inbound_health.stamp(redis, "comment")        # a customer comment arrived
            conv.last_message_at = datetime.now(timezone.utc)
            conv.last_message_preview = ("💬 " + (c["text"] or "Commented on your post"))[:100]
            engage.append(c)

    if engage:
        await db.commit()
        _log.info("meta webhook: captured %d %s comment(s)", len(engage), comment_channel)
        from app.agent import runtime
        for c in engage:
            try:
                runtime.schedule_comment_engage(redis, comment_channel, c, own)
            except Exception as exc:
                _log.warning("comment engage failed to schedule for %s: %s",
                             c.get("comment_id"), exc)


# ── Data deletion callback (Meta Platform Terms 3(d)(i)) ─────────────────────
# A user asks Meta to delete their data; Meta signs a request and POSTs it here.
# We purge that person's Meta trace immediately and hand back a status URL plus
# a confirmation code, which is the contract Meta expects. Without this callback
# Meta falls back to emailing a human — which is how we found out we lacked one.

# Meta offers two ways to satisfy its deletion requirement: an instructions URL
# (a page a human reads) or a callback URL (a signed POST we act on). We serve
# the callback below — and answer a GET on the SAME path with a redirect to the
# canonical policy page on the storefront, so the URL is browser-valid whichever
# field it is pasted into, without a second copy of the policy text to drift.
DELETION_POLICY_PATH = "/policies/data-deletion"


def deletion_policy_url() -> str:
    return (settings.storefront_url or "https://bethanyhouse.co.ke").rstrip("/") + DELETION_POLICY_PATH


@router.get("/data-deletion")
async def data_deletion_instructions():
    """Public: send a human to the published deletion policy."""
    return RedirectResponse(deletion_policy_url(), status_code=307)


@router.post("/data-deletion")
async def data_deletion(signed_request: str = Form(...),
                        db: AsyncSession = Depends(get_db)):
    """Verify, purge, receipt. Returns {url, confirmation_code}."""
    from app.services import meta_deletion as md
    try:
        payload = md.parse_signed_request(signed_request)
    except md.InvalidSignedRequest as exc:
        _log.warning("data deletion request rejected: %s", exc)
        return Response(status_code=400)
    user_id = str(payload.get("user_id") or "").strip()
    if not user_id:
        _log.warning("data deletion request carried no user_id")
        return Response(status_code=400)

    code = md.new_confirmation_code()
    try:
        counts = await md.purge_meta_user(db, user_id, dry_run=False)
        await md.write_receipt(db, code, user_id, counts)
        await db.commit()
    except Exception:
        await db.rollback()
        _log.exception("data deletion purge failed for %s", md.subject_hash(user_id))
        # Meta retries on a 5xx — better a retry than a false confirmation that
        # the data is gone.
        return Response(status_code=500)
    _log.info("data deletion completed %s (%s)", code, md.subject_hash(user_id))
    return {"url": md.status_url(code), "confirmation_code": code}


@router.get("/data-deletion/status")
async def data_deletion_status(code: str = "", db: AsyncSession = Depends(get_db)):
    """The page Meta links the customer to. Says what happened, names nobody."""
    from app.services import meta_deletion as md
    receipt = await md.read_receipt(db, code)
    if receipt is None:
        return HTMLResponse(status_code=404, content=(
            "<h3>Deletion request not found</h3><p>We have no record of this "
            "confirmation code. Please contact Bethany House if you believe "
            "this is an error.</p>"))
    removed = receipt.get("removed") or {}
    return HTMLResponse(
        "<h3>Your data has been deleted</h3>"
        f"<p>Request <code>{code}</code> was completed on "
        f"{(receipt.get('completed_at') or '')[:19].replace('T', ' ')} UTC.</p>"
        f"<p>Removed: {removed.get('messages', 0)} messages, "
        f"{removed.get('conversations', 0)} conversation(s), "
        f"{removed.get('identities', 0)} profile record(s).</p>"
        "<p>Orders and payment records required for tax and accounting are kept "
        "without any link to your identity.</p>")

"""Website storefront → Neema. One brain everywhere.

The storefront server POSTs a visitor's message here (server-to-server, authed by
a shared X-Storefront-Key) and gets Neema's reply back synchronously — the same
agent, catalogue, pricing and memory the WhatsApp/Messenger channels use. Unlike
those async webhook channels, web chat is request→reply: we persist the turn,
run the agent, and return the text in the HTTP response.

Continuity: the storefront sends a stable `session_id`; we derive a namespaced
wa_id (`web_<hash>`) so each visitor's conversation threads across messages and
shows up in the dashboard inbox (where an agent can take over). If the visitor
gives a name/phone, we capture it on their profile.
"""
import hashlib
import hmac
import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.database import get_db
from app.models.conversation import Conversation, InterceptMode
from app.models.message import Message, MsgDirection, MsgSender
from app.models.user import User
from app.services import web_handoff

router = APIRouter()
_log = logging.getLogger("neema.web")


def verify_storefront_key(x_storefront_key: str = Header(...)):
    """Every storefront → API call must carry the shared secret. Constant-time
    compare; 503 if the key isn't configured (endpoint disabled until it is)."""
    expected = settings.storefront_key
    if not expected:
        raise HTTPException(status_code=503, detail="Web chat is not configured (STOREFRONT_KEY unset).")
    if not hmac.compare_digest(x_storefront_key or "", expected):
        raise HTTPException(status_code=401, detail="Invalid storefront key.")


class WebChatIn(BaseModel):
    session_id: str            # stable per-visitor id from the storefront
    message: str
    name: str | None = None    # optional — enrich the profile / inbox display
    phone: str | None = None   # optional — captured for follow-up / linking
    # Handoff token from a Neema link the visitor clicked (…/product/<slug>?ref=X).
    # It identifies WHO they are on the channel they came from (Facebook comment,
    # Messenger, WhatsApp), so the website visit joins the SAME person — one
    # customer across every platform, with their cart and history intact.
    ref: str | None = None
    # Visitor's public IP, forwarded by the storefront server (owner rule: on
    # the website, LOCATION COMES FROM THE IP — never from asking). Resolved to
    # a country once, cached, and stamped on the profile so a Nairobi visitor
    # is quoted KES from the first message.
    visitor_ip: str | None = None


async def _adopt_person_from_ref(db: AsyncSession, redis, user: User, ref: str) -> bool:
    """Bind this web visitor to the person behind a Neema handoff link.

    A `?ref=` on a product link we posted (a Facebook comment, a DM, a WhatsApp
    handover) resolves to {channel, external_id, items} in redis. We look up the
    person who owns that channel identity and stamp it on the web visitor's User —
    so the website is not a stranger: it is the SAME customer, with their history,
    and their cart (which now lives on the person) travels with them.

    Best-effort and idempotent: an unknown/expired ref simply leaves them
    anonymous. Returns True when the visitor was linked."""
    if not ref or redis is None or user.person_id is not None:
        return False
    try:
        raw = await redis.get(f"waref:{ref.strip().upper()}")
        if not raw:
            return False
        import json
        data = json.loads(raw)
        channel, ext = data.get("channel"), data.get("external_id")
        if not channel or not ext:
            return False
        from app.models.person import Identity
        ident = (await db.execute(select(Identity).where(
            Identity.channel == channel,
            Identity.external_id == str(ext)))).scalar_one_or_none()
        if ident is None or ident.person_id is None:
            return False
        user.person_id = ident.person_id
        _log.info("web visitor %s linked to person %s via ref %s",
                  user.wa_id, ident.person_id, ref)
        return True
    except Exception as exc:
        _log.warning("web ref adopt failed for %s: %s", ref, exc)
        return False


async def _country_from_ip(redis, ip: str | None) -> tuple[str, str] | None:
    """Best-effort (ISO2, name) for a visitor IP — cached 30 days, 3s budget,
    and never allowed to fail the chat turn. Private/localhost IPs resolve to
    nothing rather than to the datacenter's country."""
    ip = (ip or "").strip()
    if not ip or ip in ("127.0.0.1", "::1") or ip.startswith(("10.", "192.168.", "172.")):
        return None
    cache_key = f"ipgeo:{ip}"
    if redis is not None:
        try:
            hit = await redis.get(cache_key)
            if hit:
                iso, _, name = hit.partition("|")
                return (iso, name) if iso else None
        except Exception:
            pass
    try:
        import httpx
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.get(f"https://ipapi.co/{ip}/json/",
                                    headers={"User-Agent": "neema-geo/1.0"})
            if resp.status_code != 200:
                return None
            d = resp.json()
            iso = (d.get("country_code") or "").strip().upper()
            name = (d.get("country_name") or iso).strip()
    except Exception:
        return None
    if redis is not None:
        try:
            # Cache misses too (empty iso) so a bad IP doesn't re-query hourly.
            await redis.setex(cache_key, 30 * 24 * 3600, f"{iso}|{name}")
        except Exception:
            pass
    return (iso, name) if iso else None


def _web_wa_id(session_id: str) -> str:
    """Namespaced conversation key for a web visitor. Deterministic (same session
    → same key), bounded to fit wa_id VARCHAR(30), and non-numeric so it never
    collides with a phone (WhatsApp) or Meta PSID."""
    return "web_" + hashlib.sha1(session_id.encode("utf-8")).hexdigest()[:20]


class HandoffIn(BaseModel):
    session_id: str = Field(max_length=80)
    phone: str = Field(max_length=40)
    enquiry: str = Field(min_length=1, max_length=2000)
    cart_code: str | None = Field(default=None, max_length=11)
    renew: bool = False
    short_code: bool = False


@router.post("/handoff", dependencies=[Depends(verify_storefront_key)])
async def prepare_handoff(body: HandoffIn, response: Response, db: AsyncSession = Depends(get_db)):
    if not settings.web_handoff_enabled:
        raise HTTPException(status_code=404, detail="Website handoff is unavailable.")
    if not web_handoff.scoped_session(body.session_id):
        raise HTTPException(status_code=422, detail="A website session is required.")
    phone = web_handoff.expected_phone(body.phone)
    enquiry, _ = web_handoff.strip_proofs(body.enquiry)
    if not phone or not enquiry:
        raise HTTPException(status_code=422, detail="Enter your WhatsApp number with the country code.")
    wa_id = _web_wa_id(body.session_id)
    await web_handoff.lock_browser(db, wa_id)
    conv = (await db.execute(select(Conversation).where(Conversation.wa_id == wa_id))).scalar_one_or_none()
    if conv is None:
        # A fallback storefront reply may have bypassed the chat API. Save
        # the enquiry here, so a handoff can never point at an empty chat.
        user = (await db.execute(select(User).where(User.wa_id == wa_id))).scalar_one_or_none()
        if user is None:
            db.add(User(wa_id=wa_id))
        conv = Conversation(wa_id=wa_id, last_message_at=web_handoff.utc_now(),
                            last_message_preview=enquiry[:100])
        db.add(conv)
        await db.flush()
    result = await web_handoff.prepare(
        db, conv.id, phone, enquiry, body.cart_code, renew=body.renew, short_code=body.short_code,
    )
    if result["status"] == "pending":
        recent = (await db.execute(select(Message.text).where(
            Message.conversation_id == conv.id, Message.direction == MsgDirection.inbound,
        ).order_by(Message.created_at.desc()).limit(1))).scalar_one_or_none()
        if enquiry != recent:
            db.add(Message(wa_id=wa_id, conversation_id=conv.id, direction=MsgDirection.inbound,
                           sender=MsgSender.user, text=enquiry))
            conv.last_message_at = web_handoff.utc_now()
            conv.last_message_preview = enquiry[:100]
    await db.commit()
    response.headers["Cache-Control"] = "no-store"
    return result


@router.post("/chat", dependencies=[Depends(verify_storefront_key)])
async def web_chat(body: WebChatIn, request: Request, db: AsyncSession = Depends(get_db)):
    text = (body.message or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="message is required")
    if len(text) > 4000:
        text = text[:4000]
    sid = (body.session_id or "").strip()
    if not sid:
        raise HTTPException(status_code=400, detail="session_id is required")

    wa_id = _web_wa_id(sid)
    redis = getattr(request.app.state, "redis", None)
    scoped = web_handoff.scoped_session(sid)
    if scoped:
        await web_handoff.lock_browser(db, wa_id)

    # Ensure a profile (for name + cross-conversation memory).
    u = (await db.execute(select(User).where(User.wa_id == wa_id))).scalar_one_or_none()
    if u is None:
        u = User(wa_id=wa_id, phone=(body.phone or None), name=(body.name or None))
        db.add(u)
        await db.flush()
    else:
        if body.name and not u.name:
            u.name = body.name
        if body.phone and not u.phone:
            u.phone = body.phone

    # Came in from a Neema link (Facebook comment / DM / WhatsApp)? Join them to
    # that same person, so the website isn't a new stranger — one customer, one
    # cart, one history across every platform.
    if body.ref and not scoped:
        await _adopt_person_from_ref(db, redis, u, body.ref)

    # Where they are, from the IP the storefront forwarded — so the first quote
    # is already in their money and nobody is ever asked "are you in Kenya?".
    if body.visitor_ip and not u.country_iso:
        geo = await _country_from_ip(redis, body.visitor_ip)
        if geo:
            u.country_iso, u.country = geo[0], geo[1]
            _log.info("web visitor %s geolocated to %s via IP", wa_id, geo[0])
            # On the person (when the visitor is already a known customer, via
            # a Neema link) as a PROBABLE reading from the connection, with its
            # source; a stated town or an operator's edit outranks it.
            if getattr(u, "person_id", None) is not None:
                from app.models.person import Person as _Person
                from app.services import geography as _geo
                await _geo.place(db, await db.get(_Person, u.person_id),
                                 [("probable_country", geo[0],
                                   {"by": "ip", "confidence": "probable"})])

    # Ensure a conversation + persist the inbound turn (so history + the inbox see it).
    conv = (await db.execute(
        select(Conversation).where(Conversation.wa_id == wa_id)
    )).scalar_one_or_none()
    if conv is None:
        conv = Conversation(wa_id=wa_id, person_id=u.person_id)
        db.add(conv)
        await db.flush()
    elif conv.person_id is None and u.person_id is not None:
        conv.person_id = u.person_id          # linked later (e.g. by a ref click)
    db.add(Message(wa_id=wa_id, conversation_id=conv.id, person_id=u.person_id,
                   direction=MsgDirection.inbound, sender=MsgSender.user, text=text))
    conv.last_message_at = datetime.now(timezone.utc)
    conv.last_message_preview = text[:100]
    # Only an explicit human takeover (or pause) holds the AI back; anything else
    # (incl. a just-created conversation whose default isn't flushed yet) is AI-active.
    intercepted = conv.intercept_mode in (InterceptMode.human, InterceptMode.paused)
    await db.commit()

    try:
        from app.services.redis import broadcast
        await broadcast(redis, str(conv.id), {
            "type": "message", "conversationId": str(conv.id),
            "waId": wa_id, "direction": "inbound", "text": text,
        })
    except Exception:
        pass

    # If a human agent has taken over (or paused) this chat, don't let the AI talk
    # over them — hold the visitor while the operator replies in the dashboard.
    if intercepted:
        return {"reply": "Thanks — one of our team will reply here shortly.",
                "session_id": sid, "handled_by": "human"}

    # "Stop messaging me" is recorded and acknowledged once, never argued with
    # (W1, 2026-11-06 — the web door had no opt-out check).
    from app.services import intent as _intent
    if _intent.is_opt_out(text):
        ack = ""
        try:
            already = await _intent.opted_out(db, redis, conv)
            await _intent.record_opt_out(db, redis, conv, text, channel="whatsapp", key=wa_id)
            await db.commit()
            ack = "" if already else _intent.acknowledgement(text)
        except Exception:
            _log.exception("web opt-out could not be recorded for %s", wa_id)
            ack = _intent.acknowledgement(text)
        if ack:
            db.add(Message(wa_id=wa_id, conversation_id=conv.id, person_id=conv.person_id,
                           direction=MsgDirection.outbound, sender=MsgSender.ai, text=ack))
            await db.commit()
        return {"reply": ack, "session_id": sid, "handled_by": "ai"}

    from app.agent.runtime import run_turn, build_llm, route_model, _hold_line, _still_ai
    try:
        facts = {}
        reply = await run_turn(db, redis, wa_id, text, build_llm(model=route_model(text), purpose="web"),
                               turn_facts=facts)
        from app.agent.voice import strip_markdown as _plain      # plain text here too (audit H14)
        reply = _plain(reply)
        # A colleague who took the chat while the turn composed is not talked
        # over (the async channels re-check before sending; this one returns
        # the reply in the response, so it re-checks here — W1, verification 1).
        if await _still_ai("whatsapp", wa_id) is False:
            return {"reply": "Thanks — one of our team will reply here shortly.",
                    "session_id": sid, "handled_by": "human"}
        # An empty reply is the verifier holding a reply to an acknowledgement
        # (owner, 2026-09-25): on the website that is a folded-hands, never an
        # empty bubble.
        if not (reply or "").strip():
            reply = "🙏"
        else:
            from app.services import name_confirmation, new_year_greeting
            reply = await new_year_greeting.decorate("whatsapp", wa_id, text, reply, facts)
            reply = await name_confirmation.decorate("whatsapp", wa_id, text, reply, facts)
    except Exception:
        _log.exception("web chat turn failed for %s", wa_id)
        # Same posture as every other channel (see runtime._send_hold_line): a
        # warm hold line as the reply AND a dashboard flag so a human actually
        # follows up — never an apology that asks the visitor to retry into the
        # void. The flag files at most once per 2h per visitor.
        reply = _hold_line("web")
        try:
            flag = True
            if redis is not None:
                flag = bool(await redis.set(f"agent:holdline:web:{wa_id}", "1",
                                            nx=True, ex=7200))
            if flag:
                from app.models.intercept import Intercept, InterceptAction
                db.add(Intercept(conversation_id=conv.id, action=InterceptAction.flag,
                                 note="Neema's reply FAILED here (website chat) — she "
                                      "sent a short hold message; please review and "
                                      "answer."))
                await db.commit()
        except Exception:
            _log.warning("web chat: hold flag failed for %s", wa_id)

    # Persist + broadcast the reply (same path the WhatsApp agent uses).
    try:
        from app.services.messaging import save_outbound_message
        await save_outbound_message(db, redis, wa_id, reply)
    except Exception:
        _log.warning("web chat: saving outbound failed for %s", wa_id)

    return {"reply": reply, "session_id": sid, "handled_by": "ai"}

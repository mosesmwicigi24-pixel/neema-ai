"""Proof of a website-to-WhatsApp handoff. A code alone proves nothing."""

import asyncio
import hashlib
import hmac
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import func, select

from app.core.config import settings
from app.core.hub_client import _api_headers
from app.core.phone import to_e164
from app.database import AsyncSessionLocal
from app.models.web_handoff import WebHandoff

_log = logging.getLogger("neema.web_handoff")
_SESSION = re.compile(r"^bhw1-[0-9a-f]{64}$")
# Reserve this marker. Redact even malformed or expired tokens before persistence.
_MARKER = re.compile(r"(?<!\w)BHWEB-[A-Za-z0-9._-]+", re.IGNORECASE)
_PROOF = re.compile(r"BHWEB-([a-f0-9]{32})\.([a-f0-9]{64})", re.ASCII)
_VALID_PHONE = re.compile(r"^\+?[0-9 ()-]{7,30}$", re.ASCII)
_CART = re.compile(r"^BH-[0-9A-HJKMNP-TV-Z]{8}$", re.ASCII)
_TTL = timedelta(minutes=30)
_CONTEXT_AGE = timedelta(days=1)


def utc_now():
    return datetime.now(timezone.utc)


def scoped_session(session_id: str) -> bool:
    return _SESSION.fullmatch(session_id) is not None


async def lock_browser(db, wa_id):
    # Chat and prepare can both be the browser's first request.
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(wa_id, 0))))


def expected_phone(value: str) -> str | None:
    value = value.strip()
    return to_e164(value) if _VALID_PHONE.fullmatch(value) else None


def strip_proofs(text: str) -> tuple[str, str | None]:
    matches = _MARKER.findall(text)
    if not matches:
        return text, None
    unique = set(matches)
    proof = matches[0] if len(unique) == 1 and _PROOF.fullmatch(matches[0]) else None
    clean = _MARKER.sub("", text)
    # Don't let the normal cart lookup act on a reference carried inside a
    # failed handoff. Redemption can restore only the cart saved on the row.
    clean = re.sub(r"(?im)^Cart BH-[A-Z0-9]{8}\.?[ \t]*$", "", clean)
    return clean.strip(), proof


def _proof(row: WebHandoff) -> str:
    payload = f"web-handoff:v1:{row.id.hex}:{row.nonce.hex}:{row.expected_phone}"
    mac = hmac.new(settings.storefront_key.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return f"BHWEB-{row.id.hex}.{mac}"


async def prepare(db, source_id, phone: str, enquiry: str, cart_code: str | None, *, renew: bool):
    """Caller holds the browser lock. Only an unverified handoff may be edited."""
    row = (await db.execute(select(WebHandoff).where(WebHandoff.source_id == source_id)
                            .order_by(WebHandoff.created_at.desc()).limit(1)
                            .with_for_update())).scalar_one_or_none()
    if row and row.verified_at is not None and row.expected_phone == phone and row.enquiry == enquiry:
        return {"reference": row.reference, "status": "linked"}
    now = utc_now()
    if row is None or row.verified_at is not None:
        row = WebHandoff(
            id=uuid.uuid4(), source_id=source_id, reference=f"ENQ-{uuid.uuid4().hex[:16].upper()}",
            expected_phone=phone, enquiry=enquiry, created_at=now,
        )
        db.add(row)
    if renew or row.expected_phone != phone or row.expires_at is None or row.expires_at <= now:
        row.nonce = uuid.uuid4()
        row.expires_at = now + _TTL
    row.expected_phone = phone
    row.enquiry = enquiry
    row.cart_code = cart_code if cart_code and _CART.fullmatch(cart_code) else None
    await db.flush()
    return {"reference": row.reference, "status": "pending", "proof": _proof(row),
            "expires_at": row.expires_at.isoformat()}


async def redeem(db, proof: str, wa_id: str, message_id: str) -> WebHandoff | None:
    """Only called by native, signed WhatsApp text ingestion. Caller commits."""
    match = _PROOF.fullmatch(proof)
    if not match or not settings.storefront_key:
        return None
    row = (await db.execute(select(WebHandoff).where(WebHandoff.id == uuid.UUID(hex=match[1]))
                            .with_for_update())).scalar_one_or_none()
    if row is None or row.nonce is None or not hmac.compare_digest(_proof(row), proof):
        return None
    canonical = to_e164(wa_id, proven=True)
    if not canonical or not hmac.compare_digest(canonical, row.expected_phone):
        return None
    if row.verified_at is not None:
        return row if row.verified_wa_id == wa_id and row.verified_message_id == message_id else None
    now = utc_now()
    if row.expires_at is None or row.expires_at <= now:
        return None
    row.verified_at = now
    row.verified_wa_id = wa_id
    row.verified_message_id = message_id
    row.hub_due_at = now
    return row


async def linked_enquiries(db, wa_id, *, recent_only=False, limit=12):
    query = select(WebHandoff).where(WebHandoff.verified_wa_id == wa_id,
                                    WebHandoff.verified_at.is_not(None))
    if recent_only:
        query = query.where(WebHandoff.verified_at >= utc_now() - _CONTEXT_AGE)
    return (await db.execute(query.order_by(WebHandoff.verified_at.desc()).limit(limit))).scalars().all()


async def _resolve_hub_customer(row, client):
    # This Hub lookup applies the exact, country-aware phone match and
    # returns every visible match. A shared number must not pick a winner.
    response = await client.get(
        settings.hub_api_url.rstrip("/") + "/api/v1/admin/orders/by-phone",
        headers=_api_headers(),
        params={"phone": row.expected_phone},
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("customers"), list):
        raise ValueError("Unexpected Hub customer lookup response")
    customers = payload["customers"]
    ids = {c["id"] for c in customers if isinstance(c, dict) and type(c.get("id")) is int and c["id"] > 0}
    if customers and len(ids) != len(customers):
        raise ValueError("Unexpected Hub customer lookup rows")
    if len(ids) == 1:
        row.hub_customer_id = ids.pop()
        row.hub_identity_status = "matched"
    else:
        row.hub_identity_status = "ambiguous" if ids else "no_match"


async def sync_one(db, client) -> bool:
    """Send one verified lead. Hub deduplicates on the durable enquiry ref."""
    now = utc_now()
    row = (await db.execute(select(WebHandoff).where(
        WebHandoff.hub_due_at <= now,
        WebHandoff.verified_at.is_not(None),
    ).order_by(WebHandoff.hub_due_at).limit(1).with_for_update(skip_locked=True)
    )).scalar_one_or_none()
    if row is None:
        return False

    # Hub only receives the verified phone and references. The conversation
    # and the customer's free text stay in Neema.
    refs = f"Website enquiry {row.reference}"
    if row.cart_code:
        refs += f" · Saved cart {row.cart_code}"
    row.hub_attempts += 1
    try:
        if row.hub_lead_id is None:
            response = await client.post(
                settings.hub_api_url.rstrip("/") + "/api/v1/storefront/leads",
                headers={"X-Storefront-Key": settings.hub_storefront_key} if settings.hub_storefront_key else {},
                json={"client_request_id": row.reference, "intent": "other",
                      "customer": {"phone": row.expected_phone}, "message": refs},
            )
            response.raise_for_status()
            lead = response.json()["lead"]["id"]
            if type(lead) is not int or lead <= 0:
                raise ValueError("Invalid Hub lead ID")
            row.hub_lead_id = lead
        if settings.hub_api_token:
            await _resolve_hub_customer(row, client)
    except (httpx.HTTPError, ValueError, TypeError, KeyError):
        row.hub_due_at = now + timedelta(seconds=min(60 * 2 ** min(row.hub_attempts - 1, 9), 21600))
        _log.warning("Hub enquiry sync will retry (attempt %s)", row.hub_attempts)
    else:
        row.hub_due_at = None
        # A new enquiry may convert or a shared number may get resolved later.
        if row.hub_identity_status != "matched" and now - row.verified_at < timedelta(days=30):
            row.hub_due_at = now + timedelta(days=1)
    await db.commit()
    return True


async def hub_sync_loop():
    async with httpx.AsyncClient(timeout=6.0) as client:
        while True:
            if settings.web_handoff_enabled and settings.hub_api_url:
                try:
                    for _ in range(8):
                        async with AsyncSessionLocal() as db:
                            if not await sync_one(db, client):
                                break
                except Exception:
                    _log.warning("Hub enquiry queue is unavailable; will retry")
            await asyncio.sleep(45)

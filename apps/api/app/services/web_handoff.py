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
from sqlalchemy.exc import IntegrityError

from app.core.config import settings
from app.core.hub_client import _api_headers
from app.core.phone import to_e164
from app.database import AsyncSessionLocal
from app.models.web_handoff import WebHandoff

_log = logging.getLogger("neema.web_handoff")
_SESSION = re.compile(r"^bhw1-[0-9a-f]{64}$")
# Reserve this marker. Redact even malformed or expired tokens before persistence.
_MARKER = re.compile(r"(?<!\w)(?:BHWEB-[A-Za-z0-9._-]+|EQ-[A-Za-z0-9-]+)", re.IGNORECASE)
_PROOF = re.compile(r"BHWEB-([a-f0-9]{32})\.([a-f0-9]{64})", re.ASCII)
_SHORT_PROOF = re.compile(r"EQ-[0-9A-HJKMNP-TV-Z]{4}(?:-[0-9A-HJKMNP-TV-Z]{4}){2}", re.ASCII | re.I)
_SHORT_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_SHORT_ATTEMPTS = 4
_SHORT_DIGEST_CONSTRAINT = "uq_web_handoffs_short_proof_digest"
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
    unique = {m.upper() if _SHORT_PROOF.fullmatch(m) else m for m in matches}
    proof = next(iter(unique)) if len(unique) == 1 else None
    if proof and not (_PROOF.fullmatch(proof) or _SHORT_PROOF.fullmatch(proof)):
        proof = None
    clean = _MARKER.sub("", text)
    # Don't let the normal cart lookup act on a reference carried inside a
    # failed handoff. Redemption can restore only the cart saved on the row.
    clean = re.sub(r"(?im)^Cart BH-[A-Z0-9]{8}\.?[ \t]*$", "", clean)
    return clean.strip(), proof


def _proof(row: WebHandoff) -> str:
    payload = f"web-handoff:v1:{row.id.hex}:{row.nonce.hex}:{row.expected_phone}"
    mac = hmac.new(settings.storefront_key.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return f"BHWEB-{row.id.hex}.{mac}"


def _short_proof(row: WebHandoff, attempt: int) -> str:
    payload = f"web-handoff:v2:{row.id.hex}:{row.nonce.hex}:{row.expected_phone}:{attempt}"
    mac = hmac.digest(settings.storefront_key.encode(), payload.encode(), "sha256")
    value = int.from_bytes(mac[:8], "big") >> 4
    code = "".join(_SHORT_ALPHABET[(value >> shift) & 31] for shift in range(55, -1, -5))
    return f"EQ-{code[:4]}-{code[4:8]}-{code[8:]}"


def _short_digest(proof: str) -> str:
    payload = f"web-handoff:lookup:{proof}"
    return hmac.new(settings.storefront_key.encode(), payload.encode(), hashlib.sha256).hexdigest()


async def _issue_short_proof(db, row: WebHandoff) -> str:
    candidates = [_short_proof(row, attempt) for attempt in range(_SHORT_ATTEMPTS)]
    choices = [(code, _short_digest(code)) for code in candidates]
    for code, digest in choices:
        if row.short_proof_digest == digest:
            return code

    # Preserve any already-issued long proof if a short code collides.
    # PostgreSQL arbitrates concurrent allocations, and a savepoint limits
    # a collision rollback to the digest, leaving the enquiry in place.
    for code, digest in choices:
        try:
            async with db.begin_nested():
                row.short_proof_digest = digest
                await db.flush()
            return code
        except IntegrityError as exc:
            cause = getattr(exc.orig, "__cause__", None)
            if getattr(cause, "constraint_name", None) != _SHORT_DIGEST_CONSTRAINT:
                raise
            await db.refresh(row)
    raise RuntimeError("Could not allocate a unique WhatsApp enquiry code")


async def prepare(db, source_id, phone: str, enquiry: str, cart_code: str | None, *,
                  renew: bool, short_code: bool = False):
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
        row.short_proof_digest = None
        row.expires_at = now + _TTL
    row.expected_phone = phone
    row.enquiry = enquiry
    row.cart_code = cart_code if cart_code and _CART.fullmatch(cart_code) else None
    await db.flush()
    proof = await _issue_short_proof(db, row) if short_code else _proof(row)
    return {"reference": row.reference, "status": "pending", "proof": proof,
            "expires_at": row.expires_at.isoformat()}


async def redeem(db, proof: str, wa_id: str, message_id: str) -> WebHandoff | None:
    """Only called by native, signed WhatsApp text ingestion. Caller commits."""
    if not settings.storefront_key:
        return None
    canonical = to_e164(wa_id, proven=True)
    if not canonical:
        return None
    short = _SHORT_PROOF.fullmatch(proof)
    legacy = _PROOF.fullmatch(proof)
    if short:
        proof = proof.upper()
        lookup = WebHandoff.short_proof_digest == _short_digest(proof)
    elif legacy:
        lookup = WebHandoff.id == uuid.UUID(hex=legacy[1])
    else:
        return None
    row = (await db.execute(select(WebHandoff).where(
        lookup, WebHandoff.expected_phone == canonical,
    ).with_for_update())).scalar_one_or_none()
    if row is None or row.nonce is None:
        return None
    # Match the current nonce as well. A renewal by an older application
    # version changes the nonce even if it leaves the short digest behind.
    if short:
        valid = any(hmac.compare_digest(_short_proof(row, attempt), proof)
                    for attempt in range(_SHORT_ATTEMPTS))
    else:
        valid = hmac.compare_digest(_proof(row), proof)
    if not valid:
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

"""Cross-channel analytics rollup for the Bethany House hub.

The hub owns customers, orders and web visits; Neema owns the messaging spine
(persons ← identities(channel) ← messages) with cross-channel identity already
reconciled and anchored on the phone number. This exposes a per-person ×
per-channel message rollup, keyed by phone, so the hub can join it to its own
customers and show each customer's engagement frequency across WhatsApp,
Messenger and Instagram alongside web + orders.

Server-to-server only: gated by a shared X-Analytics-Key (INERT until the key is
configured — 503 otherwise). We load + aggregate in Python to match the existing
/stats endpoint's idiom; the `since_days` window bounds how many rows we scan.
"""
from datetime import datetime, timedelta, timezone
import re
import secrets
import phonenumbers

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from sqlalchemy import func, literal, or_, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.database import get_db
from app.models.message import Message
from app.models.person import Identifier, Identity, Person
from app.models.user import User
from app.models.conversation import Conversation
from app.models.production_enquiry import ProductionEnquiry
from app.models.checkout_attempt import CheckoutAttempt
from app.core.phone import to_e164

router = APIRouter()


def verify_analytics_key(x_analytics_key: str = Header(None)):
    """Shared-secret gate. Disabled (503) until the key is configured."""
    if not settings.analytics_api_key:
        raise HTTPException(status_code=503, detail="analytics rollup disabled")
    if x_analytics_key != settings.analytics_api_key:
        raise HTTPException(status_code=401, detail="invalid analytics key")


@router.get("/analytics/message-rollup")
async def message_rollup(
    since_days: int = Query(365, ge=1, le=1095),
    db: AsyncSession = Depends(get_db),
    _: None = Depends(verify_analytics_key),
):
    since = datetime.now(timezone.utc) - timedelta(days=since_days)

    # person_id → phone (first phone identifier). Phone is stored E.164 without
    # the leading '+'; the hub normalises both sides before matching.
    idents = (
        await db.execute(select(Identifier).where(Identifier.type == "phone"))
    ).scalars().all()
    phone_of: dict = {}
    for i in idents:
        phone_of.setdefault(i.person_id, i.value)

    msgs = (
        await db.execute(
            select(Message).where(
                Message.created_at >= since,
                Message.person_id.isnot(None),
            )
        )
    ).scalars().all()

    agg: dict = {}
    for m in msgs:
        phone = phone_of.get(m.person_id)
        if not phone:
            continue  # no phone claim yet → can't join to a hub customer
        key = (phone, m.channel or "whatsapp")
        a = agg.setdefault(key, {"messages": 0, "inbound": 0, "first_at": None, "last_at": None})
        a["messages"] += 1
        if m.direction == "inbound":
            a["inbound"] += 1
        ts = m.created_at
        if ts is not None:
            if a["first_at"] is None or ts < a["first_at"]:
                a["first_at"] = ts
            if a["last_at"] is None or ts > a["last_at"]:
                a["last_at"] = ts

    rows = [
        {
            "phone": phone,
            "channel": channel,
            "messages": v["messages"],
            "inbound": v["inbound"],
            "first_at": v["first_at"].isoformat() if v["first_at"] else None,
            "last_at": v["last_at"].isoformat() if v["last_at"] else None,
        }
        for (phone, channel), v in agg.items()
    ]
    rows.sort(key=lambda r: r["messages"], reverse=True)

    return {
        "since_days": since_days,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "rows": rows,
    }


# Only saved phone identifiers and WhatsApp handles are eligible. Other Meta
# external IDs are platform identifiers, even when they happen to be digits.
def directory_phone(raw: str | None) -> str | None:
    if not raw or not re.fullmatch(r"\+?[0-9 ()\-.]+", raw.strip()):
        return None
    canonical = to_e164(raw)
    if canonical:
        return canonical
    # Retain saved international claims that the numbering metadata does not
    # recognise (e.g. old WhatsApp ranges). This feed is an enquiry directory,
    # not proof of ownership or an authorization to link payments.
    value = raw.strip()
    if re.fullmatch(r"\+?[1-9][0-9]{6,14}", value) and (value.startswith("+") or len(value) >= 10):
        try:
            parsed = phonenumbers.parse("+" + value.lstrip("+"))
            if phonenumbers.region_code_for_country_code(parsed.country_code) != phonenumbers.UNKNOWN_REGION:
                return "+" + value.lstrip("+")
        except phonenumbers.NumberParseException:
            pass
    return None


def verify_customer_directory_key(x_directory_key: str | None = Header(None)):
    key = settings.customer_directory_key
    if len(key) < 32:
        raise HTTPException(status_code=503, detail="customer directory disabled")
    if not x_directory_key or not secrets.compare_digest(x_directory_key, key):
        raise HTTPException(status_code=401, detail="invalid directory key")


@router.get("/analytics/customer-directory")
async def customer_directory(
    response: Response,
    db: AsyncSession = Depends(get_db),
    _: None = Depends(verify_customer_directory_key),
):
    """A complete contact snapshot in one database statement, independent of
    message history. Do not expose message content or platform identifiers.
    """
    # A single UNION snapshot covers both the identity spine and durable
    # enquiry/profile records, including those that have no person yet.
    def candidate(kind, model, person, phone, name, channel, last_seen):
        return select(
            literal(kind).label("kind"), model.id.label("record_id"),
            person.label("person_id"), phone.label("phone"), name.label("name"),
            channel.label("channel"), model.created_at.label("first_seen"),
            last_seen.label("last_seen"),
        ).where(phone.is_not(None))

    # Legacy profiles use the wa_id column as a generic conversation key. A
    # known Messenger/Instagram/web handle is never a phone candidate, even
    # if its length and digits happen to resemble an international number.
    non_whatsapp_identity = select(Identity.id).where(
        Identity.external_id == User.wa_id, Identity.channel != "whatsapp",
    ).correlate(User).exists()
    non_whatsapp_conversation = select(Conversation.id).where(
        Conversation.external_id == User.wa_id, Conversation.channel != "whatsapp",
    ).correlate(User).exists()
    candidates = union_all(
        candidate("identifier", Identifier, Identifier.person_id, Identifier.value, literal(None), literal(None), Identifier.updated_at)
        .where(Identifier.type == "phone"),
        candidate("identity", Identity, Identity.person_id, Identity.external_id, Identity.display_name, Identity.channel, Identity.updated_at)
        .where(Identity.channel == "whatsapp"),
        candidate("identity-profile", Identity, Identity.person_id, Identity.raw_profile["phone"].astext, Identity.display_name, Identity.channel, Identity.updated_at),
        candidate("person-contact", Person, Person.id, Person.state["contact_details"]["phone"].astext, Person.display_name, literal(None), Person.updated_at),
        candidate("person-reported", Person, Person.id, Person.state["reported_contact"]["phone"]["value"].astext, Person.display_name, literal(None), Person.updated_at),
        candidate("person-whatsapp", Person, Person.id, Person.state["unverified_whatsapp"].astext, Person.display_name, literal("whatsapp"), Person.updated_at),
        candidate("user-phone", User, User.person_id, User.phone, User.name, literal(None), func.coalesce(User.last_message_at, User.updated_at))
        .where(or_(User.phone != User.wa_id, ~non_whatsapp_identity & ~non_whatsapp_conversation)),
        candidate("user-handle", User, User.person_id, User.wa_id, User.name, literal("whatsapp"), func.coalesce(User.last_message_at, User.updated_at))
        .where(~non_whatsapp_identity, ~non_whatsapp_conversation),
        candidate("user-contact", User, User.person_id, User.state["contact_details"]["phone"].astext, User.name, literal(None), User.updated_at),
        candidate("user-reported", User, User.person_id, User.state["reported_contact"]["phone"]["value"].astext, User.name, literal(None), User.updated_at),
        candidate("conversation", Conversation, Conversation.person_id, Conversation.external_id, literal(None), Conversation.channel, func.coalesce(Conversation.last_message_at, Conversation.updated_at))
        .where(Conversation.channel == "whatsapp"),
        candidate("production-enquiry", ProductionEnquiry, ProductionEnquiry.person_id, ProductionEnquiry.phone, ProductionEnquiry.customer_name, literal("web"), ProductionEnquiry.created_at),
        candidate("checkout", CheckoutAttempt, CheckoutAttempt.person_id, CheckoutAttempt.buyer_phone, literal(None), CheckoutAttempt.channel, CheckoutAttempt.updated_at),
    ).subquery()
    statement = (
        select(candidates, Person.display_name, Identity.channel.label("identity_channel"), Identity.display_name.label("identity_name"))
        .outerjoin(Person, Person.id == candidates.c.person_id)
        .outerjoin(Identity, Identity.person_id == Person.id)
        .where(Person.merged_into_id.is_(None))
        .order_by(candidates.c.person_id, candidates.c.kind, candidates.c.record_id, Identity.channel, Identity.id)
    )
    generated_at = datetime.now(timezone.utc).isoformat()
    rows = (await db.execute(statement)).all()
    people: dict = {}
    allowed_channels = {"whatsapp", "messenger", "instagram", "facebook", "tiktok", "web"}
    for row in rows:
        phones = {number for part in re.split(r"[/,]", row.phone or "") if (number := directory_phone(part))}
        if not phones:
            continue
        person_id = str(row.person_id) if row.person_id else None
        source_key = f"person:{person_id}" if person_id else f"{row.kind}:{row.record_id}"
        for phone in phones:
            key = (source_key, phone)
            entry = people.setdefault(key, {
                "source_key": source_key, "person_id": person_id, "phone": phone,
                "name": row.display_name or row.name or row.identity_name or None,
                "channels": set(), "first_seen": row.first_seen, "last_seen": row.last_seen,
            })
            if not entry["name"]:
                entry["name"] = row.name or row.identity_name or None
            if row.first_seen and (entry["first_seen"] is None or row.first_seen < entry["first_seen"]):
                entry["first_seen"] = row.first_seen
            if row.last_seen and (entry["last_seen"] is None or row.last_seen > entry["last_seen"]):
                entry["last_seen"] = row.last_seen
            for channel in (row.channel, row.identity_channel):
                if channel in allowed_channels:
                    entry["channels"].add(channel)
    contacts = []
    for entry in people.values():
        contacts.append({**entry, "channels": sorted(entry["channels"] or {"chat"})})
    contacts.sort(key=lambda entry: (entry["phone"], entry["source_key"]))
    response.headers["Cache-Control"] = "no-store"
    return {"version": 1, "generated_at": generated_at,
            "count": len(contacts), "contacts": contacts}

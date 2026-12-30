"""
app/routers/crm.py

Customer CRM endpoints:
  GET  /admin/customers/{wa_id}          — full profile
  PATCH /admin/customers/{wa_id}         — update profile fields
  POST  /admin/customers/{wa_id}/merge   — merge two profiles
  GET  /admin/leads                      — all leads (customers with stage info)
  PATCH /admin/leads/{wa_id}             — update lead stage / tags / notes
"""

import re

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, or_, and_
from sqlalchemy.exc import IntegrityError
from app.core.config import settings
from app.database import get_db
from app.models.agent import Agent
from app.models.user import User
from app.core.phone import is_plausible_phone, to_e164
from app.core.whatsapp_recipient import recipient_phone
from app.models.order_event import OrderEvent
from app.models.conversation import Conversation
from app.models.customer_history import CustomerHistory
from app.models.person import Person, Identity, Identifier, PersonMerge
from app.routers.admin import get_current_agent
from app.core import hub_client
from app.services.identity import whatsapp_handle_proven, whatsapp_profile_phone
from app.services.profile_guard import CONTACT_FIELDS
from datetime import datetime, timezone
import json
import uuid as _uuid

router = APIRouter()

DIRECT_CONTACT_FIELDS = {"name": 100, "email": 200, "phone": 30, "location": 200, "country": 100}


# ── Helpers ───────────────────────────────────────────────────────────────────

def _phone_verified(user: User, identities=None) -> bool:
    """Do we have a phone we can ACTUALLY reach and sell to them on — proven, not
    typed into a form?

    WhatsApp is the proof: a wa_id is the number Meta verified when they messaged
    us, so it can never be a typo or a fake. A phone captured deterministically
    elsewhere (they told us on Messenger, or an M-Pesa payment matched it) counts
    too. A Meta PSID is 16-17 digits and is_plausible_phone rejects it, so a
    Messenger-only contact never counts as reachable by phone."""
    if is_plausible_phone(getattr(user, "wa_id", None)):
        return True
    for i in (identities or []):
        ext = getattr(i, "external_id", None)
        if not is_plausible_phone(ext):
            continue
        if getattr(i, "channel", None) == "whatsapp":
            return True
        if getattr(i, "confidence", None) == "deterministic":
            return True
    return False


def _days_since(dt) -> float | None:
    d = _parse_dt(dt)
    return (datetime.now(timezone.utc) - d).total_seconds() / 86400 if d else None


def merge_notes(base: str | None, mine: str | None, current: str | None) -> str:
    """Three-way paragraph merge for the Notes field — closes the lost-update race.

    The operator edits notes from a snapshot (`base`) while the server appends
    concurrently (call-transcription summaries, merges). A plain overwrite threw
    those appends away. Instead: keep the operator's text exactly as written
    (their deletions of paragraphs that existed in `base` are respected — they
    deleted them on purpose), then re-append any paragraph that appeared AFTER
    their snapshot and isn't already in their text. Nothing concurrent is lost;
    nothing deliberately deleted comes back."""
    def paras(s):
        return [p.strip() for p in (s or "").split("\n\n") if p.strip()]
    base_p, mine_p, cur_p = paras(base), paras(mine), paras(current)
    appended_since_base = [p for p in cur_p if p not in base_p and p not in mine_p]
    return "\n\n".join(mine_p + appended_since_base)


def _measurements_of(*states) -> dict:
    """The customer's sizes from whichever store holds them (person first)."""
    from app.agent.measurements import visible, read_measurements
    for st in states:
        m = visible(read_measurements(st))
        if m:
            return m
    return {}


def _cart_size(*states) -> int:
    """Items sitting in this customer's cart, from whichever store holds it."""
    for st in states:
        items = ((st or {}).get("agent_cart") or {}).get("items") or []
        if items:
            return len(items)
    return 0


# Leadership roles buy for whole congregations — a bishop's cassock order seeds
# the parish's vestments, communion sets and choir robes.
_LEADER_ROLE_RE = re.compile(
    r"\b(bishop|archbishop|apostle|prophet|pastor|reverend|rev|founder|priest|"
    r"father|canon|dean|moderator|chairman|overseer|evangelist|elder|deacon|ceo)\b",
    re.IGNORECASE)


def _lead_score_parts(user: User, order_count: int, total_spent: float,
                      channel_count: int, phone_verified: bool = False,
                      cart_items: int = 0, days_since_contact: float | None = None,
                      role: str | None = None, open_orders: int = 0,
                      location: str | None = None) -> list[dict]:
    """The lead score, itemised — ONE definition, returned to the panel so the
    breakdown can never drift from the maths that ranks the list.

    Tuned to answer "who should I call TODAY?", not "who has already bought?".
    Past purchase is still the strongest proof of a real customer, but it no
    longer dominates: a live buying signal — items sitting in their cart, and a
    conversation that is still warm — now outweighs a dormant past buyer. Reach
    (a verified phone, more than one channel) breaks the ties.

    `order_count` and `total_spent` are PAID orders and PAID spend (slice 14:
    an unpaid order used to score like a paid one); an unpaid order inside
    the follow-up window is its own row, `open_orders`, so the breakdown says
    which is which. Callers build the inputs with `services.insights
    .score_inputs`, the one builder the panel and the leads list share."""
    spend_pts = 15 if total_spent > 10000 else 8 if total_spent > 3000 else 0
    if days_since_contact is None:
        recency = 0
    elif days_since_contact <= 7:
        recency = 15
    elif days_since_contact <= 30:
        recency = 7
    else:
        recency = 0
    return [
        {"label": "Active cart",     "pts": 25 if cart_items else 0,        "max": 25},
        {"label": "Paid orders",     "pts": min(order_count * 10, 25),      "max": 25},
        {"label": "Open order (unpaid)", "pts": 10 if open_orders else 0,   "max": 10},
        {"label": "Recent contact",  "pts": recency,                        "max": 15},
        {"label": "Spend level",     "pts": spend_pts,                      "max": 15},
        {"label": "Phone verified",  "pts": 10 if phone_verified else 0,    "max": 10},
        {"label": "Multi-channel",   "pts": 10 if channel_count > 1 else 0, "max": 10},
        {"label": "Name known",      "pts": 5 if user.name else 0,          "max": 5},
        # the SAME reading the panel shows (services/insights.location_of): a
        # location given on Messenger or Instagram scores like one on WhatsApp
        {"label": "Location known",  "pts": 5 if (location or user.location) else 0, "max": 5},
        {"label": "Clergy leader",   "pts": 10 if (role and _LEADER_ROLE_RE.search(role)) else 0, "max": 10},
    ]


def _compute_lead_score(user: User, order_count: int, total_spent: float,
                        channel_count: int, phone_verified: bool = False,
                        cart_items: int = 0, days_since_contact: float | None = None,
                        role: str | None = None, open_orders: int = 0,
                        location: str | None = None) -> int:
    return min(sum(p["pts"] for p in _lead_score_parts(
        user, order_count, total_spent, channel_count, phone_verified,
        cart_items, days_since_contact, role, open_orders, location)), 100)


def _profile_of(person_state: dict | None, user_state: dict | None) -> dict:
    """Person-scoped role/organization (person first, user fallback)."""
    return ((person_state or {}).get("profile")
            or (user_state or {}).get("profile") or {})


def _cadence_label(days: float) -> str:
    """Humanise the average gap between a customer's orders."""
    if days < 1.5:
        return "multiple times a day"
    if days <= 10:
        return f"about every {round(days)} days"
    if days <= 45:
        return f"about every {max(round(days / 7), 1)} weeks"
    return f"about every {max(round(days / 30), 1)} months"


def _parse_dt(v):
    """A datetime from an ISO string / datetime / None (assume UTC if naive)."""
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    if not v:
        return None
    try:
        dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _map_local_order(o) -> dict:
    """A local WhatsApp order_event → the CRM panel's order shape (hub fallback)."""
    return {
        "id":             o.id,
        "order_number":   o.hub_order_number,
        "status":         o.status,
        # The hub's word on payment first (mirrored by the order webhook), else
        # the local flag — the same precedence services/insights uses, so a
        # hub-paid order reads as paid here too (slice 14).
        "payment_status": (getattr(o, "hub_payment_status", None) or o.payment_status),
        "hub_payment_status": getattr(o, "hub_payment_status", None),
        "hub_public_url": getattr(o, "hub_public_url", None),
        "hub_payment_url": getattr(o, "hub_payment_url", None),
        "total":          float(o.hub_total if getattr(o, "hub_total", None) is not None else o.subtotal or 0),
        "subtotal":       float(o.subtotal or 0),
        "currency_code":  getattr(o, "hub_currency", None) or o.currency,
        "created_at":     o.created_at.isoformat() if o.created_at else None,
        "items":          o.items or [],
        "source":         getattr(o, "channel", None) or "whatsapp",
    }


def _buying_rhythm(dates: list) -> dict:
    """How often this customer buys + how overdue they are for the next order.

    Takes order dates (datetimes). `overdue` means it's been noticeably longer
    than their usual gap since the last order — a nudge-worthy signal.
    """
    dates = sorted(d for d in dates if d)
    n = len(dates)
    now = datetime.now(timezone.utc)
    days_since_last = (now - dates[-1]).days if dates else None
    if n < 2:
        return {"days_since_last": days_since_last, "avg_interval_days": None,
                "cadence_label": None, "overdue": False}
    from statistics import median
    gaps = [(dates[i] - dates[i - 1]).total_seconds() / 86400 for i in range(1, n)]
    avg = sum(gaps) / len(gaps)
    typical = median(gaps)
    overdue = bool(n >= 3 and days_since_last is not None and typical >= 1
                   and days_since_last > typical * 1.5)
    return {"days_since_last": days_since_last, "avg_interval_days": round(avg, 1),
            "median_interval_days": round(typical, 1),
            "cadence_label": _cadence_label(typical), "overdue": overdue}


_TIER_LABELS = {"prospect": "Prospect", "new": "New", "regular": "Regular",
                "loyal": "Loyal", "vip": "VIP", "at_risk": "At risk"}


def _paid_customer_signals(orders, *, complete: bool = True):
    """Repeat and cadence use distinct, paid orders, never a quote or refund."""
    from app.services import insights
    settled = {}
    for raw in orders:
        order = insights.order_view(raw)
        key = order["number"] or order["id"]
        if key:
            previous = settled.get(key)
            if previous is None or order["cancelled"] or not order["paid"]:
                settled[key] = order
    complete = complete and all(order["payment_status"] or order["cancelled"] for order in settled.values())
    paid = [order for order in settled.values() if order["paid"] and not order["cancelled"]]
    rhythm = _buying_rhythm([order["created_at"] for order in paid])
    rhythm["history_complete"] = complete
    if not complete:
        rhythm["overdue"] = False
    # Tier thresholds are denominated in KES. Other currencies still qualify
    # via actual purchase frequency, without an invented conversion.
    kes_spend = sum(order["total"] for order in paid if order["currency"] == "KES")
    tier = (_customer_tier(len(paid), kes_spend, rhythm["days_since_last"] if complete else None)
            if paid or complete else {"tier": "unknown", "tier_label": "History incomplete"})
    return rhythm, tier


def _customer_tier(order_count: int, total_spent: float, days_since_last) -> dict:
    """A quick-read segment so an operator knows who they're talking to:
    a big/loyal spender, a newcomer, or a good customer who's gone quiet."""
    dsl = days_since_last if days_since_last is not None else 0
    if order_count == 0:
        t = "prospect"
    elif order_count >= 3 and dsl > 120:
        t = "at_risk"
    elif total_spent >= 500_000 or order_count >= 20:
        t = "vip"
    elif order_count >= 5:
        t = "loyal"
    elif order_count <= 1:
        t = "new"
    else:
        t = "regular"
    return {"tier": t, "tier_label": _TIER_LABELS[t]}


def _build_profile(
    user: User,
    orders: list,
    conversations: list,
    history: CustomerHistory | None,
    hub: dict | None = None,
    identities: list | None = None,
    person_state: dict | None = None,
    person_name: str | None = None,
    parish: dict | None = None,
    deal=None,
    commitment: dict | None = None,
    opted_out: bool = False,
    purchase: dict | None = None,
    captured_phones: list | None = None,
    previous_contact: dict | None = None,
) -> dict:
    from app.services import insights as _ins
    # Orders + spend: the hub is the source of truth (every channel — POS, web
    # AND WhatsApp). Fall back to Neema's local WhatsApp order_events only when
    # the hub can't resolve this customer or is unreachable.
    if hub is not None:
        order_count     = hub["total_orders"]
        total_spent     = hub["total_spent"]
        avg_order_value = hub["avg_order_value"]
        order_list      = hub["orders"]
        order_dates     = [d for d in (_parse_dt(o.get("created_at")) for o in order_list) if d]
        last_dt         = _parse_dt(hub.get("last_order_date"))
        if last_dt and (not order_dates or last_dt > max(order_dates)):
            order_dates.append(last_dt)
        last_order_at   = (max(order_dates).isoformat() if order_dates
                           else (last_dt.isoformat() if last_dt else None))
        orders_source   = "hub"
    else:
        order_count     = len(orders)
        order_list      = [_map_local_order(o) for o in orders]
        total_spent     = sum(o["total"] for o in order_list)
        avg_order_value = round(total_spent / order_count, 2) if order_count else 0
        order_dates     = [o.created_at for o in orders if getattr(o, "created_at", None)]
        _last           = max(orders, key=lambda o: o.created_at, default=None)
        last_order_at   = _last.created_at.isoformat() if _last else None
        orders_source   = "whatsapp"

    # Build channel list from conversations
    channel_map: dict[str, dict] = {}
    for conv in conversations:
        ch = getattr(conv, "channel", "whatsapp") or "whatsapp"
        if ch not in channel_map:
            channel_map[ch] = {
                "channel": ch,
                "identifier": conv.wa_id,
                "first_seen": conv.created_at.isoformat() if conv.created_at else None,
                # A conversation with no messages yet (opened by a call, an invite
                # or an agent pick-up) has no last_message_at — fall back to when
                # it started rather than emitting null, which the panel showed as
                # a 1970 date ("20660d ago").
                "last_seen":  (conv.last_message_at or conv.created_at).isoformat()
                              if (conv.last_message_at or conv.created_at) else None,
                "conversation_count": 1,
            }
        else:
            channel_map[ch]["conversation_count"] += 1
            if conv.last_message_at and (
                not channel_map[ch]["last_seen"] or
                conv.last_message_at.isoformat() > channel_map[ch]["last_seen"]
            ):
                channel_map[ch]["last_seen"] = conv.last_message_at.isoformat()

    channels = list(channel_map.values())
    phone_verified = _phone_verified(user, identities)
    # The score's inputs come from ONE builder shared with the leads list
    # (services/insights.score_inputs): PAID orders and PAID spend, an unpaid
    # order inside the window as its own signal, the cart, the warmth of the
    # conversation, the role. The listed orders (hub when linked, else local)
    # carry their payment status.
    matches = {customer_id for customer_ids in ((purchase or {}).get("customer_matches") or {}).values()
               for customer_id in customer_ids}
    ambiguous_history = bool((purchase or {}).get("unverified_numbers") or len(matches) > 1)
    # Staff may inspect unverified phone history. Only independently attributed
    # local orders can influence this person's commercial signals in that case.
    commercial_orders = [_map_local_order(o) for o in orders] if ambiguous_history else order_list
    inputs = _ins.score_inputs(user=user, orders=commercial_orders, conversations=conversations,
                               identities=identities, person_state=person_state)
    cart_items = inputs["cart_items"]
    score_parts = _lead_score_parts(user, **inputs)
    lead_score = min(sum(p["pts"] for p in score_parts), 100)
    complete_history = (hub is not None and order_count <= len(order_list) and not ambiguous_history
                        and not ((purchase or {}).get("partial") or (purchase or {}).get("truncated")))
    rhythm, tier = _paid_customer_signals(commercial_orders, complete=complete_history)
    # Suggested stage stays on the local WhatsApp order_events — a pending
    # WhatsApp order (hub_order_id set) is what signals "negotiating".
    from app.services.lead_signals import derive_lead_stage
    suggested_stage = derive_lead_stage(user, orders, person_state)
    money = _ins.spend(order_list)
    # HOW SURE ARE WE (services/purchase_history): the shop's record answered
    # with orders, answered with none, or could not be read. An unreadable
    # history is said so — the orders listed are then only Neema's own.
    _status = (purchase or {}).get("status") or ("ok" if hub is not None else "unavailable")
    if hub is not None and _status == "unavailable":
        _status = "ok"                     # the hub's customer record answered instead
    purchase_view = {
        "status": _status,
        "why": (purchase or {}).get("why") or "",
        "partial": bool((purchase or {}).get("partial")),
        "complete_lookup": bool((purchase or {}).get("status") in {"ok", "none"} and hub is not None),
        "truncated": bool((purchase or {}).get("truncated")),
        # numbers this history was read under that are NOT proven to be theirs
        "unverified_numbers": int((purchase or {}).get("unverified_numbers") or 0),
        "source": "hub" if hub is not None else "neema_only",
        # collected and still-open money, each in its own currency — never added together
        "collected": money["collected"],
        "open": money["open"],
        "cancelled_orders": money["cancelled_orders"],
    }

    # Extra fields stored in user.state
    state       = user.state or {}
    from app.services.lead_signals import normalise_stage
    # the stage Neema advanced on Messenger / Instagram lives on the person
    # until this customer has a row of their own
    _pst = person_state or {}
    lead_stage  = normalise_stage(state.get("lead_stage") or _pst.get("lead_stage") or "new")
    _stage_src  = state.get("lead_stage_source") or (
        _pst.get("lead_stage_source") if not state.get("lead_stage") else None)
    tags        = state.get("tags", [])
    notes       = state.get("crm_notes")
    merged_ids  = state.get("merged_ids", [])

    # Identity spine: the real channel identities linked to this person. Replaces
    # the phantom merged_ids with concrete (channel, external_id) rows so the
    # panel can show "this is the same human across WhatsApp / Messenger / …".
    linked_identities = [
        {
            "channel":      i.channel,
            "external_id":  i.external_id,
            "display_name": i.display_name,
            "source":       i.source,
            "confidence":   i.confidence,
            "profile": {key: value for key, value in
                        ((getattr(i, "raw_profile", None) or {}).get("contact_profile") or {}).items()
                        if key in ("name", "first_name", "last_name", "username", "locale", "phone", "account_id")},
        }
        for i in (identities or [])
    ]

    contact_details = {**(previous_contact or {}), **(state.get("contact_details") or {}),
                       **(_pst.get("contact_details") or {})}
    saved_phone = to_e164(user.phone) or user.phone
    if saved_phone and any(p.value == saved_phone and (p.raw or {}).get("region_assumed")
                           for p in (captured_phones or [])):
        saved_phone = None
    phone_display = contact_details.get("phone", saved_phone)
    if not phone_display:
        phone_display = whatsapp_profile_phone(identities)
    if not phone_display and "whatsapp" in channel_map:
        phone_display = recipient_phone(user.wa_id)
    phone_display = to_e164(phone_display) or phone_display
    for field in ("phone", "alternate_phone"):
        if (formatted := to_e164(contact_details.get(field))):
            contact_details[field] = formatted
    geo = _geo_view(person_state, phone_display)
    contact_details.setdefault("city", (geo.get("city") or {}).get("value"))
    contact_details.setdefault("delivery_location", _pst.get("delivery_location") or state.get("delivery_location"))
    linked_numbers = {i["external_id"].lstrip("+") for i in linked_identities
                      if i["channel"] == "whatsapp"}

    # The name and its evidence (services/names): where it came from, whether
    # it is a person's name at all, and every channel's own name beside it.
    from app.services import names as _names
    name_info = _names.summary(person_state, user_name=user.name,
                               user_confirmed=bool(user.name_confirmed),
                               person_name=person_name, identities=identities,
                               user_wa_id=user.wa_id)

    return {
        "id":             str(user.id),
        "wa_id":          user.wa_id,
        "name":           name_info.get("name") or user.name or person_name,
        "name_confirmed": user.name_confirmed,
        "name_info":      name_info,
        "email":          contact_details.get("email", user.email),
        "phone":          phone_display,
        "location":       contact_details.get("location", user.location or _pst.get("location")),
        "contact_details": {field: contact_details.get(field) for field in CONTACT_FIELDS},
        "captured_phones": [
            {"number": p.value, "verified": p.confidence == "deterministic",
             "source": p.source,
             **({"assumed": True} if (p.raw or {}).get("region_assumed") else {})}
            for p in (captured_phones or []) if p.value.lstrip("+") not in linked_numbers
        ],
        "staff_confirmed": sorted(set(((person_state or {}).get("staff_confirmed") or {}))
                                  | set((state.get("staff_confirmed") or {}))),
        "age":            user.age,
        "tags":           tags,
        "lead_stage":     lead_stage,
        "lead_stage_source": _stage_src,
        "suggested_lead_stage": suggested_stage,
        "lead_source":    state.get("lead_source") or (person_state or {}).get("lead_source"),
        # Which ad/post brought them (first-touch referral off the webhooks).
        "ad_ref":         state.get("ad_ref") or (person_state or {}).get("ad_ref"),
        # Who they are in the church: role/title + ministry/organization.
        "role":           _profile_of(person_state, user.state).get("role"),
        "organization":   _profile_of(person_state, user.state).get("organization"),
        "lead_score":     lead_score,
        "phone_verified": phone_verified,
        "cart_items":     cart_items,
        # Paid and unpaid, kept apart (slice 14): confirmed spend is the paid
        # total over the orders listed; `open_order` is the newest unpaid one
        # inside the follow-up window.
        "paid_orders":    money["paid_orders"],
        "paid_spent":     money["paid_total"],
        "unpaid_orders":  money["unpaid_orders"],
        "unpaid_spent":   money["unpaid_total"],
        "orders_listed":  money["listed"],
        "open_order":     money["open_order"],
        "purchase_history": purchase_view,
        # The commercial snapshot: stage and who set it, what they said last,
        # a hold, the open commitment, the interest, and ONE next best action
        # with its reason — rules over recorded facts (services/insights).
        "snapshot":       _ins.snapshot(user=user, person_state=person_state, deal=deal,
                                        orders=commercial_orders, conversations=conversations,
                                        commitment=commitment, rhythm=rhythm,
                                        lead_stage=lead_stage,
                                        lead_stage_source=_stage_src,
                                        opted_out=opted_out),
        # The institution behind the individual — the priest orders, the parish buys.
        "parish":         parish,
        # Sizes on file — so the team can see them without digging through the chat.
        "measurements":   _measurements_of(person_state, user.state),
        # The itemised score, straight from the scoring function — the panel renders
        # this instead of re-deriving it (which had already drifted: it omitted the
        # location points entirely).
        "lead_score_breakdown": score_parts,
        "channels":       channels,
        "merged_ids":     merged_ids,
        "person_id":         str(getattr(user, "person_id", None)) if getattr(user, "person_id", None) else None,
        "linked_identities": linked_identities,
        "total_orders":   order_count,
        "total_spent":    total_spent,
        "avg_order_value": avg_order_value,
        "orders":         order_list[:20],
        "orders_source":  orders_source,
        # Identity link: this WhatsApp contact resolved to a hub (shop) customer
        # by phone. Lets the panel show their in-shop history is the same person.
        "hub_linked":       hub is not None,
        "hub_customer_id":  hub.get("customer_id") if hub else None,
        "hub_customer_name": hub.get("customer_name") if hub else None,
        "buying_rhythm":  rhythm,
        "tier":           tier["tier"],
        "tier_label":     tier["tier_label"],
        "last_order_at":  last_order_at,
        "last_seen_at":   user.last_message_at.isoformat() if user.last_message_at else None,
        "first_seen_at":  user.created_at.isoformat() if user.created_at else None,
        "notes":          notes,
        "created_at":     user.created_at.isoformat() if user.created_at else None,
        **_country_fields(user, person_state, phone_display),
        # Every geographic attribute with its source, confidence and time —
        # telephone country, probable country, confirmed residence, shipping,
        # city, language — plus the decision and whether the number and the
        # decision disagree (services/geography; the directive of 2026-11-09).
        "geo":            geo,
    }


def _geo_view(person_state: dict | None, phone: str | None) -> dict:
    from app.services import geography as _geo
    lang = (((person_state or {}).get("contact_preferences") or {}).get("language"))
    try:
        return _geo.view(person_state, handle=phone, language=lang)
    except Exception:
        return {"decision": {"country_iso": None}, "discrepancy": False, "history": []}


def _country_fields(user, person_state: dict | None, phone: str | None) -> dict:
    """Country for the profile, layered strongest-first:
    stored User fields → person.state → the PHONE's dialing prefix → the free-text
    location. The phone fallback retroactively fills every existing contact that
    has a number but a blank country (e.g. a +234 contact captured before country
    derivation shipped), with no backfill job."""
    from app.core.countries import iso_from_text, name_for_iso, flag_url_for
    from app.services import geography as _geo
    ps = person_state or {}
    # The geography record decides first (confirmed residence → probable
    # country → telephone country, services/geography); the stores below are
    # the fallback for a person without one.
    _d = _geo.decide(ps)
    if _d.get("country_iso"):
        return {"country_iso": _d["country_iso"], "country": _d["country"],
                "flag_url": _d["flag_url"]}
    iso = user.country_iso or ps.get("country_iso")
    country = user.country or ps.get("country")
    flag = user.flag_url or ps.get("flag_url")
    if not iso and (loc := _geo.telephone_country(phone)):
        iso, country, flag = loc["iso"], loc["country"], loc["flag_url"]
    if not iso:
        loc_txt = (user.location or ps.get("location") or "")
        t_iso = iso_from_text(loc_txt)
        if t_iso:
            iso, country, flag = t_iso, name_for_iso(t_iso), flag_url_for(t_iso)
    return {"country_iso": iso, "country": country, "flag_url": flag}


# ── Customer profile ──────────────────────────────────────────────────────────


async def _purchase_canonical_user(db, user):
    if user.person_id is None or is_plausible_phone(user.wa_id):
        return user
    linked = await db.scalar(select(Person.id).where(
        Person.merged_into_id == user.person_id,
        Person.state["purchase_link"]["status"].astext == "linked",
    ).limit(1))
    if linked:
        from app.services.market import users_for_person
        users = await users_for_person(db, user.person_id)
        if users and is_plausible_phone(users[0].wa_id):
            return users[0]
    return user


async def _resolve_customer_user(
    db: AsyncSession, ident: str, channel: str | None = None, *, create: bool = False
) -> User | None:
    """Resolve the CRM `User` for a customer handle that may be a WhatsApp wa_id
    OR a channel-native id (Messenger PSID / Instagram IGSID / Facebook id).

    WhatsApp contacts are a `User` row keyed by wa_id. Non-WhatsApp contacts live
    only on the identity spine (Person + Identity) with NO User row and NO wa_id —
    so operator-edited profile fields (phone, country, tags, notes…) had nowhere
    to persist and silently vanished on reload. This bridges them:

      0. internal User id (UUID) — the Leads page keys rows on this,
      1. direct wa_id for WhatsApp and unscoped legacy callers,
      2. else the identity's person → its existing User (shared across channels),
      3. else, when `create`, provision a shim User keyed by the channel handle
         and linked to the same person, so edits stick.
    """
    # 0. Internal User id (UUID). A wa_id/PSID is never a valid UUID, so this
    #    only matches genuine ids — the Leads page PATCHes /leads/{user.id}.
    try:
        uid = _uuid.UUID(str(ident))
        user = (await db.execute(select(User).where(User.id == uid))).scalar_one_or_none()
        if user:
            return await _purchase_canonical_user(db, user)
    except (ValueError, AttributeError, TypeError):
        pass

    # A social shim and the WhatsApp row can both survive an audited merge.
    # For a known social channel, resolve the identity before picking a User.
    if not channel or channel == "whatsapp":
        user = (await db.execute(select(User).where(User.wa_id == ident))).scalar_one_or_none()
        if user:
            return await _purchase_canonical_user(db, user)
    iq = select(Identity).where(Identity.external_id == ident)
    if channel:
        iq = iq.where(Identity.channel == channel)
    identity = (await db.execute(iq.order_by(Identity.created_at))).scalars().first()
    if identity is None or identity.person_id is None:
        return None
    from app.services.market import users_for_person
    _users = await users_for_person(db, identity.person_id)   # merged → 2 rows; phone first
    user = _users[0] if _users else None
    if user or not create:
        return user

    # 3. Provision a shim User for this person, enriched from the identity spine
    #    so the panel is complete no matter what was captured before it was first
    #    opened: name from the person, phone from a captured phone identifier,
    #    location from person.state. wa_id holds the channel handle (a PSID/IGSID
    #    never collides with a phone wa_id) — never shown as a phone.
    person = await db.get(Person, identity.person_id)
    phone_idf = (await db.execute(
        select(Identifier).where(Identifier.person_id == identity.person_id,
                                 Identifier.type == "phone"))).scalars().first()
    # Long WhatsApp account IDs stay on the identity. User.wa_id is also
    # used as a legacy CRM key and has a 30-character limit.
    user_key = ident if len(ident) <= 30 else f"crm_{identity.id.hex[:26]}"
    user = User(
        wa_id=user_key, person_id=identity.person_id,
        name=(identity.display_name
              or (person.display_name if person else None) or None),
        phone=(phone_idf.value if phone_idf else None),
        location=((person.state or {}).get("location") if person else None),
    )
    try:
        async with db.begin_nested():
            db.add(user)
            await db.flush()
    except IntegrityError:
        user = await db.scalar(select(User).where(User.wa_id == user_key, User.person_id == identity.person_id))
        if user is None:
            raise
    return user


@router.get("/customers/{wa_id}")
async def get_customer(
    wa_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
    channel: str | None = None,
):
    # Resolve across channels: wa_id for WhatsApp, PSID/IGSID for Messenger/IG/FB
    # (via the identity spine). Provisions a shim User for a non-WhatsApp contact
    # that has none yet, so a profile always exists to hang edits on.
    user = await _resolve_customer_user(db, wa_id, channel, create=True)
    if not user:
        # Orphan conversation with no identity spine entry (legacy WhatsApp).
        conv_exists = await db.execute(
            select(Conversation.id).where(
                or_(Conversation.wa_id == wa_id, Conversation.external_id == wa_id)
            )
        )
        if conv_exists.scalar_one_or_none() is None:
            raise HTTPException(status_code=404, detail="Customer not found")
        from app.services.messaging import provision_user
        user = await provision_user(db, wa_id)
    await db.commit()
    await db.refresh(user)

    from app.core.permissions import permissions_of
    permissions = await permissions_of(db, agent)
    visible = "view_orders" in permissions
    profile = await _existing_profile(
        db, request, wa_id, user, channel,
        include_hub_contact={"view_conversations", "view_orders"} <= permissions,
        include_reported="view_conversations" in permissions,
    )
    profile["can_undo_purchase_link"] = visible and "edit_crm" in permissions
    if not visible:
        # The inbox profile is also accessible directly and through Insights.
        for field in ("paid_orders", "paid_spent", "unpaid_orders", "unpaid_spent",
                      "orders_listed", "open_order", "purchase_history", "snapshot",
                      "total_orders", "total_spent", "avg_order_value", "orders",
                      "orders_source", "buying_rhythm", "last_order_at", "lead_score_breakdown",
                      "cart_items", "suggested_lead_stage", "purchase_links"):
            profile.pop(field, None)
        profile["orders_visible"] = False
    return profile


@router.get("/conversations/{conv_id}/glance")
async def conversation_glance(conv_id: _uuid.UUID, request: Request, db: AsyncSession = Depends(get_db),
                              agent: Agent = Depends(get_current_agent), purchases: bool = False):
    """Read only the current thread's existing profile. Never provision a contact on open."""
    from app.core.permissions import permissions_of
    if not {"view_conversations", "view_orders"} <= await permissions_of(db, agent):
        raise HTTPException(status_code=403, detail="Inbox and order access required")
    c = await db.get(Conversation, conv_id)
    if not c:
        raise HTTPException(status_code=404, detail="Conversation not found")
    handle = c.wa_id if c.channel == "whatsapp" else c.external_id
    if not handle or (not c.person_id and c.channel != "whatsapp"):
        return None
    user = await _resolve_customer_user(db, handle, c.channel, create=False)
    if not user or user.person_id != c.person_id or (not c.person_id and user.wa_id != handle):
        return None
    profile = await _existing_profile(db, request, handle, user, c.channel)
    return _glance(profile, purchases=purchases)


@router.get("/conversations/{conv_id}/commitment-history")
async def conversation_commitment_history(
    conv_id: _uuid.UUID, db: AsyncSession = Depends(get_db), agent: Agent = Depends(get_current_agent),
):
    """A staff-only history, independent of the general profile endpoint."""
    from app.core.permissions import permissions_of
    from app.services.timeline import commitment_history

    permissions = await permissions_of(db, agent)
    if not {"view_conversations", "view_orders"} <= permissions:
        raise HTTPException(status_code=403, detail="Inbox and order access required")
    conversation = await db.get(Conversation, conv_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return {"items": await commitment_history(db, conversation, include_calls="add_notes" in permissions)}


def _glance(profile: dict, *, purchases: bool = False) -> dict:
    history = profile.get("purchase_history") or {}
    reliable = (history.get("source") == "hub" and history.get("status") in {"ok", "none"}
                and history.get("complete_lookup") and history.get("unverified_numbers") == 0
                and not history.get("partial") and not history.get("truncated"))
    result = {"lead_score": profile.get("lead_score"),
              "collected": history.get("collected", []) if reliable and history["status"] == "ok" else []}
    if purchases:
        if not reliable:
            result["purchases"] = None
        else:
            from app.services.insights import order_view
            orders = [order_view(order) for order in profile.get("orders", [])]
            result["purchases"] = [
                {"number": str(order["number"]) if order["number"] else None,
                 "at": order["created_at"].isoformat() if order["created_at"] else None,
                 "amount": order["total"], "currency": str(order["currency"] or "?").upper(),
                 "hub_id": int(order["id"]) if re.fullmatch(r"[1-9][0-9]{0,15}", order["id"]) else None}
                for order in orders if order["paid"] and not order["cancelled"]
            ]
    return result


async def _existing_profile(db, request, wa_id, user, channel, *, include_hub_contact=False, include_reported=False):
    # Identity spine: gather every WhatsApp handle for this person so a *merged*
    # customer shows unified local history (two wa_ids collapse into one profile),
    # not just the requested handle's slice.
    identities: list = []
    wa_ids = [wa_id]
    if user.person_id is not None:
        identities = (await db.execute(
            select(Identity).where(Identity.person_id == user.person_id)
            .order_by(Identity.created_at)
        )).scalars().all()
        wa_handles = [i.external_id for i in identities if i.channel == "whatsapp"]
        if wa_handles:
            wa_ids = sorted(set(wa_handles) | {wa_id})

    # Match orders by handle OR by person: a Messenger/IG order is keyed on the
    # captured PHONE (which may not be a whatsapp identity yet) but carries
    # person_id — without the person match those orders were invisible here.
    order_filter = [OrderEvent.wa_id.in_(wa_ids)]
    if user.person_id is not None:
        # A phone shared by another person must not pull their attributed order
        # into this profile. Legacy rows without an owner still use the handle.
        order_filter = [and_(OrderEvent.person_id.is_(None), OrderEvent.wa_id.in_(wa_ids)),
                        OrderEvent.person_id == user.person_id]
    orders_result = await db.execute(
        select(OrderEvent).where(or_(*order_filter)).order_by(OrderEvent.created_at.desc())
    )
    orders = []
    seen_hub_orders = set()
    for order in orders_result.scalars().all():
        if order.hub_order_id and order.hub_order_id in seen_hub_orders:
            continue
        orders.append(order)
        if order.hub_order_id:
            seen_hub_orders.add(order.hub_order_id)

    conv_filter = [Conversation.wa_id.in_(wa_ids)]
    if user.person_id is not None:
        # Non-WhatsApp conversations have a null wa_id — match them by person so
        # the profile still lists the Messenger/IG/FB channel.
        conv_filter.append(Conversation.person_id == user.person_id)
    if settings.web_handoff_enabled and channel == "whatsapp" and wa_id.isascii() and wa_id.isdigit():
        from app.services.web_handoff import linked_enquiries
        linked = await linked_enquiries(db, wa_id)
        if linked:
            conv_filter.append(Conversation.id.in_({e.source_id for e in linked}))
    convs_result = await db.execute(
        select(Conversation).where(or_(*conv_filter))
    )
    conversations = convs_result.scalars().all()

    history_result = await db.execute(
        select(CustomerHistory).where(CustomerHistory.wa_id.in_(wa_ids))
        .order_by(CustomerHistory.updated_at.desc())
    )
    history = history_result.scalars().first()   # most-recent snapshot across handles

    # Pull the customer's full order history + lifetime spend from the hub (the
    # system of record across POS, web and WhatsApp). Best-effort: on any failure
    # we fall back to the local WhatsApp order_events. (Hub summary is fetched by
    # the requested handle; multi-number hub aggregation is a later slice.)
    redis = getattr(request.app.state, "redis", None)
    hub = None
    # Try EVERY phone we know for this person, not just the handle that was asked
    # for: someone who bought at the shop under another number, or who reached us
    # on Messenger and later shared their phone, still has hub purchase history —
    # it just isn't filed under this handle. First hit with real orders wins.
    hub_candidates: list[str] = []
    captured_phones = []
    for cand in [wa_id, user.phone, user.wa_id, *(i.external_id for i in identities
                                                  if i.channel == "whatsapp")]:
        if cand and is_plausible_phone(cand) and cand not in hub_candidates:
            hub_candidates.append(cand)
    if user.person_id is not None:
        active_person = await db.get(Person, user.person_id)
        pending_link = ((active_person.state or {}).get("purchase_link") or {}) if active_person else {}
        if (pending_link.get("status") == "awaiting_whatsapp" and not pending_link.get("undone")):
            from app.services import purchase_link
            if await purchase_link.pending_link_is_current(db, user.person_id, pending_link):
                number = pending_link.get("phone")
                if number and number not in hub_candidates:
                    hub_candidates.append(number)
        captured_phones = (await db.execute(
            select(Identifier).where(Identifier.person_id == user.person_id,
                                     Identifier.type == "phone")
            .order_by(Identifier.created_at)
        )).scalars().all()
        for ph in captured_phones:
            v = (ph.value or "").lstrip("+")
            if v and is_plausible_phone(v) and v not in hub_candidates:
                hub_candidates.append(v)
    # ONE READ of the shop's record for the panel and for Neema's own sales
    # context (services/purchase_history): every order under any of their
    # numbers — till, website, chat — and whether the hub could be read at all.
    from app.services import purchase_history as _ph
    purchase = await _ph.read(redis, hub_candidates)
    # Staff see the history under every number on record — and are told when
    # one of those numbers is only something the customer typed (Neema's own
    # replies use verified numbers only; services/purchase_history).
    try:
        _ok, _weak = await _ph.verified_phones(
            db, channel=("whatsapp" if is_plausible_phone(user.wa_id) else (channel or "")),
            handle=user.wa_id, person_id=user.person_id)
        _asked = {number for candidate in hub_candidates if (number := _ph.phone_key(candidate, proven=True))}
        purchase = {**purchase, "unverified_numbers": len(_asked - set(_ok))}
    except Exception:
        # Unknown ownership cannot qualify as verified purchase history.
        purchase = {**purchase, "unverified_numbers": max(1, len(hub_candidates))}
    hub = _ph.as_hub_summary(purchase)
    if hub is None:
        # the by-phone read is unavailable: the hub's customer record, as before
        for cand in hub_candidates:
            try:
                # A handle the phone library can't validate (CI/CM pre-renumbering…)
                # still resolves when WhatsApp has delivered messages from it.
                proven = (to_e164(cand) is None
                          and await whatsapp_handle_proven(db, cand))
                found = await hub_client.fetch_customer_summary(cand, redis, proven=proven)
            except Exception:
                found = None
            if found:
                hub = found
                if (found.get("total_orders") or 0) > 0:
                    break        # real purchase history — stop here

    person_state = None
    person_name = None
    parish_info = None
    previous_contact = {}
    purchase_links = []
    prior_profile = {}
    purchase_sources = []
    previous_name = None
    if user.person_id is not None:
        # Read from the original owner while the merge is active. Copying
        # address details into the survivor would leave them visible on undo.
        archived = (await db.execute(
            select(Person).where(Person.merged_into_id == user.person_id)
            .order_by(Person.merged_at.desc(), Person.id)
        )).scalars()
        for previous in archived:
            saved = previous.state or {}
            link = saved.get("purchase_link") or {}
            if link.get("status") == "linked" and not link.get("undone"):
                purchase_links.append({key: link.get(key) for key in ("phone", "order", "status", "merge_id")})
                purchase_sources.append(saved)
                previous_name = previous_name or previous.display_name
                moved_users = (link.get("moves") or {}).get("users") or []
                if moved_users:
                    shims = (await db.scalars(select(User).where(
                        User.id.in_([_uuid.UUID(key) for key in moved_users]),
                        User.person_id == user.person_id,
                    ))).all()
                    for shim in shims:
                        for field in ("email", "location"):
                            if not getattr(user, field) and getattr(shim, field):
                                previous_contact.setdefault(field, getattr(shim, field))
                for key, value in ((saved or {}).get("profile") or {}).items():
                    if value:
                        prior_profile.setdefault(key, value)
            for key, value in ((saved or {}).get("contact_details") or {}).items():
                if link.get("status") == "linked" and key == "phone" and to_e164(value) != link.get("phone"):
                    continue
                previous_contact.setdefault(key, value)
        _p = await db.get(Person, user.person_id)
        person_state = (_p.state or None) if _p is not None else None
        person_name = (_p.display_name if _p is not None else None) or previous_name
        link = (person_state or {}).get("purchase_link") or {}
        from app.services import purchase_link
        if (link.get("status") in ("awaiting_whatsapp", "review") and not link.get("undone")
                and await purchase_link.pending_link_is_current(db, user.person_id, link)):
            purchase_links.append({key: link.get(key) for key in ("phone", "order", "status", "merge_id")})
        from app.services import geography as _geo
        for saved in purchase_sources:
            person_state, _ = _geo.carry_on_merge(person_state, saved)
        if prior_profile:
            person_state = {**(person_state or {}), "profile": {
                **prior_profile, **((user.state or {}).get("profile") or {}),
                **((person_state or {}).get("profile") or {}),
            }}
        if _p is not None and getattr(_p, "parish_id", None):
            try:
                from app.models.parish import Parish
                _par = await db.get(Parish, _p.parish_id)
                if _par is not None:
                    parish_info = {"id": str(_par.id), "name": _par.name,
                                   "location": _par.location}
            except Exception:
                pass
    # The open deal (the scribe's record of what is being bought, the hold, the
    # team check) and slice 12's commitment reading — for the snapshot.
    deal, commitment = None, None
    try:
        from app.services import commitments as _cm
        from app.services.deals import open_deal_for
        if user.person_id is not None:
            deal = await open_deal_for(db, person_id=user.person_id)
        if deal is None:
            conv_ids = [c.id for c in conversations]
            if conv_ids:
                from app.models.deal import Deal
                deal = (await db.execute(select(Deal).where(
                    Deal.status == "open", Deal.conversation_id.in_(conv_ids))
                    .order_by(Deal.updated_at.desc()).limit(1))).scalar_one_or_none()
        commitment = _cm.reading(deal) if deal is not None else None
    except Exception:
        deal, commitment = None, None
    opted_out = bool(((person_state or {}).get("contact_preferences") or {}).get("opt_out"))
    profile = _build_profile(user, orders, conversations, history, hub=hub,
                             identities=identities, person_state=person_state,
                             person_name=person_name, parish=parish_info,
                             deal=deal, commitment=commitment, opted_out=opted_out,
                             purchase=purchase, captured_phones=captured_phones,
                             previous_contact=previous_contact)
    profile["purchase_links"] = purchase_links
    if not profile["phone"]:
        pending = next((link["phone"] for link in purchase_links if link["status"] == "awaiting_whatsapp"), None)
        if pending:
            profile["phone"] = pending
    if include_reported:
        from app.services import reported_contact
        profile["reported_contact"] = await reported_contact.profile_values(
            db, user.person_id, person_state, conversations, captured_phones, profile,
        )
    if include_hub_contact:
        phone_matches = purchase.get("customer_matches") or {}
        verified = {number for p in captured_phones
                    if p.source == "mpesa_payment" and p.confidence == "deterministic"
                    and (number := _ph.phone_key(p.value, proven=True))}
        for identity in identities:
            number = identity.external_id.lstrip("+")
            if (identity.channel == "whatsapp" and is_plausible_phone(number)
                    and await whatsapp_handle_proven(db, number)):
                if (canonical := _ph.phone_key(number, proven=True)):
                    verified.add(canonical)
        status, customer_id = _ph.contact_customer_match(phone_matches, verified)
        if customer_id is not None:
            matched_phones = {number for number in verified if customer_id in phone_matches[number]}
            status, contact = await hub_client.fetch_customer_contact(customer_id, matched_phones)
            profile["hub_contact"] = contact
        profile["hub_contact_status"] = status
    return profile


# ── Identity spine health (ops trust the backfill in prod) ────────────────────

@router.get("/identities/health")
async def identity_spine_health(
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Read-only integrity snapshot of the identity spine. After the migration
    runs in prod, every wa_id-keyed row should have a person_id (orphans == 0)
    and there should be exactly one whatsapp identity per distinct wa_id. Lets
    ops confirm the backfill + resolver are healthy without opening the DB."""
    from app.models.message import Message   # not imported at module scope — the
    # missing import made this endpoint 500 on every call
    orphans: dict[str, int] = {}
    for model, name in (
        (User, "users"), (Conversation, "conversations"), (Message, "messages"),
        (OrderEvent, "order_events"), (CustomerHistory, "customer_history"),
    ):
        orphans[name] = (await db.execute(
            select(func.count()).select_from(model).where(model.person_id.is_(None))
        )).scalar() or 0

    persons_total   = (await db.execute(select(func.count()).select_from(Person))).scalar() or 0
    persons_merged  = (await db.execute(
        select(func.count()).select_from(Person).where(Person.merged_into_id.isnot(None))
    )).scalar() or 0
    identities_total = (await db.execute(select(func.count()).select_from(Identity))).scalar() or 0
    wa_identities    = (await db.execute(
        select(func.count()).select_from(Identity).where(Identity.channel == "whatsapp")
    )).scalar() or 0
    identifiers_total = (await db.execute(select(func.count()).select_from(Identifier))).scalar() or 0
    active_merges = (await db.execute(
        select(func.count()).select_from(PersonMerge).where(PersonMerge.undone_at.is_(None))
    )).scalar() or 0

    total_orphans = sum(orphans.values())
    return {
        "healthy":            total_orphans == 0,
        "orphan_rows":        orphans,
        "total_orphan_rows":  total_orphans,
        "persons_total":      persons_total,
        "persons_merged":     persons_merged,
        "persons_live":       persons_total - persons_merged,
        "identities_total":   identities_total,
        "whatsapp_identities": wa_identities,
        "identifiers_total":  identifiers_total,
        "active_merges":      active_merges,
    }


# ── Identity graph (spine) ────────────────────────────────────────────────────

@router.get("/customers/{wa_id}/identities")
async def get_customer_identities(
    wa_id: str,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """The full identity graph for the person behind `wa_id`: every linked
    channel identity + the reversible merge history. Powers the panel's
    'linked identities' section and the unmerge affordance."""
    user = (await db.execute(select(User).where(User.wa_id == wa_id))).scalar_one_or_none()
    if user is None or user.person_id is None:
        raise HTTPException(status_code=404, detail="No person for this customer")

    identities = (await db.execute(
        select(Identity).where(Identity.person_id == user.person_id).order_by(Identity.created_at)
    )).scalars().all()

    identifiers = (await db.execute(
        select(Identifier).where(Identifier.person_id == user.person_id).order_by(Identifier.created_at)
    )).scalars().all()

    merges = (await db.execute(
        select(PersonMerge)
        .where(PersonMerge.primary_person_id == user.person_id)
        .order_by(PersonMerge.created_at.desc())
    )).scalars().all()

    return {
        "person_id": str(user.person_id),
        "identities": [
            {
                "channel":      i.channel,
                "external_id":  i.external_id,
                "display_name": i.display_name,
                "source":       i.source,
                "confidence":   i.confidence,
                "created_at":   i.created_at.isoformat() if i.created_at else None,
            }
            for i in identities
        ],
        "identifiers": [
            {
                "type":       idf.type,
                "value":      idf.value,
                "source":     idf.source,
                "confidence": idf.confidence,
                "created_at": idf.created_at.isoformat() if idf.created_at else None,
            }
            for idf in identifiers
        ],
        "merges": [
            {
                "id":               str(m.id),
                "secondary_wa_id":  m.secondary_wa_id,
                "moved_external_ids": m.moved_external_ids,
                "performed_by":     str(m.performed_by) if m.performed_by else None,
                "created_at":       m.created_at.isoformat() if m.created_at else None,
                "undone_at":        m.undone_at.isoformat() if m.undone_at else None,
            }
            for m in merges
        ],
    }


@router.patch("/customers/{wa_id}")
async def update_customer(
    wa_id: str,
    body: dict,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
    channel: str | None = None,
):
    # Resolve across channels (see _resolve_customer_user): this is what makes an
    # operator's edits on a Messenger/Instagram/Facebook contact actually persist,
    # instead of hitting /customers/null and silently reverting.
    user = await _resolve_customer_user(db, wa_id, channel, create=True)
    if not user:
        # Upsert semantics: the operator can add data to ANY conversation,
        # including orphan conversations that never got a user row. Requires a
        # conversation to exist (guards against typo'd ids creating junk rows).
        conv_exists = await db.execute(
            select(Conversation.id).where(
                or_(Conversation.wa_id == wa_id, Conversation.external_id == wa_id)
            )
        )
        if conv_exists.scalar_one_or_none() is None:
            raise HTTPException(status_code=404, detail="Customer not found")
        from app.services.messaging import provision_user
        user = await provision_user(db, wa_id)

    # Validate profile text, including fields that live in JSONB on the person.
    for field, limit in {**DIRECT_CONTACT_FIELDS, **CONTACT_FIELDS}.items():
        value = body.get(field)
        if value is None:
            continue
        if not isinstance(value, str) or len(value.strip()) > limit:
            raise HTTPException(status_code=422, detail=f"{field.replace('_', ' ')} must be at most {limit} characters")
        body[field] = value.strip()

    from app.services.state_lock import lock_for_write
    person = await lock_for_write(db, await db.get(Person, user.person_id)) if user.person_id else None
    user = await lock_for_write(db, user)
    if not user:
        raise HTTPException(status_code=404, detail="Customer not found")

    from app.core.countries import iso_from_text

    phone_region = body.get("country_iso") or iso_from_text(body.get("country") or "") or user.country_iso or "KE"
    for field in ("phone", "alternate_phone"):
        if body.get(field):
            number = to_e164(body[field], str(phone_region).upper()) if is_plausible_phone(body[field]) else None
            if not number:
                raise HTTPException(status_code=422, detail="Enter a full phone number with its country code")
            body[field] = number

    # Direct model fields the operator can edit.
    for field in (*DIRECT_CONTACT_FIELDS, "age", "country_iso", "flag_url"):
        if field in body and body[field] is not None:
            setattr(user, field, body[field])

    # An operator-set name is authoritative — lock it so the WhatsApp profile
    # name / AI never overwrites it. Also keep the flag consistent when the
    # operator changes the country ISO.
    if "name" in body and (body["name"] or "").strip():
        user.name_confirmed = True
        # On the name record, as staff's word: it outranks everything and is
        # replaced only by another staff edit (services/names). The channel
        # profile names stay on their identities.
        if person is not None:
            from app.services import names as _names
            await _names.record(db, person, body["name"], by="operator")
    if "country_iso" in body and body["country_iso"] and "flag_url" not in body:
        from app.core.countries import flag_url_for
        user.flag_url = flag_url_for(body["country_iso"])
    # A country typed by name, without its ISO, used to leave country_iso (and
    # so the flag and the market) unset: derive them from the name.
    if body.get("country") and not body.get("country_iso"):
        from app.core.countries import iso_from_text, flag_url_for
        _iso = iso_from_text(str(body["country"]))
        if _iso:
            user.country_iso = _iso
            user.flag_url = flag_url_for(_iso)
    # An operator's edit CONFIRMS the residence (and the city, when the
    # location names one) on the geography record (services/geography): the
    # strongest reading, so the market and the profile follow it.
    _geo_change = None
    if any(body.get(k) for k in ("country", "country_iso", "location")) and user.person_id is not None:
        from app.services import geography as _geo
        _p = await db.get(Person, user.person_id)
        _geo_change = await _geo.place(
            db, _p, _geo.operator_readings(country_iso=body.get("country_iso"),
                                           country=body.get("country"),
                                           location=body.get("location")),
            user=user)

    # State-stored fields (lead_stage, tags, notes, merged_ids)
    state = dict(user.state or {})
    # WHAT STAFF CONFIRM STAYS (services/profile_guard): a role, a ministry or
    # a location saved here is marked, and Neema's capture tools leave it alone.
    from app.services import profile_guard as _guard
    _staff_name = (getattr(agent, "name", None) or getattr(agent, "email", None) or "staff")
    _confirming = {k: body[k] for k in _guard.FIELDS if k in body and body[k] is not None}
    if _confirming:
        state = _guard.mark(state, _confirming, _staff_name)
        if "location" in _confirming and user.person_id is not None:
            from sqlalchemy.orm.attributes import flag_modified as _fm
            _pl = await db.get(Person, user.person_id)
            if _pl is not None:
                _ps = _guard.mark(_pl.state, {"location": _confirming["location"]}, _staff_name)
                if str(_confirming["location"]).strip():
                    _ps["location"] = str(_confirming["location"]).strip()[:200]
                _pl.state = _ps
                _fm(_pl, "state")
    for field in ("lead_stage", "tags", "crm_notes", "notes", "lead_source"):
        if field in body:
            key = "crm_notes" if field == "notes" else field
            if key == "crm_notes":
                # Merge, don't overwrite — a call summary appended while the
                # operator was typing must survive their save.
                state[key] = merge_notes(body.get("notes_base"), body[field],
                                         state.get("crm_notes"))
            elif key == "tags" and isinstance(body[field], list):
                # a tag a colleague takes off stays off (the automatic country
                # tag used to put it back on the next turn)
                state = _guard.tags_after_edit(state, body[field])
            else:
                state[key] = body[field]
    # An operator-set stage is authoritative — lock it so the AI won't re-advance it.
    if "lead_stage" in body:
        state["lead_stage_source"] = "manual"

    # Person-scoped role/organization (the sidebar's "who they are" fields).
    # `""` clears a field (a mis-captured role must be removable); when no person
    # row exists the edit lands on user.state so it still sticks.
    if "role" in body or "organization" in body:
        from app.agent.tools import _save_profile_fields
        applied = None
        if user.person_id is not None:
            applied = await _save_profile_fields(
                db, user.person_id, body.get("role"), body.get("organization"),
                by_staff=_staff_name)
        if applied is None:
            prof = dict(state.get("profile") or {})
            for key, limit in (("role", 100), ("organization", 200)):
                if key in body and body[key] is not None:
                    v = str(body[key]).strip()
                    if v:
                        prof[key] = v[:limit]
                    else:
                        prof.pop(key, None)
            state["profile"] = prof

    details = {key: body[key] for key in (*CONTACT_FIELDS, "email", "phone", "location")
               if body.get(key) is not None}
    if details and person is not None:
        pst = _guard.mark(person.state, details, _staff_name)
        pst["contact_details"] = {**(pst.get("contact_details") or {}), **details}
        if "delivery_location" in details:
            pst["delivery_location"] = details["delivery_location"]
        person.state = pst
    elif details:
        state["contact_details"] = {**(state.get("contact_details") or {}), **details}

    user.state = state
    await db.commit()
    if _geo_change:
        from app.services import geography as _geo
        await _geo.note(db, channel=(channel or "whatsapp"), contact=wa_id, change=_geo_change)
    return {"ok": True}


# ── Deals — the shared board's API (docs/AGENTIC_PARTNER_PLAN.md, B1/B3) ─────

@router.get("/deals")
async def list_deals(
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
    status: str = "open",
):
    """Open deals, newest activity first — what Neema currently owns, what's
    blocking each, and when she plans to act. The board renders this."""
    from app.models.deal import Deal
    q = select(Deal).order_by(Deal.updated_at.desc()).limit(200)
    if status != "all":
        q = q.where(Deal.status == status)
    rows = (await db.execute(q)).scalars().all()
    conv_ids = [d.conversation_id for d in rows if d.conversation_id]
    convs = {}
    if conv_ids:
        for c in (await db.execute(select(Conversation).where(
                Conversation.id.in_(conv_ids)))).scalars().all():
            convs[c.id] = c
    out = []
    for d in rows:
        c = convs.get(d.conversation_id)
        out.append({
            "id": str(d.id),
            "conversation_id": str(d.conversation_id) if d.conversation_id else None,
            "customer": (getattr(c, "contact_name", None) or getattr(c, "name", None)
                         or (c.wa_id if c else None) or "Unknown"),
            "wa_id": (c.wa_id or c.external_id) if c else None,
            "channel": c.channel if c else None,
            "title": d.title,
            "items": d.items_snapshot or [],
            "stage": d.stage,
            "blocking": d.blocking,
            "next_action": d.next_action,
            "guidance": d.guidance,
            "status": d.status,
            "updated_at": d.updated_at.isoformat() if d.updated_at else None,
        })
    return {"deals": out}


@router.patch("/deals/{deal_id}")
async def update_deal(
    deal_id: str,
    body: dict,
    request: Request,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """The operator's handle on a deal: guidance, blocking, next_action, stage,
    status — every field Neema reads before acting."""
    import uuid as _uuid
    from app.models.deal import Deal
    try:
        did = _uuid.UUID(deal_id)
    except ValueError:
        raise HTTPException(status_code=422, detail="Invalid deal id")
    deal = await db.get(Deal, did)
    if deal is None:
        raise HTTPException(status_code=404, detail="Deal not found")
    for field in ("guidance", "blocking", "stage", "status", "title"):
        if field in body:
            if field == "guidance" and (body[field] or "") != (deal.guidance or ""):
                try:
                    from app.agent import policy as _pol
                    await _pol.record_change(getattr(request.app.state, "redis", None), "deal guidance",
                                             getattr(agent, "name", None) or agent.id, str(body[field] or ""))
                except Exception:
                    pass
            setattr(deal, field, body[field])
    if "next_action" in body:
        deal.next_action = body["next_action"] or None
    await db.commit()
    return {"ok": True}


# ── Planned actions — Neema's initiative queue (plan B2) ─────────────────────

@router.get("/actions")
async def list_actions(
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
    status: str = "pending",
):
    """The initiative queue: what Neema plans to do and when, what awaits your
    approval, what she's already sent. `status=pending` = planned+needs_approval."""
    from app.models.agent_action import AgentAction
    from app.services.actions import hold_reason
    from app.services.quotation_intake import KIND as QUOTATION_REVIEW
    q = select(AgentAction).where(AgentAction.kind != QUOTATION_REVIEW).order_by(AgentAction.due_at).limit(200)
    if status == "pending":
        q = q.where(AgentAction.status.in_(("planned", "needs_approval")))
    elif status != "all":
        q = q.where(AgentAction.status == status)
    rows = (await db.execute(q)).scalars().all()
    return {"actions": [{
        "id": str(a.id),
        "deal_id": str(a.deal_id) if a.deal_id else None,
        "conversation_id": str(a.conversation_id) if a.conversation_id else None,
        "due_at": a.due_at.isoformat() if a.due_at else None,
        "kind": a.kind, "reason": a.reason, "draft": a.draft,
        "status": a.status, "created_by": a.created_by,
        "dedupe_key": getattr(a, "dedupe_key", None), "source": getattr(a, "source", None),
        # WHY it waits for a human (the marker the scheduler stores on reason).
        "approval_reason": hold_reason(a.reason) if a.status == "needs_approval" else None,
    } for a in rows]}


@router.post("/actions/{action_id}/approve")
async def approve_action(
    action_id: str,
    request: Request,
    body: dict | None = None,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """One tap: send this follow-up now (optionally with an edited draft)."""
    import uuid as _uuid
    from app.models.agent_action import AgentAction
    from app.models.conversation import Conversation
    from app.services import actions as act
    try:
        aid = _uuid.UUID(action_id)
    except ValueError:
        raise HTTPException(status_code=422, detail="Invalid action id")
    action = await db.get(AgentAction, aid)
    if action is None:
        raise HTTPException(status_code=404, detail="Action not found")
    if action.status not in act.PENDING:
        raise HTTPException(status_code=409, detail=f"Action is {action.status}")
    conv = (await db.get(Conversation, action.conversation_id)
            if action.conversation_id else None)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation gone")
    if action.kind == "payment_reminder":
        from app.services import staff_memory
        if staff_memory.holds_payment_reminders(await staff_memory.current(db, conv)):
            raise HTTPException(status_code=409, detail="Review the customer memory and clear its payment reminder hold first")
    before = action.status
    # Claim it before the slow part: of two taps (or a tap and the
    # scheduler), exactly one sends; a veto that landed first wins.
    if not await act.claim(db, action, act.PENDING):
        await db.refresh(action)
        raise HTTPException(status_code=409, detail=f"Action is {action.status}")
    redis = getattr(request.app.state, "redis", None)
    try:
        text = ((body or {}).get("draft") or action.draft or "").strip()
        if not text:
            text = await act._compose_follow_up(db, redis, conv, action.reason or "follow up")
        if not text:
            raise HTTPException(status_code=500, detail="Could not compose the message")
        if action.kind == "payment_reminder" and staff_memory.holds_payment_reminders(await staff_memory.current(db, conv)):
            raise HTTPException(status_code=409, detail="Review the customer memory and clear its payment reminder hold first")
        await act._send(db, redis, conv, text)
    except Exception:
        # Nothing went out (_send raises only when delivery failed): the action
        # goes back to where it was, to be sent, reworded or vetoed.
        try:
            await db.rollback()
        except Exception:
            pass
        await act.finish(db, action, before)
        raise
    await act.finish(db, action, "sent", draft=text)
    return {"ok": True, "sent": text}


@router.post("/actions/{action_id}/veto")
async def veto_action(
    action_id: str,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    import uuid as _uuid
    from app.models.agent_action import AgentAction
    try:
        aid = _uuid.UUID(action_id)
    except ValueError:
        raise HTTPException(status_code=422, detail="Invalid action id")
    from app.services import actions as act
    action = await db.get(AgentAction, aid)
    if action is None:
        raise HTTPException(status_code=404, detail="Action not found")
    # Only a pending action can be vetoed — one already sent (or being sent)
    # must not be relabelled "vetoed" and vanish from the record.
    if not await act.claim(db, action, act.PENDING, "vetoed"):
        await db.refresh(action)
        raise HTTPException(status_code=409, detail=f"Action is {action.status}")
    return {"ok": True}


# ── Custom pipeline stages ────────────────────────────────────────────────────
# Operator-added stage labels that render between Proposal and Won in every
# pipeline view. The canonical stages stay fixed (the AI classifier and lead
# signals reason about them); customs are manual-only waypoints.

PIPELINE_CANONICAL = {"new", "contacted", "qualified", "proposal",
                      "negotiation", "won", "lost"}
PIPELINE_CUSTOM_MAX = 4
PIPELINE_LABEL_MAX = 18


@router.get("/settings/pipeline-stages")
async def get_pipeline_stages(
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    import json as _json
    from app.services.app_settings import get_value
    raw = await get_value(db, "pipeline_custom_stages")
    try:
        stages = _json.loads(raw) if raw else []
    except Exception:
        stages = []
    return {"stages": [s for s in stages if isinstance(s, str) and s.strip()]}


@router.put("/settings/pipeline-stages")
async def put_pipeline_stages(
    body: dict,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Replace the custom stage list. Admin-only — it reshapes every pipeline."""
    import json as _json
    if not (getattr(agent, "is_superuser", False) or str(agent.role) in ("admin", "AgentRole.admin")):
        raise HTTPException(status_code=403, detail="Admin only")
    from app.services.app_settings import set_value
    raw_stages = body.get("stages")
    if not isinstance(raw_stages, list):
        raise HTTPException(status_code=422, detail="stages must be a list")
    cleaned: list[str] = []
    for s in raw_stages:
        label = str(s or "").strip()[:PIPELINE_LABEL_MAX]
        slug = label.lower()
        if not label or slug in PIPELINE_CANONICAL or slug in [c.lower() for c in cleaned]:
            continue
        cleaned.append(label)
    if len(cleaned) > PIPELINE_CUSTOM_MAX:
        raise HTTPException(status_code=422,
                            detail=f"At most {PIPELINE_CUSTOM_MAX} custom stages")
    await set_value(db, "pipeline_custom_stages", _json.dumps(cleaned))
    return {"ok": True, "stages": cleaned}


# ── Standing orders (docs/AGENTIC_PARTNER_PLAN.md, Phase E) ───────────────────

@router.get("/settings/directives")
async def get_operator_directives(
    request: Request,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    from app.services.app_settings import get_directives, DIRECTIVES_MAX_CHARS
    redis = getattr(request.app.state, "redis", None)
    return {"directives": await get_directives(db, redis),
            "max_chars": DIRECTIVES_MAX_CHARS}


@router.put("/settings/directives")
async def put_operator_directives(
    body: dict,
    request: Request,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Standing orders Neema reads before every reply. Admin-only — this steers
    the whole sales floor."""
    if not (getattr(agent, "is_superuser", False) or str(agent.role) in ("admin", "AgentRole.admin")):
        raise HTTPException(status_code=403, detail="Admin only")
    from app.services.app_settings import set_directives
    redis = getattr(request.app.state, "redis", None)
    val = await set_directives(db, redis, str(body.get("directives") or ""),
                               updated_by=agent.id)
    return {"ok": True, "directives": val}


# ── Team translation switch (services/translate.py) ──────────────────────────

@router.get("/settings/translation")
async def get_translation_setting(
    request: Request,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """The reading glass's switch, and what it has actually cost.

    The spend is read from the same `ai_usage` rows the translator writes on
    every call (node="translate"), so the number beside the switch is the real
    bill rather than an estimate — which is the only honest way to answer
    "should I leave this on?".
    """
    from datetime import datetime, timedelta, timezone
    from app.models.ai_usage import AiUsage
    from app.services.app_settings import (get_translate_enabled,
                                           _default_translate_enabled)

    redis = getattr(request.app.state, "redis", None)
    enabled = await get_translate_enabled(db, redis)

    spend = 0.0
    calls = 0
    try:
        since = datetime.now(timezone.utc) - timedelta(days=30)
        row = (await db.execute(
            select(func.coalesce(func.sum(AiUsage.cost_usd), 0), func.count())
            .where(AiUsage.node == "translate", AiUsage.created_at >= since))).one()
        spend, calls = float(row[0] or 0), int(row[1] or 0)
    except Exception:
        pass                                # a metrics hiccup must not hide the switch
    return {"enabled": enabled,
            "default": _default_translate_enabled(),
            "spend_30d_usd": round(spend, 4),
            "calls_30d": calls}


@router.put("/settings/translation")
async def put_translation_setting(
    body: dict,
    request: Request,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Turn the team's translation on or off. Admin-only: it spends money and
    it changes what every operator sees under every foreign message."""
    if not (getattr(agent, "is_superuser", False) or str(agent.role) in ("admin", "AgentRole.admin")):
        raise HTTPException(status_code=403, detail="Admin only")
    if "enabled" not in body or not isinstance(body.get("enabled"), bool):
        raise HTTPException(status_code=422, detail="enabled must be true or false")
    from app.services.app_settings import set_translate_enabled
    redis = getattr(request.app.state, "redis", None)
    enabled = await set_translate_enabled(db, redis, bool(body["enabled"]),
                                          updated_by=agent.id)
    return {"ok": True, "enabled": enabled}


# ── Audit read-outs (Stage 8): the trace and the prompt inputs, admin-only ───

def _admin_only(agent) -> None:
    if not (getattr(agent, "is_superuser", False) or str(agent.role) in ("admin", "AgentRole.admin")):
        raise HTTPException(status_code=403, detail="Admin only")


@router.get("/outreach/trace")
async def outreach_trace_view(
    handle: str,
    request: Request,
    days: int = 14,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Why did Neema message this customer — or not? The read-only trace
    (jobs/outreach_trace.collect) for one number, external id or conversation
    id: the thread with each outbound row's origin and delivery status, every
    planned action in every status, the deal's holds and team checks, the
    person's preferences, the redis guards. Admin-only; nothing is written."""
    _admin_only(agent)
    from app.jobs.outreach_trace import collect
    days = max(1, min(int(days or 14), 90))
    out = await collect(db, getattr(request.app.state, "redis", None), handle.strip(), days)
    if out is None:
        raise HTTPException(status_code=404, detail="No conversation for that handle")
    return out


@router.get("/settings/prompt-inputs")
async def prompt_inputs_view(
    request: Request,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """What the dashboard feeds into every live turn beside the prompt file:
    the standing orders, the approved learned rules, the house voice — with
    their sizes and caps — and the size of the assembled base prompt. Admin-only.
    Lets an auditor compare the prompt the model receives with the file."""
    _admin_only(agent)
    from app.agent.prompt import build_system_prompt
    from app.services.app_settings import (DIRECTIVES_MAX_CHARS, get_directives, get_house_voice,
                                           get_learned_rules)
    redis = getattr(request.app.state, "redis", None)
    directives = await get_directives(db, redis)
    learned = await get_learned_rules(db, redis)
    house = await get_house_voice(db, redis)
    base = build_system_prompt(country_iso="KE", currency="KES")
    return {
        "directives": {"text": directives, "chars": len(directives), "cap": DIRECTIVES_MAX_CHARS},
        "learned_rules": {"text": learned, "chars": len(learned), "cap": 1800 - DIRECTIVES_MAX_CHARS},
        "house_voice": {"text": house, "chars": len(house), "cap": None},
        "base_prompt": {"chars": len(base), "approx_tokens": len(base) // 4},
    }


# ── Outbound communication control (services/actions.py, Stage 5) ───────────

@router.get("/settings/outreach")
async def get_outreach_setting(
    request: Request,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """The rollout control for unprompted messages: shadow or enforce, and the
    rules enforced while still in shadow — with the environment default and
    the last two days' tally beside it, so the switch is flipped on evidence."""
    from app.services import outreach_log
    from app.services.app_settings import (OUTREACH_RULE_LABELS, OUTREACH_RULES,
                                           _default_outreach_control, get_outreach_control)
    redis = getattr(request.app.state, "redis", None)
    ctrl = await get_outreach_control(db, redis)
    tally = {}
    try:
        tally = {"today": await outreach_log._tally(redis, outreach_log._day_key(0)) if redis is not None else {},
                 "yesterday": await outreach_log._tally(redis, outreach_log._day_key(1)) if redis is not None else {}}
    except Exception:
        pass
    return {"mode": ctrl["mode"], "enforced_rules": ctrl["rules"],
            "rules": [{"id": r, "label": OUTREACH_RULE_LABELS[r]} for r in OUTREACH_RULES],
            "default": _default_outreach_control(), **tally}


@router.put("/settings/outreach")
async def put_outreach_setting(
    body: dict,
    request: Request,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Change the mode and/or the enforced rules. Admin-only: it decides which
    unprompted messages customers stop receiving."""
    if not (getattr(agent, "is_superuser", False) or str(agent.role) in ("admin", "AgentRole.admin")):
        raise HTTPException(status_code=403, detail="Admin only")
    from app.services.app_settings import OUTREACH_MODES, OUTREACH_RULES, set_outreach_control
    body = body or {}
    mode = body.get("mode")
    rules = body.get("enforced_rules")
    if mode is None and rules is None:
        raise HTTPException(status_code=422, detail="give mode and/or enforced_rules")
    if mode is not None and mode not in OUTREACH_MODES:
        raise HTTPException(status_code=422, detail=f"mode must be one of {', '.join(OUTREACH_MODES)}")
    if rules is not None and (not isinstance(rules, list) or any(r not in OUTREACH_RULES for r in rules)):
        raise HTTPException(status_code=422, detail=f"enforced_rules may hold {', '.join(OUTREACH_RULES)}")
    redis = getattr(request.app.state, "redis", None)
    ctrl = await set_outreach_control(db, redis, mode=mode, rules=rules, updated_by=agent.id)
    return {"ok": True, "mode": ctrl["mode"], "enforced_rules": ctrl["rules"]}


# ── The offer running now (services/promotions) ──────────────────────────────

@router.get("/settings/offer")
async def get_offer(
    request: Request,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """The declared offer, whether it is live today, and how Neema states it."""
    from app.services import promotions as promo
    from app.services.app_settings import get_value

    redis = getattr(request.app.state, "redis", None)
    stored = promo.parse(await get_value(db, promo.CAMPAIGN_KEY))
    live = await promo.active_campaign(db, redis)
    return {"campaign": stored,
            "running": bool(live),
            "says": promo.describe(live),
            "max_percent": promo.MAX_PERCENT}


@router.put("/settings/offer")
async def put_offer(
    body: dict,
    request: Request,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Declare the offer, or end it by sending `{"campaign": null}`.

    Admin-only: this gives away margin on every quote until its end date.
    """
    if not (getattr(agent, "is_superuser", False) or str(agent.role) in ("admin", "AgentRole.admin")):
        raise HTTPException(status_code=403, detail="Admin only")
    from app.services import promotions as promo
    redis = getattr(request.app.state, "redis", None)
    try:
        c = await promo.set_campaign(db, redis, body.get("campaign"), updated_by=agent.id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return {"ok": True, "campaign": c, "running": promo.is_running(c),
            "says": promo.describe(c)}


# ── Rule proposals (plan D4) — the weekly distillation, owner-approved ───────

@router.get("/settings/proposals")
async def list_proposals(
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    import json as _json
    from app.services.app_settings import get_value
    raw = await get_value(db, "rule_proposals")
    try:
        proposals = _json.loads(raw) if raw else []
    except Exception:
        proposals = []
    return {"proposals": proposals,
            "learned_rules": await get_value(db, "learned_rules")}


@router.post("/settings/proposals/{idx}/{verdict}")
async def judge_proposal(
    idx: int,
    verdict: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Approve moves the rule into learned_rules (injected into Neema's prompt
    within minutes); reject just marks it. Admin-only."""
    import json as _json
    if verdict not in ("approve", "reject"):
        raise HTTPException(status_code=422, detail="verdict must be approve|reject")
    if not (getattr(agent, "is_superuser", False) or str(agent.role) in ("admin", "AgentRole.admin")):
        raise HTTPException(status_code=403, detail="Admin only")
    from app.services.app_settings import get_value, set_value, LEARNED_CACHE
    raw = await get_value(db, "rule_proposals")
    try:
        proposals = _json.loads(raw) if raw else []
    except Exception:
        proposals = []
    if not (0 <= idx < len(proposals)):
        raise HTTPException(status_code=404, detail="No such proposal")
    proposals[idx]["status"] = "approved" if verdict == "approve" else "rejected"
    await set_value(db, "rule_proposals", _json.dumps(proposals))
    if verdict == "approve":
        rules = await get_value(db, "learned_rules")
        rules = (rules + "\n- " + proposals[idx]["rule"]).strip()
        # Keep the NEWEST rules when the block is full (audit, 2026-11-05: the
        # old `[:1200]` kept the oldest text, so a new approval was silently
        # cut the moment the block filled). Whole lines only.
        from app.services.learned_rules import keep_newest
        rules = keep_newest(rules, 1200)
        await set_value(db, "learned_rules", rules)
        try:
            from app.agent import policy as _pol
            await _pol.record_change(getattr(request.app.state, "redis", None), "learned rule approved",
                                     getattr(agent, "name", None) or agent.id, proposals[idx]["rule"])
        except Exception:
            pass
        redis = getattr(request.app.state, "redis", None)
        if redis is not None:
            try:
                await redis.set(LEARNED_CACHE, rules, ex=300)
            except Exception:
                pass
    return {"ok": True}


# ── Merge profiles ────────────────────────────────────────────────────────────

@router.get("/customers/{wa_id}/merge_suggestions")
async def merge_suggestions(
    wa_id: str,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
    channel: str | None = None,
):
    """Duplicate-profile candidates for the Merge panel, from evidence the system
    already holds: a shared phone, a shared email, or the same full name (with
    country agreement when both are known) on another profile.

    Suggestions are operator-confirmed. Only DETERMINISTIC evidence merges
    automatically elsewhere (a Messenger customer sharing their phone →
    capture_contact; a wa.me ref click-through → reconcile_waref)."""
    user = await _resolve_customer_user(db, wa_id, channel, create=False)
    if not user:
        raise HTTPException(status_code=404, detail="Customer not found")

    def _digits(s: str | None) -> str:
        return re.sub(r"\D", "", s or "")

    my_phones = {d for d in (
        _digits(user.phone),
        _digits(user.wa_id) if is_plausible_phone(user.wa_id) else "",
    ) if len(d) >= 9}
    my_email = (user.email or "").strip().lower()
    my_name = (user.name or "").strip()

    cands: dict[str, dict] = {}

    def _consider(u: User, evidence: str, strong: bool) -> None:
        if u.id == user.id:
            return
        if user.person_id and u.person_id and u.person_id == user.person_id:
            return                       # already the same person — linked, not a duplicate
        if (u.state or {}).get("merged_into"):
            return
        e = cands.setdefault(str(u.id), {
            "merge_with": u.wa_id,
            "name": u.name,
            "phone": u.phone or (u.wa_id if is_plausible_phone(u.wa_id) else None),
            "country": u.country,
            "channel_hint": "whatsapp" if is_plausible_phone(u.wa_id) else "social",
            "evidence": [],
            "strength": "possible",
        })
        if evidence not in e["evidence"]:
            e["evidence"].append(evidence)
        if strong:
            e["strength"] = "strong"

    # a) Shared phone — exact digits or a matching 9-digit national tail.
    for d in my_phones:
        tail = d[-9:]
        rows = (await db.execute(select(User).where(or_(
            User.wa_id == d,
            User.phone.in_([d, f"+{d}"]),
            User.wa_id.like(f"%{tail}"),
            User.phone.like(f"%{tail}"),
        )).limit(10))).scalars().all()
        for u in rows:
            ud = _digits(u.phone) or _digits(u.wa_id)
            if ud and (ud == d or ud.endswith(tail)):
                _consider(u, f"Same phone ····{tail[-4:]}", True)

    # b) Shared email.
    if my_email:
        rows = (await db.execute(select(User).where(
            func.lower(User.email) == my_email).limit(5))).scalars().all()
        for u in rows:
            _consider(u, "Same email", True)

    # c) Same full name on another profile (first names alone are noise); when
    #    both countries are known they must agree.
    # A name only suggests a match when it is a person's name: two customers
    # whose profiles both read "John 14:14" or "Grace Ministries" are not the
    # same human. (Only ever a suggestion; nothing merges on a name.)
    from app.services import names as _names
    if len(my_name) >= 5 and " " in my_name and _names.is_personal(my_name):
        rows = (await db.execute(select(User).where(
            func.lower(User.name) == my_name.lower()).limit(8))).scalars().all()
        for u in rows:
            if u.country_iso and user.country_iso and u.country_iso != user.country_iso:
                continue
            _consider(u, "Same name" + (" + country" if u.country_iso and user.country_iso else ""), False)

    out = sorted(cands.values(),
                 key=lambda c: (c["strength"] != "strong", c["name"] or ""))[:5]
    return {"suggestions": out}


@router.post("/customers/{wa_id}/merge")
async def merge_customers(
    wa_id: str,
    body: dict,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
    channel: str | None = None,
):
    """
    Merge `merge_with` (secondary) into the primary `wa_id` profile — a REAL,
    reversible, person-level merge:
    - Moves the secondary's identities onto the primary's person and refreshes
      the person_id on the secondary's conversations, messages, orders and
      history (via app/services/merge.py).
    - Copies any missing scalar fields secondary → primary and unions tags.
    - Records the merge in `person_merges` so it can be undone (see /unmerge).
    - Marks the secondary via state["merged_into"] so it drops out of the leads
      list, and appends it to the primary's state["merged_ids"] (UI contract).
    Precision-first: this is an operator-confirmed action, never automatic.
    """
    from app.services.identity import resolve_person_id_for_wa_id
    from app.services.merge import merge_persons

    merge_with = body.get("merge_with", "").strip()
    if not merge_with or merge_with == wa_id:
        raise HTTPException(status_code=422, detail="Invalid merge_with value")

    # Resolve both sides across channels (id / wa_id / PSID·IGSID) so a Messenger
    # or Instagram profile can be merged, not just WhatsApp numbers.
    primary   = await _resolve_customer_user(db, wa_id, channel, create=False)
    secondary = await _resolve_customer_user(db, merge_with, None, create=False)

    if not primary:
        raise HTTPException(status_code=404, detail="Primary customer not found")
    if not secondary:
        raise HTTPException(status_code=404, detail="Secondary customer not found")
    if primary.id == secondary.id:
        raise HTTPException(status_code=422, detail="Cannot merge a profile into itself")

    # Canonical handles for the audit / state bookkeeping (the typed identifier
    # may have been a UUID or a channel handle; the stored wa_id is the key both
    # the merge audit and unmerge look up by).
    pk, sk = primary.wa_id, secondary.wa_id

    # Merge missing fields from secondary → primary
    for field in ("name", "email", "phone", "location", "age"):
        if not getattr(primary, field) and getattr(secondary, field):
            setattr(primary, field, getattr(secondary, field))

    # Merge tags
    p_state = dict(primary.state or {})
    s_state = dict(secondary.state or {})
    p_tags = set(p_state.get("tags", []))
    s_tags = set(s_state.get("tags", []))
    p_state["tags"] = list(p_tags | s_tags)

    # Record merged id (canonical secondary handle, so the unmerge chip resolves)
    merged = p_state.get("merged_ids", [])
    if sk not in merged:
        merged.append(sk)
    p_state["merged_ids"] = merged
    primary.state = p_state

    # Mark secondary as merged
    s_state["merged_into"] = pk
    secondary.state = s_state

    # ── The real merge: move identities + re-point history onto the primary ───
    # Ensure both sides carry a person_id (backfill/resolver should guarantee it;
    # provision defensively for any pre-spine orphan).
    if primary.person_id is None:
        primary.person_id = await resolve_person_id_for_wa_id(db, pk)
    if secondary.person_id is None:
        secondary.person_id = await resolve_person_id_for_wa_id(db, sk)
    await db.flush()

    merge_id = None
    if primary.person_id != secondary.person_id:
        audit = await merge_persons(
            db, primary.person_id, secondary.person_id,
            performed_by=agent.id, primary_wa_id=pk, secondary_wa_id=sk,
        )
        merge_id = str(audit.id)

    await db.commit()
    return {"ok": True, "merged": sk, "into": pk, "merge_id": merge_id}


@router.post("/customers/{wa_id}/unmerge")
async def unmerge_customer(
    wa_id: str,
    body: dict,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
    channel: str | None = None,
):
    """Reverse a prior merge of `merge_with` into `wa_id`: move the secondary's
    identities + history back to their own person and restore it to the leads
    list. Reversible-by-audit — the inverse of POST /customers/{wa_id}/merge."""
    from app.services.merge import unmerge, latest_active_merge

    if body.get("merge_id"):
        from app.core.permissions import permissions_of
        if not {"edit_crm", "view_orders"} <= await permissions_of(db, agent):
            raise HTTPException(status_code=403, detail="CRM edit and order access required")
        try:
            merge_id = _uuid.UUID(str(body["merge_id"]))
        except ValueError:
            raise HTTPException(status_code=422, detail="Invalid merge id")
        primary = await _resolve_customer_user(db, wa_id, channel, create=False)
        audit = await db.get(PersonMerge, merge_id)
        if (primary is None or audit is None or audit.undone_at is not None
                or audit.primary_person_id != primary.person_id):
            raise HTTPException(status_code=404, detail="No active merge for this customer")
        secondary = await db.get(Person, audit.secondary_person_id)
        link = (secondary.state or {}).get("purchase_link") if secondary else None
        if not link or link.get("merge_id") != str(audit.id):
            raise HTTPException(status_code=404, detail="No active purchase link")
        from app.services.purchase_link import lock_phone
        await lock_phone(db, link.get("phone"))
        audit = await db.get(PersonMerge, merge_id, with_for_update=True, populate_existing=True)
        secondary = await db.get(Person, audit.secondary_person_id, with_for_update={"key_share": True},
                                 populate_existing=True)
        if audit.undone_at is not None or secondary.merged_into_id != primary.person_id:
            raise HTTPException(status_code=409, detail="Purchase link changed")
        try:
            await unmerge(db, audit, undone_by=agent.id)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        await db.commit()
        return {"ok": True, "merge_id": str(audit.id)}

    merge_with = (body.get("merge_with") or "").strip()
    if not merge_with or merge_with == wa_id:
        raise HTTPException(status_code=422, detail="Invalid merge_with value")

    # Resolve both sides to their canonical wa_ids (the merge audit is keyed by
    # them), so unmerge works from any channel handle the same way merge does.
    primary   = await _resolve_customer_user(db, wa_id, channel, create=False)
    secondary = await _resolve_customer_user(db, merge_with, None, create=False)
    pk = primary.wa_id if primary else wa_id
    sk = secondary.wa_id if secondary else merge_with
    if pk == sk:
        raise HTTPException(status_code=422, detail="Invalid merge_with value")

    audit = await latest_active_merge(db, pk, sk)
    if audit is None:
        raise HTTPException(status_code=404, detail="No active merge to undo for this pair")

    await unmerge(db, audit, undone_by=agent.id)

    # Restore the UI/state bookkeeping.
    if primary is not None:
        p_state = dict(primary.state or {})
        p_state["merged_ids"] = [m for m in p_state.get("merged_ids", []) if m != sk]
        primary.state = p_state
    if secondary is not None:
        s_state = dict(secondary.state or {})
        s_state.pop("merged_into", None)
        secondary.state = s_state

    await db.commit()
    return {"ok": True, "unmerged": sk, "from": pk}


# ── AI cost dashboard ─────────────────────────────────────────────────────────

@router.get("/ai-cost")
async def ai_cost(
    days: int = 30,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Token spend by model over the last `days` — so cost optimizations can
    be measured. Rows come from the agent's own usage log (ai_usage)."""
    from app.services.messaging import ai_cost_summary
    return await ai_cost_summary(db, days=max(1, min(days, 365)))


# ── Leads pipeline ────────────────────────────────────────────────────────────

@router.get("/leads")
async def list_leads(
    stage: str | None = None,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Returns all users formatted as CRM leads, optionally filtered by stage."""
    users_result = await db.execute(select(User).order_by(User.updated_at.desc()))
    users = users_result.scalars().all()

    # Persons that were merged away (tombstoned). Covers both operator merges and
    # deterministic reconciler auto-merges — the latter don't touch user state, so
    # the spine tombstone is the authoritative "this is a duplicate" signal.
    tombstoned = set((await db.execute(
        select(Person.id).where(Person.merged_into_id.isnot(None))
    )).scalars().all())

    # The same inputs the panel scores from (services/insights.score_inputs),
    # gathered in bulk: orders by handle OR person, conversations by handle OR
    # person (a Messenger thread has no wa_id), identities for the reachable
    # phone, the person's state for the cart and the role. The list used to
    # read orders and conversations by wa_id alone with a user-only phone
    # check, so the same customer ranked differently here and in the panel.
    from collections import defaultdict
    from app.services import insights as _ins
    from app.services.lead_signals import normalise_stage
    live = [u for u in users
            if not (u.state or {}).get("merged_into") and u.person_id not in tombstoned]
    person_ids = {u.person_id for u in live if u.person_id is not None}
    wa_ids = {u.wa_id for u in live if u.wa_id}
    orders_by_wa, orders_by_person = defaultdict(list), defaultdict(list)
    for o in (await db.execute(select(OrderEvent).where(or_(
            OrderEvent.wa_id.in_(wa_ids or {"-"}),
            OrderEvent.person_id.in_(person_ids or {_uuid.uuid4()}))))).scalars().all():
        orders_by_wa[o.wa_id].append(o)
        if o.person_id is not None:
            orders_by_person[o.person_id].append(o)
    convs_by_wa, convs_by_person = defaultdict(list), defaultdict(list)
    for c in (await db.execute(select(Conversation).where(or_(
            Conversation.wa_id.in_(wa_ids or {"-"}),
            Conversation.person_id.in_(person_ids or {_uuid.uuid4()}))))).scalars().all():
        if c.wa_id:
            convs_by_wa[c.wa_id].append(c)
        if c.person_id is not None:
            convs_by_person[c.person_id].append(c)
    idents_by_person = defaultdict(list)
    for i in (await db.execute(select(Identity).where(
            Identity.person_id.in_(person_ids or {_uuid.uuid4()})))).scalars().all():
        idents_by_person[i.person_id].append(i)
    persons = {p.id: p for p in (await db.execute(select(Person).where(
        Person.id.in_(person_ids or {_uuid.uuid4()})))).scalars().all()}

    leads = []
    for user in live:
        state = user.state or {}
        lead_stage = normalise_stage(state.get("lead_stage", "new"))
        if stage and lead_stage != stage:
            continue

        def _dedupe(rows):
            seen, out = set(), []
            for r in rows:
                if r.id not in seen:
                    seen.add(r.id)
                    out.append(r)
            return out
        orders = _dedupe(orders_by_wa.get(user.wa_id, []) + orders_by_person.get(user.person_id, []))
        convs = _dedupe(convs_by_wa.get(user.wa_id, []) + convs_by_person.get(user.person_id, []))
        channels = list({getattr(c, "channel", "whatsapp") or "whatsapp" for c in convs})
        lead_person_state = None
        if user.person_id in persons:
            lead_person_state = persons[user.person_id].state or None
        inputs = _ins.score_inputs(user=user, orders=orders, conversations=convs,
                                   identities=idents_by_person.get(user.person_id, []),
                                   person_state=lead_person_state)
        lead_score = _compute_lead_score(user, **inputs)
        total_spent = sum(float(o.subtotal or 0) for o in orders)
        order_count = len(orders)
        money = _ins.spend(orders)
        rhythm, tier = _paid_customer_signals(orders, complete=False)

        leads.append({
            "id":           str(user.id),
            "wa_id":        user.wa_id,
            "name":         user.name,
            "phone":        user.phone or (user.wa_id if is_plausible_phone(user.wa_id) else None),
            "email":        user.email,
            "location":     user.location,
            "lead_stage":   lead_stage,
            "lead_score":   lead_score,
            "tier":         tier["tier"],
            "tier_label":   tier["tier_label"],
            "tags":         state.get("tags", []),
            "channels":     channels,
            "total_orders": order_count,
            "total_spent":  total_spent,
            "paid_orders":  money["paid_orders"],
            "paid_spent":   money["paid_total"],
            "unpaid_orders": money["unpaid_orders"],
            "open_order":   bool(money["open_order"]),
            "buying_rhythm": rhythm,
            "last_seen_at": user.last_message_at.isoformat() if user.last_message_at else None,
            "notes":        state.get("crm_notes"),
        })

    from app.core.permissions import permissions_of
    if "view_orders" not in await permissions_of(db, agent):
        for lead in leads:
            for field in ("total_spent", "paid_spent", "buying_rhythm"):
                lead.pop(field, None)
    # Sort by lead_score desc
    leads.sort(key=lambda l: l["lead_score"], reverse=True)
    return leads


@router.patch("/leads/{wa_id}")
async def update_lead(
    wa_id: str,
    body: dict,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
    channel: str | None = None,
):
    # The Leads page keys rows on the User id (UUID), not wa_id — and a Messenger
    # lead has no wa_id anyway. Resolve across id / wa_id / channel handle so a
    # stage/tag/notes change actually persists instead of 404-ing.
    user = await _resolve_customer_user(db, wa_id, channel, create=False)
    if not user:
        raise HTTPException(status_code=404, detail="Lead not found")

    state = dict(user.state or {})
    if "lead_stage" in body:
        state["lead_stage"] = body["lead_stage"]
        state["lead_stage_source"] = "manual"  # operator override locks the AI out
    if "tags" in body:
        state["tags"] = body["tags"]
    if "notes" in body:
        state["crm_notes"] = merge_notes(body.get("notes_base"), body["notes"],
                                         state.get("crm_notes"))

    user.state = state
    await db.commit()
    return {"ok": True}

# ── Made-to-order production enquiries ────────────────────────────────────────
# A public measurement-form submission lands as a ProductionEnquiry (status=new),
# flagged in the inbox. A colleague reviews it and pushes it to the hub in one
# tap — the point where a real production order (and price/payment) is created.

from app.models.production_enquiry import ProductionEnquiry


def _enq_json(e: ProductionEnquiry) -> dict:
    return {
        "id":               str(e.id),
        "created_at":       e.created_at.isoformat() if e.created_at else None,
        "product_name":     e.product_name,
        "product_slug":     e.product_slug,
        "customer_name":    e.customer_name,
        "phone":            e.phone,
        "measurements":     e.measurements or {},
        "notes":            e.notes,
        "location":         e.location,
        "status":           e.status,
        "hub_order_id":     e.hub_order_id,
        "hub_order_number": e.hub_order_number,
        "pushable":         bool(e.status == "new" and e.hub_product_id),
    }


def _measurement_notes(e: ProductionEnquiry) -> str:
    parts = [f"{k}: {v}" for k, v in (e.measurements or {}).items() if str(v).strip()]
    body = "; ".join(parts)
    tail = []
    if e.notes:
        tail.append(f"Notes: {e.notes}")
    if e.location:
        tail.append(f"Delivery: {e.location}")
    joined = " | ".join(p for p in [body, *tail] if p)
    return joined or "Confirm measurements with the customer."


@router.get("/production/conversation/{conv_id}")
async def get_conversation_enquiry(
    conv_id: str,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """The most recent made-to-order enquiry for a conversation (for the inbox
    Push-to-production affordance). {enquiry: null} when there is none."""
    try:
        cid = _uuid.UUID(conv_id)
    except (ValueError, TypeError):
        return {"enquiry": None}
    e = (await db.execute(
        select(ProductionEnquiry)
        .where(ProductionEnquiry.conversation_id == cid)
        .order_by(ProductionEnquiry.created_at.desc()).limit(1)
    )).scalars().first()
    return {"enquiry": _enq_json(e) if e else None}


@router.post("/production/{enquiry_id}/push")
async def push_production(
    enquiry_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Create the hub production order from a reviewed enquiry. Idempotent — a
    second call returns the already-created order rather than duplicating it."""
    try:
        eid = _uuid.UUID(enquiry_id)
    except (ValueError, TypeError):
        raise HTTPException(status_code=404, detail="Enquiry not found")
    e = await db.get(ProductionEnquiry, eid)
    if not e:
        raise HTTPException(status_code=404, detail="Enquiry not found")
    if e.status == "pushed":
        return {"ok": True, "already": True, "hub_order_id": e.hub_order_id,
                "hub_order_number": e.hub_order_number}
    if not e.hub_product_id:
        raise HTTPException(status_code=422,
                            detail="This enquiry has no linked hub product — create the order in the hub manually.")

    # Hub price is authoritative; pass it so the order isn't zero-value.
    redis = getattr(request.app.state, "redis", None)
    unit_price = None
    try:
        catalog = await hub_client.fetch_hub_catalog(redis)
        p = next((x for x in catalog if x.get("hub_product_id") == e.hub_product_id), None)
        if p and not p.get("catalogue_stale"):
            unit_price = p.get("price_kes")
    except Exception:
        pass

    from app.services import checkout as _checkout
    proven = (to_e164(e.phone) is None
              and await whatsapp_handle_proven(db, e.phone))
    try:
        result = await hub_client.create_production_order(
            wa_id=e.phone or "",
            first_name=(e.customer_name or "").split(" ")[0],
            country_iso=e.country_iso,
            hub_product_id=e.hub_product_id,
            product_name=e.product_name or "",
            quantity=1,
            unit_price=unit_price,
            production_notes=_measurement_notes(e),
            proven=proven,
            # one enquiry, one hub order: a double-click or a retry after a
            # lost answer sends the same id (services/checkout)
            client_request_id=_checkout.derived_request_id("enquiry", e.id),
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Hub rejected the order: {exc}")

    e.status = "pushed"
    e.hub_order_id = result.get("order_id")
    e.hub_order_number = result.get("order_number")
    await db.commit()
    return {"ok": True, "hub_order_id": e.hub_order_id, "hub_order_number": e.hub_order_number,
            "total_amount": result.get("total_amount"), "currency_code": result.get("currency_code")}


@router.post("/production/{enquiry_id}/decline")
async def decline_production(
    enquiry_id: str,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Dismiss an enquiry that won't go to production."""
    try:
        eid = _uuid.UUID(enquiry_id)
    except (ValueError, TypeError):
        raise HTTPException(status_code=404, detail="Enquiry not found")
    e = await db.get(ProductionEnquiry, eid)
    if e and e.status == "new":
        e.status = "declined"
        await db.commit()
    return {"ok": True}


# ── Attribution: which source/post actually drives leads and revenue ─────────

@router.get("/attribution")
async def attribution(
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Revenue-by-source rollup for the data-driven Bethany House.

    Joins the three places a lead's origin lands — `users.state.lead_source`
    (the WhatsApp set_lead_source tool), `persons.state.lead_source/source_post`
    (the waref comment→WhatsApp bridge), and Meta identities'
    `raw_profile.source_post` (comment capture) — against hub orders
    (OrderEvent, via person_id or wa_id). Orders with no known origin are
    reported honestly as `unattributed`, never silently dropped. Aggregated in
    Python: these tables are small at Bethany House scale, and the JSONB paths
    differ per store, so this beats a thicket of dialect-specific SQL.
    """
    users = (await db.execute(select(User))).scalars().all()
    persons = (await db.execute(
        select(Person).where(Person.merged_into_id.is_(None)))).scalars().all()
    idents = (await db.execute(
        select(Identity).where(Identity.channel.in_(("messenger", "facebook", "instagram")))
    )).scalars().all()
    orders = (await db.execute(
        select(OrderEvent).where(OrderEvent.hub_order_id.isnot(None)))).scalars().all()

    # person_id -> (source, post) — most-specific origin wins.
    origin: dict = {}
    for p in persons:
        st = p.state or {}
        if st.get("source_post") or st.get("lead_source"):
            origin[p.id] = (st.get("lead_source") or "facebook", st.get("source_post"))
    for i in idents:
        post = (i.raw_profile or {}).get("source_post")
        if post and i.person_id not in origin:
            origin[i.person_id] = (i.channel, post)
    wa_person: dict = {}
    for u in users:
        if u.person_id is not None:
            wa_person[u.wa_id] = u.person_id
        src = (u.state or {}).get("lead_source")
        if src and u.person_id is not None and u.person_id not in origin:
            origin[u.person_id] = (src, None)

    buckets: dict = {}

    def _bucket(key):
        return buckets.setdefault(key, {
            "source": key[0], "post": key[1],
            "leads": 0, "orders": 0, "revenue": 0.0, "paid_revenue": 0.0,
        })

    for pid, key in origin.items():
        _bucket(key)["leads"] += 1

    unattributed = {"orders": 0, "revenue": 0.0, "paid_revenue": 0.0}
    for o in orders:
        pid = o.person_id or wa_person.get(o.wa_id)
        try:
            amount = float(o.hub_total if o.hub_total is not None else o.subtotal or 0)
        except (TypeError, ValueError):
            amount = 0.0
        key = origin.get(pid)
        target = _bucket(key) if key else unattributed
        target["orders"] += 1
        target["revenue"] += amount
        if (o.payment_status or "") == "paid":
            target["paid_revenue"] += amount

    rows = sorted(buckets.values(),
                  key=lambda b: (b["revenue"], b["leads"]), reverse=True)

    # Human-readable post titles: the comment capture already stored each post's
    # caption on messages.comment_context — surface "Doctoral gown reel" instead
    # of a raw graph id. Best-effort, one query for just the posts on the board.
    post_ids = {r["post"] for r in rows if r["post"]}
    if post_ids:
        try:
            from app.models.message import Message
            ctxs = (await db.execute(
                select(Message.comment_context)
                .where(Message.comment_context.isnot(None)).limit(500)
            )).scalars().all()
            titles = {}
            for c in ctxs:
                pid, title = (c or {}).get("post_id"), (c or {}).get("title")
                if pid in post_ids and title and pid not in titles:
                    titles[pid] = title
            for r in rows:
                r["post_title"] = titles.get(r["post"])
        except Exception:
            for r in rows:
                r["post_title"] = None
    else:
        for r in rows:
            r["post_title"] = None

    return {
        "sources": rows,
        "unattributed": unattributed,
        "totals": {
            "leads": sum(b["leads"] for b in rows),
            "orders": sum(b["orders"] for b in rows) + unattributed["orders"],
            "revenue": sum(b["revenue"] for b in rows) + unattributed["revenue"],
        },
    }


# ── Unmet demand ──────────────────────────────────────────
# What customers asked for that we could NOT sell them. The most valuable data the
# shop generates and, until now, the only data it threw away: real requests, in the
# customer's own words, from people who wanted to pay. Answers "what should we
# stock or make next?" with evidence rather than instinct.

@router.get("/demand")
async def demand_report(
    days: int = 30,
    limit: int = 25,
    kind: str | None = None,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    """Most-wanted things we don't have, ranked by how many DIFFERENT people asked.

    `kind`: no_match (searched, nothing found) · out_of_catalogue (escalated to a
    human) · sourcing_gap (sold, but the hub couldn't cover it). Omit for all.
    """
    from app.services import demand as demand_svc
    rows = await demand_svc.top_demand(db, days=days, limit=limit, kind=kind)
    return {
        "days": days,
        "kind": kind,
        "items": rows,
        "totals": {
            "distinct_requests": len(rows),
            "people": sum(r["people"] for r in rows),
        },
    }


# ── Parish accounts ───────────────────────────────────────
# The institution behind the individuals: who our biggest CHURCH customers are,
# with every member's orders rolled up. The priest, the secretary and the choir
# master are three contacts — one buyer.

@router.get("/parishes")
async def parish_report(
    limit: int = 50,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    from app.models.parish import Parish
    parishes = (await db.execute(select(Parish))).scalars().all()
    out = []
    for p in parishes:
        people = (await db.execute(
            select(Person).where(Person.parish_id == p.id,
                                 Person.merged_into_id.is_(None)))).scalars().all()
        pids = [x.id for x in people]
        members = len(pids)
        if not pids:
            out.append({"id": str(p.id), "name": p.name, "location": p.location,
                        "members": 0, "orders": 0, "spent": 0.0})
            continue
        users = (await db.execute(
            select(User).where(User.person_id.in_(pids)))).scalars().all()
        wa_ids = [u.wa_id for u in users if u.wa_id]
        orders = []
        if wa_ids:
            orders = (await db.execute(
                select(OrderEvent).where(OrderEvent.wa_id.in_(wa_ids)))).scalars().all()
        out.append({
            "id": str(p.id), "name": p.name, "location": p.location,
            "members": members,
            "orders": len(orders),
            "spent": float(sum(float(o.subtotal or 0) for o in orders)),
        })
    out.sort(key=lambda r: (r["spent"], r["orders"], r["members"]), reverse=True)
    return {"parishes": out[:max(1, min(limit, 200))]}

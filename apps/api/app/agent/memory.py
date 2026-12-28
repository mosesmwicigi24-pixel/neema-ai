"""Cross-conversation customer memory for the Tier 2 agent.

Stored as a capped list of short, durable facts (preferences, church, sizing…)
in a JSONB `state` column — on the **User** for WhatsApp (the historical home,
`users.state["agent_memory"]`) and on the identity's **Person** for Meta
channels (`persons.state["agent_memory"]`), which have no User row. Keying Meta
memory on the person means it survives a Messenger↔WhatsApp merge and a repeat
Messenger buyer is remembered instead of treated as new every time. Also
surfaces a one-line summary of past hub orders (by wa_id for WhatsApp, by
person for Meta) so the agent sells like it remembers them.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.models.order_event import OrderEvent
from app.models.person import Person, Identity
from app.models.user import User

_KEY = "agent_memory"
_AT_KEY = "agent_memory_at"      # fact (lower-cased) → the day it was noted or last confirmed
_MAX_FACTS = 20


async def _load_user(db: AsyncSession, wa_id: str, *, lock: bool = False) -> User | None:
    stmt = select(User).where(User.wa_id == wa_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return (await db.execute(stmt)).scalar_one_or_none()


async def _load_store(db: AsyncSession, key: str, channel: str = "whatsapp",
                      *, lock: bool = False):
    """The ORM object whose JSONB `state` owns this customer's memory:
    the User for WhatsApp, the identity's Person for Meta channels.
    Returns None when the contact doesn't resolve (memory then no-ops).

    `lock=True` is for a writer. `state` is one document with many owners
    (crm_notes, call_note_ids, the cart…) rewritten whole, so the row stays
    locked until the caller commits AND is re-read: sessions run
    expire_on_commit=False, so a row this session already holds would otherwise
    keep its old state, lock or no lock."""
    if channel == "whatsapp":
        return await _load_user(db, key, lock=lock)
    ident = (await db.execute(
        select(Identity).where(Identity.channel == channel,
                               Identity.external_id == key)
    )).scalar_one_or_none()
    if ident is None:
        return None
    if lock:
        return await db.get(Person, ident.person_id, with_for_update=True,
                            populate_existing=True)
    return await db.get(Person, ident.person_id)


def read_memory(state: dict | None) -> list[str]:
    facts = (state or {}).get(_KEY)
    return facts if isinstance(facts, list) else []


def _noted_on(state: dict | None) -> dict[str, str]:
    """{fact (lower-cased): YYYY-MM-DD} — when each fact was noted or last
    confirmed. Empty for rows written before the dates existed."""
    at = (state or {}).get(_AT_KEY)
    return {str(k): str(v) for k, v in at.items()} if isinstance(at, dict) else {}


def _union(facts: list[str], more: list[str]) -> list[str]:
    """`facts` then whatever in `more` is not already there — compared the
    way the writer compares (case-insensitive, stripped), so two homes never
    show the same fact twice."""
    seen = {f.strip().lower() for f in facts}
    out = list(facts)
    for f in more:
        k = f.strip().lower()
        if k and k not in seen:
            seen.add(k)
            out.append(f)
    return out


def _merge(facts: list[str], fact: str) -> list[str]:
    """Append `fact` unless it's already present (case-insensitive), then cap
    the list to the most recent `_MAX_FACTS`, dropping the oldest first."""
    fact = fact.strip()
    if not fact:
        return facts
    if any(f.strip().lower() == fact.lower() for f in facts):
        return facts
    merged = facts + [fact]
    return merged[-_MAX_FACTS:]


async def get_memory(db: AsyncSession, wa_id: str, channel: str = "whatsapp") -> list[str]:
    store = await _load_store(db, wa_id, channel)
    return read_memory(store.state if store else None)


async def add_fact(db: AsyncSession, wa_id: str, fact: str, channel: str = "whatsapp") -> list[str]:
    store = await _load_store(db, wa_id, channel, lock=True)
    if store is None:
        return []
    state = dict(store.state or {})
    facts = _merge(read_memory(state), fact)
    state[_KEY] = facts
    # When each fact was noted (W5-3, 2026-11-06): a size or a parish told a
    # year ago is not the same evidence as one told last week — the model
    # is shown the date and can confirm instead of assuming. Re-stating a
    # fact refreshes its date; dates of facts that fell off the cap go too.
    at = dict(state.get(_AT_KEY) or {})
    k = fact.strip().lower()
    if k:
        at[k] = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    keep = {f.strip().lower() for f in facts}
    state[_AT_KEY] = {f: d for f, d in at.items() if f in keep}
    store.state = state
    # JSONB columns need an explicit reassignment to be flagged dirty.
    flag_modified(store, "state")
    await db.commit()
    return facts


async def _recent_orders_summary(db: AsyncSession, wa_id: str, limit: int = 3,
                                 person_id=None) -> list[str]:
    """Best-effort: swallow errors so a turn never fails just because the
    order-history lookup couldn't be served (mirrors the usage-logging
    best-effort pattern in runtime.run_turn). WhatsApp orders key on wa_id;
    a Meta contact's orders are found via their person (stamped on OrderEvent),
    so a merged Messenger↔WhatsApp customer shows one history."""
    try:
        where = (OrderEvent.person_id == person_id) if person_id is not None else (
            OrderEvent.wa_id == wa_id)
        rows = (await db.execute(
            select(OrderEvent)
            .where(where, OrderEvent.hub_order_id.isnot(None))
            .order_by(OrderEvent.created_at.desc()).limit(limit)
        )).scalars().all()
    except Exception:
        return []
    lines = []
    for row in rows:
        number = row.hub_order_number or row.id
        total = row.hub_total if row.hub_total is not None else row.subtotal
        currency = row.hub_currency or row.currency
        when = ""
        try:
            if row.created_at:
                when = f" ({row.created_at.strftime('%d %b %Y')})"
        except Exception:
            when = ""
        # The BASKET is the intelligence: what this customer buys TOGETHER is
        # how Neema knows what belongs with today's order (wafers travel with
        # divai and cups) and what will need replenishing next.
        names = []
        for it in (row.items or [])[:6]:
            n = (it.get("name") or it.get("product") or "").strip()
            if not n:
                continue
            q = it.get("qty") or it.get("quantity")
            names.append(n + (f" ×{q}" if q and q not in (1, "1") else ""))
        basket = "; ".join(names)
        lines.append(f"{number}{when} — {currency} {total}"
                     + (f" — {basket}" if basket else ""))
    return lines


HUB_ORDERS_TTL = 300          # seconds a customer's hub order lines are reused
HUB_ORDERS_WAIT = 3.0         # a reply never waits longer than this on the hub


def _hub_order_lines(orders: list, limit: int = 3) -> list[str]:
    """The hub's orders for this customer, as the same short lines the local
    mirror gave — newest first; shop, website and chat orders alike."""
    def when_of(o):
        return str(o.get("created_at") or "")
    lines = []
    for o in sorted([o for o in (orders or []) if isinstance(o, dict)], key=when_of, reverse=True)[:limit]:
        if str(o.get("status") or "").lower() in ("cancelled", "canceled"):
            continue
        day = ""
        try:
            from datetime import datetime as _dt
            day = f" ({_dt.fromisoformat(when_of(o).replace('Z', '+00:00')).strftime('%d %b %Y')})"
        except Exception:
            day = ""
        names = []
        for it in (o.get("items") or [])[:6]:
            n = str(it.get("name") or "").strip()
            if not n:
                continue
            q = it.get("qty") or it.get("quantity")
            names.append(n + (f" ×{q}" if q and q not in (1, "1") else ""))
        total = o.get("total") if o.get("total") is not None else o.get("subtotal")
        basket = "; ".join(names)
        lines.append(f"{o.get('order_number') or o.get('id')}{day} — "
                     f"{o.get('currency_code') or ''} {total}".rstrip()
                     + (f" — {basket}" if basket else ""))
    return lines


async def _hub_orders_summary(redis, wa_id: str, limit: int = 3) -> list[str] | None:
    """THE HUB IS THE RECORD OF WHAT A CUSTOMER BOUGHT (owner, 2026-11-16).
    The AI used to read Neema's own mirror, which holds only orders placed in
    chat: a customer who also buys at the shop or on the website looked new.
    The staff panel already reads the hub; this is the same read. None when
    the hub cannot say (not configured, unreachable, slow) — the caller then
    uses the local mirror; [] when the hub knows them and they have no orders."""
    import asyncio
    import json
    from app.core import hub_client
    from app.core.config import settings
    from app.core.phone import is_plausible_phone
    if not (settings.hub_api_token and wa_id and is_plausible_phone(wa_id)):
        return None
    key = f"hub:customer_orders_lines:{wa_id}"
    if redis is not None:
        try:
            hit = await redis.get(key)
            if hit:
                got = json.loads(hit)
                return got if isinstance(got, list) else None
        except Exception:
            pass
    try:
        summary = await asyncio.wait_for(hub_client.fetch_customer_summary(wa_id, redis),
                                         timeout=HUB_ORDERS_WAIT)
    except Exception:
        return None
    if summary is None:
        return None                     # unknown to the hub, or the hub did not answer
    lines = _hub_order_lines(summary.get("orders") or [], limit)
    if redis is not None:
        try:
            await redis.set(key, json.dumps(lines), ex=HUB_ORDERS_TTL)
        except Exception:
            pass
    return lines


async def _purchase_history(db: AsyncSession, redis, wa_id: str, channel: str, store, *, staff_update_at=None) -> dict | None:
    """The shop's record of this customer's purchases — read ONLY under a
    number proven to be theirs (services/purchase_history.verified_phones):
    what is said in a reply must be this person's history, not that of
    whoever owns a number someone typed. None when there is nothing to ask
    the hub with (it is not configured, or no number at all is on record),
    in which case the caller uses Neema's own mirror as it always did."""
    import asyncio
    from app.core.config import settings
    from app.services import purchase_history as _ph
    if not settings.hub_api_token:
        return None
    try:
        person_id = (getattr(store, "person_id", None) if not isinstance(store, Person)
                     else store.id)
        verified, unverified = await _ph.verified_phones(db, channel=channel, handle=wa_id,
                                                         person_id=person_id)
    except Exception:
        return None
    if not verified:
        return _ph._empty(_ph.UNVERIFIED, "no verified number") if unverified else None
    try:
        options = {"min_read_at": staff_update_at} if staff_update_at else {}
        history = await asyncio.wait_for(_ph.read(redis, verified, **options), timeout=HUB_ORDERS_WAIT)
        if staff_update_at and history.get("status") == _ph.OK:
            match, _ = _ph.contact_customer_match(history.get("customer_matches") or {}, set(verified))
            if match != "matched":
                return _ph._empty(_ph.UNAVAILABLE, "Hub customer match is incomplete or ambiguous")
        return history
    except Exception:
        return _ph._empty(_ph.UNAVAILABLE, "the hub did not answer in time")


async def build_memory_context(db: AsyncSession, redis, wa_id: str, user: User | None = None,
                               channel: str = "whatsapp", *, staff_update_at=None) -> str | None:
    """Return a short block combining stored facts + a past-orders summary, or
    None if there's nothing worth telling the model about this customer yet.

    `user` may be passed in when the caller already loaded it (e.g.
    `runtime.run_turn`) to avoid a redundant query; otherwise the store (User
    for WhatsApp, the identity's Person for Meta) is fetched here.
    """
    store = user if (user is not None and channel == "whatsapp") else (
        await _load_store(db, wa_id, channel))
    facts = read_memory(getattr(store, "state", None) if store else None)
    when = _noted_on(getattr(store, "state", None) if store else None)   # fact → day noted
    if channel == "whatsapp" and store is not None and getattr(store, "person_id", None):
        # A customer who started on Messenger carries facts on their PERSON
        # (merged across by the waref/phone link) — surface them here so the
        # WhatsApp conversation continues where Messenger left off.
        person = await db.get(Person, store.person_id)
        pfacts = read_memory(person.state if person else None)
        facts = _union(facts, pfacts)
        when = {**_noted_on(person.state if person else None), **when}
    elif isinstance(store, Person):
        # The other direction (W7-5, 2026-11-06): a customer who started on
        # WhatsApp carries facts on their USER row — surface them on
        # Messenger/Instagram so that thread continues where WhatsApp left
        # off. Best-effort: a failed lookup leaves the person's own facts.
        try:
            u = (await db.execute(
                select(User).where(User.person_id == store.id)
                .order_by(User.updated_at.desc()).limit(1)       # the newest, when a merge left two
            )).scalar_one_or_none()
            ufacts = read_memory(getattr(u, "state", None) if u is not None else None)
            facts = _union(facts, ufacts)
            when = {**_noted_on(getattr(u, "state", None) if u is not None else None), **when}
        except Exception:
            pass
    person_id = store.id if (channel != "whatsapp" and isinstance(store, Person)) else None
    # The hub's record first (shop, website and chat orders); Neema's own
    # mirror only when the hub cannot say.
    # THREE ANSWERS, NEVER TWO (services/purchase_history): the shop's record
    # has purchases, has none, or could not be read. Only the first two say
    # anything about whether this is a returning customer.
    if staff_update_at is None:
        history = await _purchase_history(db, redis, wa_id, channel, store)
    else:
        history = await _purchase_history(db, redis, wa_id, channel, store, staff_update_at=staff_update_at)
    orders = None
    if history is None or history.get("status") in ("unavailable", "unverified"):
        # the hub was not asked, or could not say: Neema's own mirror of the
        # orders placed in chat
        orders = await _recent_orders_summary(db, wa_id, person_id=person_id)
    # Sizes already on file — so a returning customer is never re-measured. Read
    # through the measurements service (person-first), not `store`, so figures taken
    # on the website or Messenger surface on WhatsApp too.
    sizes = ""
    try:
        from app.agent import measurements as mm
        sizes = mm.describe(await mm.get_measurements(db, wa_id, channel))
    except Exception:
        sizes = ""
    # Their parish — the institutional buyer behind this individual contact.
    parish_line = ""
    try:
        pid = getattr(store, "person_id", None) if channel == "whatsapp" else (
            store.id if isinstance(store, Person) else None)
        if pid is not None:
            from app.services.parish import parish_of_person
            p = await parish_of_person(db, pid)
            if p is not None:
                parish_line = f"Parish: {p.name}" + (f" ({p.location})" if p.location else "")
    except Exception:
        parish_line = ""
    if not facts and not orders and not sizes and not parish_line and history is None:
        return None

    parts = []
    if history is not None:
        from app.services import purchase_history as _ph
        bought = _ph.verified_purchases(history)
        if bought:
            # Lead with the relationship — on PAID purchases only.
            parts.append(f"RETURNING CUSTOMER — {len(bought)} paid purchase(s) on the shop's record. "
                         "Greet them like the familiar friend they are (karibu tena), "
                         "never like a stranger.")
        parts.append("\n".join(_ph.context_lines(history, include_refunds=bool(staff_update_at))))
        if orders and history.get("status") in ("unavailable", "unverified"):
            parts.append("Orders they placed with you in chat (your own record — whether they were "
                         "paid is not known here):\n" + "\n".join(f"- {o}" for o in orders))
        orders = None
    if orders:
        # Lead with the relationship: being remembered is the cheapest luxury
        # we can offer, and the greeting should carry it ("karibu tena"), not
        # bury it under facts.
        parts.append(f"RETURNING CUSTOMER — {len(orders)} past order(s) on file. "
                     "Greet them like the familiar friend they are (karibu tena), "
                     "never like a stranger.")
    if parish_line:
        parts.append(parish_line)
    if facts:
        parts.append("Known facts (with the day each was noted — confirm an old one "
                     "rather than assume it still holds):\n"
                     + "\n".join(f"- {f}" + (f" (noted {d})" if (d := when.get(f.strip().lower())) else "")
                                 for f in facts))
    if sizes:
        parts.append("Measurements on file: " + sizes +
                     "\n(Confirm these instead of asking again — "
                     "\"same measurements as last time?\")")
    if orders:
        parts.append("Past orders (most recent first — note what they buy TOGETHER):\n"
                     + "\n".join(f"- {o}" for o in orders))
    return "\n\n".join(parts)

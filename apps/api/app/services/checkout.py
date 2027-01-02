"""A checkout that is safe to try twice.

The failure (review, 2026-11-30): `create_order` sent the cart to the hub with
nothing that named the attempt. If the hub saved the order and its answer was
lost — a timeout, a dropped line, a restart before Neema wrote the answer
down — the next try made a second order and reserved the stock twice. The one
guard was a Redis key written AFTER success, so it covered none of those; and
because it was keyed on the cart's contents alone, a customer who really did
buy the same things again within six hours was handed the old order back.

So every confirmed checkout is a row (`models/checkout_attempt`) written and
committed BEFORE the hub is called, carrying the `client_request_id` the hub
dedupes on:

  * the same cart again, while that attempt has no recorded answer → the SAME
    id is sent (the hub returns the order it already made);
  * two submissions at once → one row (a unique index on the open attempt);
    the second waits for the first's answer and returns it;
  * the answered attempt asked for again with nothing new from the customer →
    the recorded answer, no call at all;
  * the customer has written since the last one was placed and confirms the
    same things → a NEW purchase, a new id.

Storage is behind `_store` so the order tool's unit tests (which run on fake
sessions) can keep an in-memory one; production and the database tests use
Postgres, in sessions of their own on the caller's engine, so a lost race
never rolls back the caller's work.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import uuid
from collections import Counter
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from datetime import datetime, timedelta, timezone

_log = logging.getLogger("neema.checkout")

PENDING, PLACED, REFUSED, SUPERSEDED = "pending", "placed", "refused", "superseded"

LEASE_S = 75.0          # longer than the hub call and its one retry
WAIT_S = 30.0           # how long a second submission waits for the first's answer
POLL_S = 0.5
REPLAY_DAYS = 7         # how far back an answered attempt is found again
RETRY_PAUSE_S = 1.0     # before the one same-id retry after an unknown outcome


def now() -> datetime:
    return datetime.now(timezone.utc)


def new_request_id() -> str:
    return str(uuid.uuid4())


def derived_request_id(*parts) -> str:
    """A request id that is the same every time for the same source record —
    for a checkout whose own durable row already exists (a WhatsApp cart
    order's session)."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "neema:checkout:" + "|".join(str(p) for p in parts)))


def clean_delivery(raw) -> dict:
    """The confirmed delivery details, as the order tool was given them:
    only known keys, trimmed, empty ones dropped. The RECIPIENT is whoever
    receives the parcel — never assumed to be the buyer."""
    if not isinstance(raw, dict):
        return {}
    out = {}
    for k in ("method", "recipient_name", "recipient_phone", "address", "town", "country"):
        v = " ".join(str(raw.get(k) or "").split())
        if v:
            out[k] = v[:200]
    m = out.get("method", "").lower()
    if m:
        out["method"] = "pickup" if m.startswith(("pick", "collect")) else "delivery"
    return out


def delivery_words(delivery: dict, *, buyer_name: str = "", buyer_phone: str = "") -> str:
    """One line for the hub order's notes — the channel that already reaches
    the workshop and the rider. Says who RECEIVES it and who BOUGHT it."""
    d = delivery or {}
    if not d:
        return ""
    if d.get("method") == "pickup" and not any(d.get(k) for k in ("recipient_name", "address", "town")):
        return "Collection: pickup"
    to = ", ".join(x for x in (d.get("recipient_name"), d.get("recipient_phone")) if x)
    where = ", ".join(x for x in (d.get("address"), d.get("town"), d.get("country")) if x)
    head = "Collection by" if d.get("method") == "pickup" else "Deliver to"
    line = f"{head}: " + " — ".join(x for x in (to, where) if x)
    buyer = ", ".join(x for x in (buyer_name, buyer_phone) if x)
    if d.get("recipient_name") and buyer:
        line += f" (parcel recipient; the buyer is {buyer})"
    return line


def fingerprint(buyer_phone: str, items: list, currency: str = "", delivery: dict | None = None) -> str:
    """What the customer said yes to: the lines, the currency and where it
    goes. Order-free; a changed recipient is a different checkout."""
    lines = sorted(f"{i.get('sku') or ''}|{str(i.get('name') or '').lower()}|"
                   f"{i.get('qty') or i.get('quantity') or 1}|{i.get('unit_price') or ''}"
                   for i in (items or []))
    d = delivery or {}
    where = "|".join(f"{k}={str(d[k]).lower()}" for k in sorted(d))
    raw = "\n".join([str(buyer_phone), str(currency or "").upper(), where, *lines])
    return hashlib.sha1(raw.encode()).hexdigest()[:32]


# ── what the hub's answer must agree with ────────────────────────────────────

def expected_ratio(pushed: dict) -> float:
    """What share of the list total the hub is expected to charge, given the
    promised discount Neema put on the covered stock lines (the hub applies
    the percentage to its own price). 1.0 when nothing was discounted."""
    full = charged = 0.0
    for line in list(pushed.get("lines") or []) + list(pushed.get("production_lines") or []):
        try:
            amount = float(line.get("unit_price") or 0) * float(line.get("quantity") or 1)
        except (TypeError, ValueError):
            continue
        full += amount
        pct = 0.0
        if line.get("discount_type") == "percent":
            try:
                pct = float(line.get("discount_value") or 0)
            except (TypeError, ValueError):
                pct = 0.0
        charged += amount * (1 - min(max(pct, 0.0), 100.0) / 100.0)
    return (charged / full) if full > 0 else 1.0


def _line_id(line: dict) -> tuple[str, str]:
    return str(line.get("product_id") or ""), str(line.get("variant_id") or "")


def quote_for_cart(lines: list[dict], quote: list[dict], currency: str) -> list[dict]:
    """Use the quoted terms only for the customer’s selected lines."""
    if any(row.get("product_id") and row.get("currency") != currency for row in quote):
        return []
    quoted = {
        (_line_id(row), row["quantity"]): row for row in quote
        if row.get("product_id") and row.get("currency") == currency
    }
    matched = [quoted.pop((_line_id(row), row["quantity"]), None) for row in lines]
    # A comparison explicitly contains alternatives. A priced basket instead
    # means every line was offered together and cannot be silently shortened.
    if not all(matched) or any(not row.get("comparison_option") for row in quoted.values()):
        return []
    return matched


def check_order_lines(expected: list[dict], pushed: dict, *, quote_prices: bool) -> str | None:
    """Check what Hub saved, including its effective price after line discounts."""
    saved = pushed.get("hub_order_items")
    if not isinstance(saved, list) or not saved:
        return "unreadable"

    def summarize(lines: list[dict], *, hub: bool) -> tuple[Counter, Counter]:
        counts, values = Counter(), Counter()
        for line in lines:
            key = _line_id(line)
            qty = int(line["quantity"])
            unit = Decimal(str(line["unit_price"]))
            if not key[0] or qty < 1 or Decimal(str(line["quantity"])) != qty or not unit.is_finite() or unit < 0:
                raise ValueError("invalid order line")
            if hub:
                net = unit * qty - Decimal(str(line["discount_amount"]))
            else:
                pct = discounts.get(key, Decimal(0))
                net = unit * qty * (Decimal(1) - pct / Decimal(100))
            counts[key] += qty
            values[key] += int((net * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
        return counts, values

    try:
        discounts = {
            _line_id(line): Decimal(str(line["discount_value"]))
            for line in pushed.get("lines") or []
            if not quote_prices and line.get("discount_type") == "percent"
        }
        expected_counts, expected_values = summarize(expected, hub=False)
        saved_counts, saved_values = summarize(saved, hub=True)
    except (AttributeError, InvalidOperation, KeyError, OverflowError, TypeError, ValueError):
        return "unreadable"
    if expected_counts != saved_counts:
        return "items"
    if expected_values != saved_values:
        return "line_prices"
    return None


def verify_total(accepted_total, accepted_currency: str, hub_total, hub_currency, *,
                 ratio: float = 1.0) -> dict | None:
    """None when the hub's order is what the customer accepted; otherwise why
    not — {kind: 'currency' | 'amount' | 'unreadable', accepted, hub, …}.

    The payable currency must BE the accepted one: an order the hub recorded
    in another currency is never payable through the link Neema hands out,
    whatever the two figures convert to (second review, 2026-11-30 — a USD
    quote must never release a KES checkout link). In the same currency the
    totals may differ by rounding only.
    """
    acc_ccy = str(accepted_currency or "").upper()
    hub_ccy = str(hub_currency or "").upper()
    try:
        acc = float(accepted_total)
        hub = float(hub_total)
    except (TypeError, ValueError):
        return {"kind": "unreadable",
                "accepted": {"total": accepted_total, "currency": acc_ccy},
                "hub": {"total": hub_total, "currency": hub_ccy or None}}
    out = {"accepted": {"total": acc, "currency": acc_ccy}, "hub": {"total": hub, "currency": hub_ccy}}
    if not hub_ccy:
        return {**out, "kind": "unreadable"}
    if hub_ccy != acc_ccy:
        return {**out, "kind": "currency"}
    r = ratio if 0 < ratio <= 1 else 1.0
    expected = acc * r
    tol = 1.0 if abs(r - 1.0) < 1e-9 else max(1.0, 0.005 * expected)
    if abs(hub - expected) < tol:
        return None
    return {**out, "kind": "amount", "expected": round(expected, 2),
            "difference": round(hub - expected, 2)}


# ── the hub's own rule for who is billed in what ─────────────────────────────

HOME_COUNTRY, HOME_CURRENCY = "KE", "KES"


def billing(buyer_country: str | None, agreed_currency: str | None) -> dict:
    """What to ask the hub for, by ITS rule (bethany-house
    `SellableCurrency`, read at 51b91b5): a customer in Kenya — or with no
    country — is billed in shillings and a `currency_code` is REFUSED; a
    customer abroad is billed in their country's own currency when the books
    carry it, else US dollars, unless a `currency_code` names another
    sellable one; shillings abroad need a written reason.

    {"country", "currency_code"} to send, or {"refuse": why} when the hub
    cannot bill this customer in the currency they agreed — nothing is sent
    then, so no order exists in a currency nobody accepted."""
    country = (buyer_country or "").strip().upper() or None
    ccy = (agreed_currency or HOME_CURRENCY).strip().upper()
    abroad = bool(country) and country != HOME_COUNTRY
    if not abroad:
        if ccy != HOME_CURRENCY:
            return {"refuse": "home_country_foreign_currency", "country": country, "currency": ccy}
        return {"country": country, "currency_code": None}
    if ccy == HOME_CURRENCY:
        # a customer abroad billed in shillings is a person's decision, with a reason
        return {"refuse": "abroad_home_currency", "country": country, "currency": ccy}
    return {"country": country, "currency_code": ccy}


# ── storage ──────────────────────────────────────────────────────────────────

class Conflict(Exception):
    """Another submission opened this customer's attempt first."""


_FIELDS = ("id", "client_request_id", "channel", "store_key", "person_id", "buyer_phone",
           "fingerprint", "state", "accepted_total", "accepted_currency", "delivery", "request",
           "result", "hub_order_id", "hub_order_number", "review", "tries", "last_error",
           "lease_until", "created_at", "updated_at", "completed_at")


def _plain(row) -> dict:
    out = {k: getattr(row, k) for k in _FIELDS}
    if out.get("accepted_total") is not None:
        out["accepted_total"] = float(out["accepted_total"])
    return out


_CONFIRM_TOTAL_RE = re.compile(
    r"\?|\b(?:confirm|accept|proceed|agree|go ahead|happy to|ready to|"
    r"thibitisha|kubali|endelea|confirmer|accepter|confirmar|aceitar)\b", re.IGNORECASE)


def confirmation_after_total(rows, total, currency: str) -> tuple[bool, list[str]]:
    """Read only the newest unanswered turn after an exact, currency-bearing total."""
    from app.agent.review import amount_claims
    from app.models.message import MsgDirection

    try:
        expected = Decimal(str(total))
    except (InvalidOperation, ValueError):
        return False, []
    if not expected.is_finite() or expected <= 0 or not currency:
        return False, []
    words = []
    for direction, text, raw_meta in rows:
        if direction == MsgDirection.inbound:
            if not words and not text:
                return False, []
            words.append(str(text or ""))
            continue
        delivery = (raw_meta or {}).get("delivery") or {}
        if not text or delivery.get("status") in ("unknown", "failed"):
            return False, []
        if not _CONFIRM_TOTAL_RE.search(text):
            return False, []
        shown = any(
            claim["fam"] == currency.upper() and claim["role"] == "total"
            and Decimal(str(claim["v"])) == expected
            for claim in amount_claims(text, [])
        )
        return shown, words if shown else []
    return False, []


class PgStore:
    """Postgres, each call in a session of its own on the caller's engine."""

    @staticmethod
    def _session(db):
        from sqlalchemy.ext.asyncio import AsyncSession
        return AsyncSession(db.bind, expire_on_commit=False)

    async def open_pending(self, db, channel: str, key: str) -> dict | None:
        from sqlalchemy import select
        from app.models.checkout_attempt import CheckoutAttempt as A
        async with self._session(db) as s:
            row = (await s.execute(select(A).where(
                A.channel == channel, A.store_key == key, A.state == PENDING))).scalar_one_or_none()
            return _plain(row) if row is not None else None

    async def last_placed(self, db, channel: str, key: str, fp: str | None = None) -> dict | None:
        from sqlalchemy import select
        from app.models.checkout_attempt import CheckoutAttempt as A
        q = select(A).where(A.channel == channel, A.store_key == key, A.state == PLACED,
                            A.completed_at >= now() - timedelta(days=REPLAY_DAYS))
        if fp is not None:
            q = q.where(A.fingerprint == fp)
        async with self._session(db) as s:
            row = (await s.execute(q.order_by(A.completed_at.desc()).limit(1))).scalar_one_or_none()
            return _plain(row) if row is not None else None

    async def create(self, db, **fields) -> dict:
        from sqlalchemy.exc import IntegrityError
        from app.models.checkout_attempt import CheckoutAttempt as A
        async with self._session(db) as s:
            row = A(id=uuid.uuid4(), state=PENDING, tries=0, **fields)
            s.add(row)
            try:
                await s.commit()
            except IntegrityError as exc:
                await s.rollback()
                raise Conflict() from exc
            return _plain(row)

    async def get(self, db, attempt_id) -> dict | None:
        from app.models.checkout_attempt import CheckoutAttempt as A
        async with self._session(db) as s:
            row = await s.get(A, attempt_id)
            return _plain(row) if row is not None else None

    async def lease(self, db, attempt_id, seconds: float = LEASE_S) -> bool:
        """Take the right to call the hub for this attempt. One holder at a time;
        a holder that died is outlived by the clock."""
        from sqlalchemy import or_, update
        from app.models.checkout_attempt import CheckoutAttempt as A
        t = now()
        async with self._session(db) as s:
            res = await s.execute(
                update(A).where(A.id == attempt_id, A.state == PENDING,
                                or_(A.lease_until.is_(None), A.lease_until < t))
                .values(lease_until=t + timedelta(seconds=seconds), tries=A.tries + 1, updated_at=t))
            await s.commit()
            return bool(res.rowcount)

    async def save(self, db, attempt_id, **fields) -> None:
        from sqlalchemy import update
        from app.models.checkout_attempt import CheckoutAttempt as A
        async with self._session(db) as s:
            await s.execute(update(A).where(A.id == attempt_id).values(updated_at=now(), **fields))
            await s.commit()

    async def latest_inbound_at(self, db, channel: str, key: str) -> datetime | None:
        """When the customer last wrote in this thread."""
        from sqlalchemy import func, select
        from app.models.message import Message, MsgDirection
        where = (Message.wa_id == key) if channel == "whatsapp" else (
            (Message.channel == channel) & (Message.external_id == key))
        async with self._session(db) as s:
            at = (await s.execute(select(func.max(Message.created_at)).where(where).where(
                Message.direction == MsgDirection.inbound))).scalar_one_or_none()
        if at is not None and at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        return at

    async def buyer_country(self, db, person_id) -> str | None:
        """Where the BUYER is, from their own record (services/geography): a
        residence staff confirmed, else what they told us, else the country
        of their number. None when nothing on the person places them."""
        if person_id is None:
            return None
        from app.models.person import Person
        from app.services import geography
        async with self._session(db) as s:
            p = await s.get(Person, person_id)
        return geography.decide(p.state if p is not None else None).get("country_iso")

    async def said_after_shown(self, db, channel: str, key: str, since: datetime,
                               total, currency: str) -> tuple[bool, list[str]]:
        """Return the current customer's words after a verified revised total.

        Work backwards from the latest records. An intervening outbound or a
        newer inbound question cannot be skipped to recover an older yes.
        """
        from sqlalchemy import select
        from app.models.message import Message, MsgDirection
        where = (Message.wa_id == key) if channel == "whatsapp" else (
            (Message.channel == channel) & (Message.external_id == key))
        async with self._session(db) as s:
            rows = (await s.execute(
                select(Message.direction, Message.text, Message.raw_meta)
                .where(where).where(Message.created_at >= since)
                .where(Message.media_type.is_(None) | (Message.media_type != "note"))
                .order_by(Message.created_at.desc(), Message.id.desc()).limit(60))).all()
        return confirmation_after_total(rows, total, currency)

    async def order_row_id(self, db, hub_order_id) -> str | None:
        """The order record that already carries this hub order, if any."""
        from sqlalchemy import select
        from app.models.order_event import OrderEvent
        if not hub_order_id:
            return None
        async with self._session(db) as s:
            return (await s.execute(select(OrderEvent.id).where(
                OrderEvent.hub_order_id == hub_order_id).limit(1))).scalar_one_or_none()


_store = PgStore()


def store():
    return _store


# ── the decision ─────────────────────────────────────────────────────────────

async def begin(db, *, channel: str, key: str, fp: str, fields: dict) -> tuple[str, dict]:
    """Which attempt does this confirmed checkout belong to?

    ("send", attempt)       call the hub with attempt["client_request_id"]
    ("replay", attempt)     already answered — give attempt["result"] again
    ("changed", attempt)    an earlier attempt for a DIFFERENT checkout has no
                            recorded answer and is being sent right now
    ("superseded", attempt) the same, but nobody is sending it: it was closed
                            (staff must look) and `attempt["next"]` is the new one
    """
    st = store()
    for _ in range(3):
        cur = await st.open_pending(db, channel, key)
        if cur is not None:
            if cur["fingerprint"] == fp:
                return "send", cur
            lease = cur.get("lease_until")
            if lease is not None and lease > now():
                return "changed", cur
            await st.save(db, cur["id"], state=SUPERSEDED, completed_at=now())
            try:
                nxt = await st.create(db, client_request_id=new_request_id(), channel=channel,
                                      store_key=key, fingerprint=fp, **fields)
            except Conflict:
                continue
            return "superseded", {**cur, "next": nxt}
        done = await st.last_placed(db, channel, key, fp)
        if done is not None:
            said_at = await st.latest_inbound_at(db, channel, key)
            # nothing new from the customer since it was placed: the same checkout
            if said_at is None or done["completed_at"] is None or said_at <= done["completed_at"]:
                return "replay", done
        try:
            return "send", await st.create(db, client_request_id=new_request_id(), channel=channel,
                                           store_key=key, fingerprint=fp, **fields)
        except Conflict:
            continue
    raise Conflict()


async def take_or_wait(db, attempt: dict) -> tuple[str, dict]:
    """("go", attempt) when this caller may call the hub; ("done", attempt)
    when another submission got the answer first; ("busy", attempt) when it
    is still being sent after the wait."""
    st = store()
    waited = 0.0
    while True:
        if await st.lease(db, attempt["id"]):
            return "go", attempt
        cur = await st.get(db, attempt["id"])
        if cur is None:
            return "busy", attempt
        if cur["state"] != PENDING:
            return "done", cur
        if waited >= WAIT_S:
            return "busy", cur
        await asyncio.sleep(POLL_S)
        waited += POLL_S


async def placed(db, attempt_id, *, result: dict, hub_order_id, hub_order_number, review: dict | None) -> None:
    await store().save(db, attempt_id, state=PLACED, result=result, hub_order_id=hub_order_id,
                       hub_order_number=hub_order_number, review=review, completed_at=now(),
                       lease_until=None, last_error=None)


async def failed(db, attempt_id, *, why: str, refused: bool) -> None:
    """The hub did not answer with an order. A refusal closes the attempt
    (nothing exists there); anything else leaves it open, so the next try of
    the same checkout sends the same id."""
    if refused:
        await store().save(db, attempt_id, state=REFUSED, last_error=why[:500], completed_at=now(),
                           lease_until=None)
    else:
        await store().save(db, attempt_id, last_error=why[:500], lease_until=None)


async def checkout_attention(db, *, before: tuple[datetime, uuid.UUID] | None, limit: int) -> tuple[list[dict], bool]:
    """Read checkout attempts without an order ID, excluding active submissions."""
    from sqlalchemy import case, or_, select, tuple_
    from app.models.checkout_attempt import CheckoutAttempt
    from app.models.conversation import Conversation
    from app.models.person import Person

    attempt = CheckoutAttempt
    at = now()
    query = select(
        attempt.id, attempt.channel, attempt.store_key, attempt.person_id, attempt.state,
        attempt.tries, attempt.created_at, attempt.updated_at,
    ).where(
        attempt.hub_order_id.is_(None),
        or_(
            attempt.state.in_((REFUSED, SUPERSEDED, PLACED)),
            (attempt.state == PENDING)
            & or_(attempt.lease_until.is_(None), attempt.lease_until <= at)
            & or_(attempt.last_error.is_not(None), attempt.updated_at <= at - timedelta(seconds=LEASE_S)),
        ),
    )
    if before is not None:
        query = query.where(tuple_(attempt.created_at, attempt.id) < before)
    found = (await db.execute(query.order_by(attempt.created_at.desc(), attempt.id.desc()).limit(limit + 1))).all()
    rows = found[:limit]

    identities = {(row.channel, row.store_key, row.person_id) for row in rows if row.person_id is not None}
    matched = {}
    if identities:
        thread = Conversation
        handle = case((thread.channel == "whatsapp", thread.wa_id), else_=thread.external_id)
        threads = select(thread.channel, handle, thread.person_id, thread.id, Person.display_name).join(
            Person, Person.id == thread.person_id,
        ).where(
            tuple_(thread.channel, handle, thread.person_id).in_(identities), Person.merged_into_id.is_(None),
        )
        for channel, key, person, conversation, name in (await db.execute(threads)).all():
            matched.setdefault((channel, key, person), []).append((conversation, name))

    items = []
    for row in rows:
        matches = matched.get((row.channel, row.store_key, row.person_id), [])
        conversation_id, name = matches[0] if len(matches) == 1 else (None, None)
        items.append({
            "id": str(row.id), "channel": row.channel, "state": row.state, "tries": row.tries,
            "created_at": row.created_at, "updated_at": row.updated_at,
            "conversation_id": str(conversation_id) if conversation_id is not None else None,
            "name": name,
        })
    return items, len(found) > limit


async def awaiting_total(db, channel: str, key: str) -> dict | None:
    """The customer's last placed order whose total differed from what they
    accepted and has not been confirmed by them yet."""
    done = await store().last_placed(db, channel, key)
    rv = (done or {}).get("review") or {}
    if done is not None and rv.get("kind") in ("amount", "order_lines") and not rv.get("confirmed_at"):
        return done
    return None

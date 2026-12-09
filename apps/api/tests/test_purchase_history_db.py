"""CUSTOMER HISTORY AND THE PANEL (review, 2026-11-30; services/
purchase_history, services/profile_guard, services/lead_signals, routers/crm).

On a real Postgres, through the real panel route and Neema's real context
builder, against a simulated hub `orders/by-phone` (the shape the hub's
maintainers reported on 2026-11-24).

  * a confirmed zero is not the same as a history that could not be read;
  * only PAID orders are purchases — for the panel and for a repeat-buy line;
  * collected and open money are separate, per currency, never added;
  * a cancelled order is neither, and nothing follows it up;
  * what staff confirmed about a customer is not overwritten by Neema;
  * the location the panel shows is the location the score counts;
  * the stage advances on every channel and a manual stage is left alone.
"""
import asyncio
import json
import types
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import sqlalchemy as sa

import app.main  # noqa: F401
from tests import test_calls_db as _calls, test_security_db as _sec

fresh_db, world, env = _sec.fresh_db, _calls.world, _calls.env
pytestmark = _calls.pytestmark

WA = "254711000111"
PSID = "psid-hist-1"
PHONE2 = "254722000222"


def _o(i, number, *, total, ccy="KES", pay="paid", status="completed", channel="till", days=10, items=None, **kw):
    when = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    return {"id": i, "order_number": number, "customer_id": 1, "status": status, "payment_status": pay,
            "order_type": "pos", "channel": channel, "invoice_number": None, "total_amount": total,
            "subtotal": total, "currency_code": ccy, "created_at": when,
            "items": items or [{"product_name": "Communion Wafers (500)", "quantity": 2,
                                "unit_price": total / 2, "total_price": total}], **kw}


class Hub:
    def __init__(self):
        self.by_phone: dict = {}        # digits -> list of orders
        self.fail: dict = {}            # digits -> status code, or an exception
        self.calls: list = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if not request.url.path.endswith("/orders/by-phone"):
            return httpx.Response(404, json={})
        digits = "".join(ch for ch in request.url.params.get("phone", "") if ch.isdigit())
        self.calls.append(digits)
        f = self.fail.get(digits)
        if isinstance(f, Exception):
            raise f
        if f:
            return httpx.Response(f, json={"message": "no"})
        orders = self.by_phone.get(digits, [])
        paid = [o for o in orders if o["payment_status"] == "paid" and o["status"] != "cancelled"]
        return httpx.Response(200, json={
            "phone": "+2••••", "customers": ([{"id": 1, "name": "Joy W", "phone": "07••"}] if orders else []),
            "orders": orders, "orders_total": len(orders), "orders_truncated": False,
            "stats": {"total_orders": len(orders), "recognised_orders": len(paid),
                      "total_spent": sum(o["total_amount"] for o in paid if o["currency_code"] == "KES"),
                      "average_order_value": 0, "money_basis": "KES at the reporting rate",
                      "last_order_date": None}})


class _Redis:
    def __init__(self):
        self.kv, self.ex = {}, {}

    async def get(self, k):
        return self.kv.get(k)

    async def set(self, k, v, ex=None, nx=False):
        self.kv[k], self.ex[k] = v, ex
        return True

    async def setex(self, k, ttl, v):
        self.kv[k] = v

    async def publish(self, *a, **k):
        return 0


@pytest.fixture(autouse=True)
def _clean(fresh_db):  # noqa: F811
    """Each test starts with no customers: the database is shared by the module."""
    def wipe():
        eng = sa.create_engine(fresh_db)
        with eng.begin() as c:
            c.execute(sa.text("TRUNCATE order_events, messages, conversations, identifiers, identities, "
                              "users, persons CASCADE"))
        eng.dispose()
    wipe()
    yield
    wipe()                      # and leaves none behind for the next module on this database


@pytest.fixture
def hub(env, monkeypatch):
    from app.core import hub_client
    from app.core.config import settings
    h = Hub()
    real = httpx.AsyncClient
    monkeypatch.setattr(hub_client.httpx, "AsyncClient",
                        lambda *a, **k: real(*a, transport=httpx.MockTransport(h), **k))
    monkeypatch.setattr(settings, "hub_api_token", "t", raising=False)
    monkeypatch.setattr(settings, "hub_api_url", "https://hub.example", raising=False)

    async def no_summary(*a, **k):
        return None
    monkeypatch.setattr(hub_client, "fetch_customer_summary", no_summary)
    return h


def _req(redis=None):
    return types.SimpleNamespace(app=types.SimpleNamespace(state=types.SimpleNamespace(redis=redis)))


def _read(phones, redis=None):
    from app.services import purchase_history as ph
    return asyncio.run(ph.read(redis, phones))


# ── three answers, never two ──────────────────────────────────────────────────

def test_ok_none_and_unavailable_are_three_different_answers(hub):
    hub.by_phone[WA] = [_o(1, "T-1", total=8000)]
    assert _read([WA])["status"] == "ok"

    assert _read(["254733000333"])["status"] == "none"          # the hub answered: no orders

    for failure in (403, 429, 500, httpx.ReadTimeout("slow")):
        hub.fail["254744000444"] = failure
        got = _read(["254744000444"])
        assert got["status"] == "unavailable" and got["orders"] == [] and got["why"]
    assert _read([])["status"] == "unavailable" and _read(["web_abc"])["status"] == "unavailable"


def test_one_unreadable_number_never_makes_a_confirmed_zero(hub):
    hub.fail[PHONE2] = 403
    got = _read([WA, PHONE2])                                   # one says none, one could not be asked
    assert got["status"] == "unavailable"
    hub.by_phone[WA] = [_o(1, "T-1", total=8000)]
    got = _read([WA, PHONE2])
    assert got["status"] == "ok" and got["partial"] is True     # orders found; one number missing


def test_a_failure_is_asked_again_soon_and_an_answer_is_reused(hub):
    from app.services import purchase_history as ph
    r = _Redis()
    hub.fail[WA] = 500
    assert _read([WA], r)["status"] == "unavailable"
    assert list(r.ex.values()) == [ph.UNAVAILABLE_TTL_S]
    r2 = _Redis()
    hub.fail.clear()
    hub.by_phone[WA] = [_o(1, "T-1", total=8000)]
    before = len(hub.calls)
    assert _read([WA], r2)["status"] == "ok" and _read([WA], r2)["status"] == "ok"
    assert len(hub.calls) == before + 1 and list(r2.ex.values()) == [ph.TTL_S]


# ── collected and open, per currency; cancelled is neither ────────────────────

def test_money_is_kept_per_currency_and_cancelled_orders_are_left_out(hub):
    hub.by_phone[WA] = [
        _o(1, "T-1", total=8000, days=5),                                   # paid, KES
        _o(2, "W-2", total=198, ccy="USD", channel="web", days=9),          # paid, USD
        _o(3, "WA-3", total=22000, pay="unpaid", status="pending", channel="chat"),
        _o(4, "WA-4", total=5000, pay="partial", status="pending", channel="chat", amount_paid=2000),
        _o(5, "WA-5", total=9000, pay="partial", status="pending", channel="chat"),   # part paid, amount unknown
        _o(6, "WA-6", total=13000, pay="unpaid", status="cancelled", channel="chat"),
        _o(7, "W-7", total=60, ccy="USD", pay="unpaid", status="pending", channel="web"),
    ]
    got = _read([WA])
    assert got["collected"] == [{"currency": "KES", "amount": 10000.0, "orders": 1},     # 8,000 + the 2,000 part
                                {"currency": "USD", "amount": 198.0, "orders": 1}]
    assert got["open"] == [
        # 22,000 unpaid + 3,000 left on the order whose paid part the hub stated; the order that is
        # part-paid with NO amount stated is not added — its balance is unknown
        {"currency": "KES", "amount": 25000.0, "orders": 2,
         "balance_unknown_orders": 1, "balance_unknown_order_total": 9000.0},
        {"currency": "USD", "amount": 60.0, "orders": 1,
         "balance_unknown_orders": 0, "balance_unknown_order_total": 0.0}]
    assert got["cancelled_orders"] == 1
    from app.services import purchase_history as ph
    assert [o["order_number"] for o in ph.verified_purchases(got)] == ["T-1", "W-2"]


# ── the panel ─────────────────────────────────────────────────────────────────

def _seed(env, *, name="Joy Wanjiru"):
    async def go():
        from app.services.channel import get_or_create_conversation
        from app.services.messaging import provision_user
        async with env.maker() as db:
            u = await provision_user(db, WA, name=name)
            c = await get_or_create_conversation(db, "whatsapp", WA, wa_id=WA)
            c.last_message_at = datetime.now(timezone.utc)
            await db.commit()
            return u.person_id
    return asyncio.run(go())


def _panel(env, wa=WA, channel=None, redis=None):
    async def go():
        from app.routers import crm
        async with env.maker() as db:
            return await crm.get_customer(wa, _req(redis), db=db, agent=types.SimpleNamespace(is_superuser=True), channel=channel)
    return asyncio.run(go())


def test_the_panel_says_confirmed_zero_and_unavailable_apart(env, world, hub):
    _seed(env)
    p = _panel(env)
    assert p["purchase_history"]["status"] == "none" and p["purchase_history"]["source"] == "hub"
    assert p["total_orders"] == 0 and p["orders"] == []

    # the hub cannot be read; Neema's own record holds an order she placed
    hub.fail[WA] = 403

    async def local_order():
        from app.models.order_event import OrderEvent
        async with env.maker() as db:
            db.add(OrderEvent(id=f"{WA}_1", wa_id=WA, event_type="confirmed", items=[{"name": "Collar"}],
                              subtotal=6000, currency="KES", status="pending", payment_status="unpaid",
                              hub_order_id=902, hub_order_number="WA-902"))
            await db.commit()
    asyncio.run(local_order())
    p = _panel(env)
    ph = p["purchase_history"]
    assert ph["status"] == "unavailable" and ph["source"] == "neema_only" and "403" in ph["why"]
    assert [o["order_number"] for o in p["orders"]] == ["WA-902"]      # only what Neema herself holds
    assert ph["open"] == [{"currency": "KES", "amount": 6000.0, "orders": 1,
                           "balance_unknown_orders": 0, "balance_unknown_order_total": 0.0}]


def test_the_panel_keeps_collected_and_open_apart_and_ignores_the_cancelled_order(env, world, hub):
    _seed(env)
    hub.by_phone[WA] = [
        _o(1, "T-1", total=8000, days=40),
        _o(2, "W-2", total=198, ccy="USD", channel="web", days=30),
        _o(6, "WA-6", total=13000, pay="unpaid", status="cancelled", channel="chat", days=1),   # newest, cancelled
        _o(3, "WA-3", total=22000, pay="unpaid", status="pending", channel="chat", days=3),
    ]
    p = _panel(env)
    ph = p["purchase_history"]
    assert ph["status"] == "ok"
    assert ph["collected"] == [{"currency": "KES", "amount": 8000.0, "orders": 1},
                               {"currency": "USD", "amount": 198.0, "orders": 1}]
    assert ph["open"] == [{"currency": "KES", "amount": 22000.0, "orders": 1,
                           "balance_unknown_orders": 0, "balance_unknown_order_total": 0.0}]
    assert ph["cancelled_orders"] == 1
    # dollars are never added to shillings in the single-figure fields
    assert p["paid_spent"] == 8000.0 and p["unpaid_spent"] == 22000.0
    assert (p["paid_orders"], p["unpaid_orders"]) == (2, 1)
    # the follow-up is about the open order, never the cancelled one
    assert p["open_order"]["number"] == "WA-3"
    assert p["snapshot"]["next_best_action"]["kind"] == "collect_payment"
    assert "WA-3" in p["snapshot"]["next_best_action"]["action"]

    hub.by_phone[WA] = [_o(6, "WA-6", total=13000, pay="unpaid", status="cancelled", channel="chat", days=1)]
    p = _panel(env)                                              # no redis: read afresh
    assert p["open_order"] is None and p["purchase_history"]["open"] == []
    assert p["snapshot"]["next_best_action"]["kind"] != "collect_payment"


# ── Neema's own sales context ─────────────────────────────────────────────────

def _context(env, key=WA, channel="whatsapp", redis=None, **options):
    async def go():
        from app.agent import memory
        async with env.maker() as db:
            return await memory.build_memory_context(db, redis, key, channel=channel, **options)
    return asyncio.run(go()) or ""


def test_neema_calls_someone_returning_only_on_paid_purchases(env, world, hub):
    _seed(env)
    hub.by_phone[WA] = [
        _o(1, "T-1", total=8000, days=40),
        _o(3, "WA-3", total=22000, pay="unpaid", status="pending", channel="chat", days=3,
           items=[{"product_name": "Golden Communion Tray", "quantity": 1, "unit_price": 22000, "total_price": 22000}]),
        _o(6, "WA-6", total=13000, pay="unpaid", status="cancelled", channel="chat", days=1,
           items=[{"product_name": "Cassock", "quantity": 1, "unit_price": 13000, "total_price": 13000}]),
    ]
    ctx = _context(env)
    assert "RETURNING CUSTOMER — 1 paid purchase(s)" in ctx
    assert "the only basis for a repeat-buy" in ctx and "T-1" in ctx and "Communion Wafers (500) ×2" in ctx
    assert "at the shop" in ctx                                   # a till sale, seen in chat
    assert "NOT YET PAID" in ctx and "Golden Communion Tray" in ctx
    assert "Cassock" not in ctx and "WA-6" not in ctx             # the cancelled order is not mentioned at all

    # an unpaid order alone is not a purchase
    hub.by_phone[WA] = [hub.by_phone[WA][1]]
    ctx = _context(env)
    assert "RETURNING CUSTOMER" not in ctx and "No PAID purchase on record yet" in ctx


def test_neema_is_told_a_confirmed_zero_and_an_unreadable_history_differently(env, world, hub):
    _seed(env)
    ctx = _context(env)
    assert "has NO orders under their number" in ctx and "RETURNING CUSTOMER" not in ctx

    hub.fail[WA] = httpx.ReadTimeout("slow")
    ctx = _context(env)
    assert "could not be read just now" in ctx and "Do NOT call them a new customer or a returning one" in ctx
    assert "RETURNING CUSTOMER" not in ctx and "has NO orders" not in ctx


def _messenger_person(env, *, phone, confidence, source):
    async def seed():
        from app.models.person import Identifier
        from app.services.channel import get_or_create_conversation
        from app.services.identity import resolve_or_create_person
        async with env.maker() as db:
            ident = await resolve_or_create_person(db, "messenger", PSID, source="test")
            c = await get_or_create_conversation(db, "messenger", PSID)
            c.person_id = ident.person_id
            db.add(Identifier(person_id=ident.person_id, type="phone", value=f"+{phone}",
                              source=source, confidence=confidence))
            await db.commit()
    asyncio.run(seed())


def test_a_returning_customer_verified_across_channels_is_known_on_messenger(env, world, hub):
    """Bought at the shop; writes on Messenger. The number is tied to them
    deterministically (an M-Pesa payment matched it) — the history is theirs."""
    _messenger_person(env, phone=PHONE2, confidence="deterministic", source="mpesa_payment")
    assert "RETURNING CUSTOMER" not in _context(env, PSID, "messenger")      # a confirmed zero so far
    hub.by_phone[PHONE2] = [_o(1, "T-1", total=8000, days=20)]
    ctx = _context(env, PSID, "messenger")
    assert "RETURNING CUSTOMER — 1 paid purchase(s)" in ctx and "T-1" in ctx and hub.calls[-1] == PHONE2

    from app.agent.memory import wants_purchase_history
    greeting = _context(env, PSID, "messenger", order_details=wants_purchase_history("Hello again"))
    assert "RETURNING CUSTOMER" in greeting and "T-1" not in greeting and "8000" not in greeting
    repeat = _context(env, PSID, "messenger", order_details=wants_purchase_history("Same wafers as last time"))
    assert "T-1" in repeat
    before = len(hub.calls)
    comment = _context(env, PSID, "messenger", private=False)
    assert len(hub.calls) == before and "RETURNING CUSTOMER" not in comment and "T-1" not in comment


def test_a_number_someone_typed_never_brings_another_persons_history_into_the_chat(env, world, hub):
    """A shared or mistyped number: the purchases under it are somebody's — not
    proven to be this customer's. Neema's reply context does not read them."""
    _messenger_person(env, phone=PHONE2, confidence="self_reported", source="messenger_capture")
    hub.by_phone[PHONE2] = [_o(1, "T-1", total=8000, days=20,
                               items=[{"product_name": "Bishop's Mitre", "quantity": 1,
                                       "unit_price": 8000, "total_price": 8000}])]
    before = len(hub.calls)
    ctx = _context(env, PSID, "messenger")
    assert len(hub.calls) == before                                # the hub is not even asked
    assert "Bishop's Mitre" not in ctx and "T-1" not in ctx and "RETURNING CUSTOMER" not in ctx
    assert "has not been proven to be theirs" in ctx and "Do NOT speak of what they bought before" in ctx

    # staff, in the panel, still see it — and are told the number is unverified
    p = _panel(env, PSID, "messenger")
    assert [o["order_number"] for o in p["orders"]] == ["T-1"]
    assert p["purchase_history"]["unverified_numbers"] == 1


def test_a_whatsapp_customers_own_number_is_verified_by_the_channel(env, world, hub):
    _seed(env)
    hub.by_phone[WA] = [_o(1, "T-1", total=8000, days=20)]
    assert "RETURNING CUSTOMER — 1 paid purchase(s)" in _context(env)
    assert _panel(env)["purchase_history"]["unverified_numbers"] == 0


def test_a_deposit_in_the_hubs_actual_row_shape_is_not_shown_as_the_full_total_owing(env, world, hub):
    """The review's case: KES 1,000 with a deposit recorded. The hub's history
    row (CustomerOrderHistory::row) has the order total and the payment
    status — no paid amount, no balance. The balance is UNKNOWN."""
    _seed(env)
    row = {"id": 31, "order_number": "WA-31", "customer_id": 1, "status": "confirmed",
           "payment_status": "partially_paid", "order_type": "whatsapp", "channel": "chat",
           "invoice_number": None, "total_amount": 1000.0, "subtotal": 1000.0, "currency_code": "KES",
           "created_at": (datetime.now(timezone.utc) - timedelta(days=2)).isoformat(),
           "items": [{"product_name": "Clergy Collar", "quantity": 1.0, "unit_price": 1000.0,
                      "total_price": 1000.0}]}
    assert set(row) == {"id", "order_number", "customer_id", "status", "payment_status", "order_type",
                        "channel", "invoice_number", "total_amount", "subtotal", "currency_code",
                        "created_at", "items"}                     # exactly the hub's keys
    hub.by_phone[WA] = [row, dict(row, id=32, order_number="WA-32", payment_status="deposit")]
    p = _panel(env)
    assert p["purchase_history"]["open"] == [{
        "currency": "KES", "amount": 0.0, "orders": 0,
        "balance_unknown_orders": 2, "balance_unknown_order_total": 2000.0}]
    assert p["unpaid_spent"] == 0.0                                # not KES 2,000 "owing"
    assert p["purchase_history"]["collected"] == []                # and nothing invented as collected
    ctx = _context(env)
    assert "RETURNING CUSTOMER" not in ctx and "NOT YET PAID" in ctx


# ── nothing follows up a cancelled order ──────────────────────────────────────

def test_the_payment_reminder_skips_a_cancelled_order(env, world, monkeypatch):
    from app.core import hub_client
    from app.jobs import payment_followup
    live = {"status": "cancelled", "payment_status": "unpaid"}

    async def status(order_id, redis=None):
        return dict(live, order_id=order_id)
    monkeypatch.setattr(hub_client, "fetch_order_status", status)

    _seed(env)

    async def go():
        from app.models.order_event import OrderEvent
        async with env.maker() as db:
            db.add(OrderEvent(id=f"{WA}_9", wa_id=WA, event_type="confirmed", items=[], subtotal=6000,
                              currency="KES", status="pending", payment_status="unpaid", hub_order_id=909,
                              hub_order_number="WA-909", hub_public_url="https://hub/order/t909",
                              created_at=datetime.now(timezone.utc) - timedelta(hours=5)))
            await db.commit()
            cancelled = await payment_followup.find_unpaid(db, None)
            live["status"] = "pending"
            pending = await payment_followup.find_unpaid(db, None)
            return cancelled, pending
    cancelled, pending = asyncio.run(go())
    assert cancelled == [] and len(pending) == 1


# ── what staff confirmed is not overwritten ───────────────────────────────────

def _patch(env, body, wa=WA, channel=None):
    async def go():
        from app.routers import crm
        async with env.maker() as db:
            agent = types.SimpleNamespace(id=None, name="Ann Wanjiru", email="ann@x.ke")
            return await crm.update_customer(wa, body, db=db, agent=agent, channel=channel)
    return asyncio.run(go())


def _tool(env, name, args, key=WA, channel="whatsapp"):
    async def go():
        from app.agent import tools
        async with env.maker() as db:
            ctx = tools.ToolContext(db=db, redis=None, wa_id=key, currency="KES", channel=channel)
            return await tools.run_tool(name, args, ctx)
    return asyncio.run(go())


def test_neema_does_not_overwrite_what_staff_confirmed(env, world, hub):
    _seed(env)
    # Neema captures first; staff then correct it
    _tool(env, "capture_customer", {"role": "Pastor", "organization": "Grace Chapel", "location": "Nakuru"})
    _patch(env, {"role": "Bishop", "organization": "ACK Diocese of Nakuru", "location": "Naivasha, Kenya"})
    p = _panel(env)
    assert (p["role"], p["organization"], p["location"]) == ("Bishop", "ACK Diocese of Nakuru", "Naivasha, Kenya")
    assert p["staff_confirmed"] == ["location", "organization", "role"]

    # the chat suggests something else: nothing staff confirmed is replaced, and the writer is told
    out = _tool(env, "capture_customer", {"role": "Reverend", "organization": "Grace Chapel", "location": "Nairobi"})
    assert out["profile"]["kept_as_staff_confirmed"] == ["role", "organization"]
    assert 'Staff confirmed their location as "Naivasha, Kenya"; kept.' == out["location_note"]
    p = _panel(env)
    assert (p["role"], p["organization"], p["location"]) == ("Bishop", "ACK Diocese of Nakuru", "Naivasha, Kenya")

    # staff clear the role: Neema may fill it again; the other two stay confirmed
    _patch(env, {"role": ""})
    assert _panel(env)["staff_confirmed"] == ["location", "organization"]
    _tool(env, "capture_customer", {"role": "Reverend", "organization": "Grace Chapel"})
    p = _panel(env)
    assert p["role"] == "Reverend" and p["organization"] == "ACK Diocese of Nakuru"


def test_a_tag_staff_removed_does_not_come_back(env, world, hub):
    from app.services.lead_signals import refresh_lead_signals
    _seed(env)

    async def turn():
        async with env.maker() as db:
            await refresh_lead_signals(db, WA)
    asyncio.run(turn())
    assert "Kenya" in _panel(env)["tags"]                          # the automatic country tag
    _patch(env, {"tags": ["choir"]})                               # staff take "Kenya" off
    asyncio.run(turn())
    assert _panel(env)["tags"] == ["choir"]
    _patch(env, {"tags": ["choir", "Kenya"]})                      # and may put it back themselves
    asyncio.run(turn())
    assert _panel(env)["tags"] == ["choir", "Kenya"]


# ── one location for the tile and for the score; stages on every channel ──────

def _seed_messenger(env):
    async def go():
        from app.services.channel import get_or_create_conversation
        from app.services.identity import resolve_or_create_person
        async with env.maker() as db:
            ident = await resolve_or_create_person(db, "messenger", PSID, source="test")
            c = await get_or_create_conversation(db, "messenger", PSID)
            c.person_id = ident.person_id
            c.last_message_at = datetime.now(timezone.utc)
            await db.commit()
            return ident.person_id
    return asyncio.run(go())


def _signals(env, channel, key):
    async def go():
        from app.services.lead_signals import refresh_lead_signals_for
        async with env.maker() as db:
            await refresh_lead_signals_for(db, channel, key)
    asyncio.run(go())


def _person_state(env, person_id):
    async def go():
        from app.models.person import Person
        async with env.maker() as db:
            return dict((await db.get(Person, person_id)).state or {})
    return asyncio.run(go())


def test_a_messenger_location_shows_on_the_panel_and_counts_in_the_score(env, world, hub):
    _seed_messenger(env)
    out = _tool(env, "capture_contact", {"name": "Peter Kamau", "location": "Kampala, Uganda"}, PSID, "messenger")
    assert out["ok"] and out["location"] == "Kampala, Uganda"
    p = _panel(env, PSID, "messenger")
    assert p["location"] == "Kampala, Uganda"
    rows = {r["label"]: r["pts"] for r in p["lead_score_breakdown"]}
    assert rows["Location known"] == 5                             # the same evidence, counted

    async def listed():
        from app.routers import crm
        async with env.maker() as db:
            return {row["wa_id"]: row for row in await crm.list_leads(stage=None, db=db, agent=types.SimpleNamespace(is_superuser=True))}
    leads = asyncio.run(listed())
    assert leads[p["wa_id"]]["lead_score"] == p["lead_score"]      # and the list agrees with the panel


def test_the_stage_advances_on_messenger_and_a_manual_stage_is_left_alone(env, world, hub):
    person_id = _seed_messenger(env)
    _signals(env, "messenger", PSID)
    assert _person_state(env, person_id)["lead_stage"] == "contacted"      # no user row yet: kept on the person

    _tool(env, "capture_contact", {"name": "Peter Kamau", "location": "Kampala, Uganda"}, PSID, "messenger")
    _signals(env, "messenger", PSID)
    assert _person_state(env, person_id)["lead_stage"] == "qualified"      # a name and where they are

    p = _panel(env, PSID, "messenger")                                     # staff open the panel
    assert p["lead_stage"] == "qualified" and p["lead_stage_source"] == "auto"

    # an order placed for them → negotiation, wherever the stage is now kept
    async def order():
        from app.models.order_event import OrderEvent
        async with env.maker() as db:
            db.add(OrderEvent(id="msg_1", wa_id=PHONE2, person_id=person_id, event_type="confirmed", items=[],
                              subtotal=1000, currency="KES", status="pending", payment_status="unpaid",
                              hub_order_id=77, hub_order_number="WA-77", channel="messenger"))
            await db.commit()
    asyncio.run(order())
    _signals(env, "messenger", PSID)
    assert _panel(env, PSID, "messenger")["lead_stage"] == "negotiation"

    # a colleague sets the stage by hand: Neema does not move it again
    _patch(env, {"lead_stage": "proposal"}, PSID, "messenger")
    _signals(env, "messenger", PSID)
    p = _panel(env, PSID, "messenger")
    assert p["lead_stage"] == "proposal" and p["lead_stage_source"] == "manual"


def test_a_manual_stage_on_whatsapp_is_still_left_alone(env, world, hub):
    from app.services.lead_signals import refresh_lead_signals
    _seed(env)
    _patch(env, {"lead_stage": "new"})

    async def turn():
        async with env.maker() as db:
            await refresh_lead_signals(db, WA)
    asyncio.run(turn())
    p = _panel(env)
    assert p["lead_stage"] == "new" and p["lead_stage_source"] == "manual"
    assert json.dumps(p, default=str)                                       # the whole panel still serialises

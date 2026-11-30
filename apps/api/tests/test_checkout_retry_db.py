"""A CHECKOUT THAT IS SAFE TO TRY TWICE (review, 2026-11-30; services/checkout).

On a real Postgres, through the real `create_order` and the real
`push_pending_order`, against a simulated hub that dedupes on
`client_request_id` the way the hub does and counts what it made: orders, and
stock reservations (the units it took off the shelf).

The cases the review named:

  * a timeout AFTER the hub saved the order;
  * two submissions at once;
  * a restart before Neema recorded the hub's answer;
  * a genuinely new purchase of the same items;
  * an international buyer whose phone country is not their quote currency;

and the two that come with them: the hub's total checked against what the
customer accepted before any link goes out, and the parcel's recipient kept
apart from the buyer.
"""
import asyncio
import json
import types
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import sqlalchemy as sa

from tests.test_security_db import _reachable, _sync_url, fresh_db  # noqa: F401

pytestmark = pytest.mark.skipif(not _sync_url() or not _reachable(_sync_url()),
                                reason="needs a reachable Postgres (CI migrations job / Docker harness)")

WA = "254700000123"                      # a KENYAN number
TRAY = {"hub_product_id": 50, "sku": "XYULGK29K-5D98", "slug": "golden-communion-tray",
        "name": "Golden Communion Tray", "price": 22000, "price_usd": 220,
        "prices": {"KES": 22000, "USD": 220}, "aliases": [], "category": "Communion Items",
        "product_type": "simple", "is_producible": False, "in_stock": True, "variants": []}
CART = [{"hub_product_id": 50, "name": "Golden Communion Tray", "sku": "XYULGK29K-5D98",
         "qty": 2, "unit_price": 22000}]


class Hub:
    """The hub's pending-order endpoint, simulated: one order per
    `client_request_id`, the same order returned when the id comes again."""

    def __init__(self):
        self.by_request: dict = {}
        self.orders: list = []
        self.reserved = 0                 # units taken off the shelf
        self.posts: list = []             # every body received
        self.lose_answers = 0             # save, then time out, this many times
        self.delay = 0.0
        self.total = None                 # override the order total
        self.honours_currency = None      # the request field it reads the currency from
        self.refuse = 0                   # answer 422 this many times, saving nothing
        self.on_post = None               # called as each order request arrives
        self.usd = {50: 220}

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/customers/search"):
            return httpx.Response(200, json={"data": []})
        body = json.loads(request.content)
        self.posts.append(body)
        if self.on_post:
            self.on_post(body)
        if self.refuse:
            self.refuse -= 1
            return httpx.Response(422, json={"message": "The outlet is closed."})
        if self.delay:
            await asyncio.sleep(self.delay)
        rid = body.get("client_request_id")
        order = self.by_request.get(rid) if rid else None
        if order is None:
            n = len(self.orders) + 1
            ccy = (body.get(self.honours_currency) if self.honours_currency else None) or "KES"
            lines = body.get("items") or []
            if ccy == "USD":
                total = sum(self.usd[ln["product_id"]] * ln["quantity"] for ln in lines)
            else:
                total = sum(ln["unit_price"] * ln["quantity"] for ln in lines)
            order = {"order_id": n, "order_number": f"WA-{n}",
                     "total_amount": self.total if self.total is not None else total,
                     "currency_code": ccy, "public_url": f"https://hub/order/tok{n}",
                     "public_token": f"tok{n}"}
            self.orders.append(order)
            self.reserved += sum(ln["quantity"] for ln in lines)
            if rid:
                self.by_request[rid] = order
        if self.lose_answers:
            self.lose_answers -= 1
            raise httpx.ReadTimeout("timed out", request=request)
        return httpx.Response(200, json=order)


class _Redis:
    def __init__(self):
        self.kv: dict = {}
        self.published: list = []

    async def get(self, k):
        return self.kv.get(k)

    async def set(self, k, v, nx=False, ex=None):
        if nx and k in self.kv:
            return None
        self.kv[k] = v
        return True

    async def setex(self, k, ttl, v):
        self.kv[k] = v

    async def publish(self, channel, payload):
        self.published.append((channel, json.loads(payload)))


@pytest.fixture
def rig(fresh_db, monkeypatch):  # noqa: F811
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool
    import app.main  # noqa: F401
    import app.database as dbmod
    from app.agent import cart as cartmod
    from app.agent import tools
    from app.core import hub_client
    from app.core.config import settings

    eng = sa.create_engine(fresh_db)
    with eng.begin() as c:
        c.execute(sa.text("TRUNCATE checkout_attempts, intercepts, order_events, messages, conversations CASCADE"))
    eng.dispose()
    url = fresh_db.replace("postgresql+psycopg2://", "postgresql+asyncpg://")
    maker = async_sessionmaker(create_async_engine(url, poolclass=NullPool),
                               class_=AsyncSession, expire_on_commit=False)
    hub = Hub()
    state = {"cart": [dict(i) for i in CART], "cleared": 0, "die_after_hub": 0}

    async def fake_cart(db_, wa_id, channel="whatsapp"):
        return {"items": [dict(i) for i in state["cart"]]}

    async def fake_clear(db_, wa_id, channel="whatsapp"):
        state["cleared"] += 1
        state["cart"] = []
        return {"items": []}

    async def fake_catalog(db_, redis_):
        return [TRAY]

    async def fake_identity(ctx):
        return WA, "Joy", None

    async def no_promise(*a, **k):
        return None

    async def fake_meas(*a, **k):
        return {}

    real_push = hub_client.push_pending_order

    async def push(*a, **k):
        out = await real_push(*a, **k)
        if state["die_after_hub"]:
            state["die_after_hub"] -= 1
            raise SystemExit("the process stopped before the answer was written down")
        return out

    real_client = httpx.AsyncClient
    monkeypatch.setattr(hub_client.httpx, "AsyncClient",
                        lambda *a, **k: real_client(*a, transport=httpx.MockTransport(hub), **k))
    monkeypatch.setattr(hub_client, "push_pending_order", push)
    monkeypatch.setattr(dbmod, "AsyncSessionLocal", maker)
    monkeypatch.setattr(cartmod, "get_cart", fake_cart)
    monkeypatch.setattr(cartmod, "clear_cart", fake_clear)
    monkeypatch.setattr(tools.svc, "catalog_items", fake_catalog)
    monkeypatch.setattr(tools, "_order_identity", fake_identity)
    monkeypatch.setattr("app.services.promotions.granted_promise", no_promise)
    monkeypatch.setattr("app.agent.measurements.get_measurements", fake_meas)
    monkeypatch.setattr(settings, "media_public_url", "https://neema.example", raising=False)
    monkeypatch.setattr(settings, "hub_checkout_currency_field", "", raising=False)
    monkeypatch.setattr(settings, "hub_checkout_delivery_field", "", raising=False)

    async def conv():
        from app.models.conversation import Conversation
        async with maker() as db:
            c = Conversation(id=uuid.uuid4(), wa_id=WA, channel="whatsapp", external_id=WA)
            db.add(c)
            await db.commit()
            return c.id
    return types.SimpleNamespace(maker=maker, tools=tools, conv_id=asyncio.run(conv()),
                                 redis=_Redis(), state=state, hub=hub, url=fresh_db, settings=settings)


async def _a_order(rig, args=None, currency="KES"):
    async with rig.maker() as db:
        ctx = rig.tools.ToolContext(db=db, redis=rig.redis, wa_id=WA, currency=currency,
                                    channel="whatsapp")
        return await rig.tools.run_tool("create_order", args if args is not None else {"notes": "pickup"}, ctx)


def _order(rig, args=None, currency="KES"):
    return asyncio.run(_a_order(rig, args, currency))


def _says(rig, text, *, seconds_ahead=1):
    """The customer writes in the thread (a moment after now, so it is later
    than anything already recorded)."""
    async def go():
        from app.models.message import Message, MsgDirection, MsgSender
        async with rig.maker() as db:
            db.add(Message(wa_id=WA, channel="whatsapp", conversation_id=rig.conv_id,
                           direction=MsgDirection.inbound, sender=MsgSender.user, text=text,
                           created_at=datetime.now(timezone.utc) + timedelta(seconds=seconds_ahead)))
            await db.commit()
    asyncio.run(go())


def _sql(rig, q, **p):
    eng = sa.create_engine(rig.url)
    with eng.begin() as c:
        res = c.execute(sa.text(q), p)
        rows = res.all() if res.returns_rows else []
    eng.dispose()
    return rows


def _attempts(rig):
    return _sql(rig, "SELECT client_request_id, state, hub_order_id, tries FROM checkout_attempts ORDER BY created_at")


def _order_rows(rig):
    return _sql(rig, "SELECT hub_order_id, hub_order_number, hub_payment_url, state FROM order_events ORDER BY created_at")


def _notes(rig):
    return [r[0] for r in _sql(rig, "SELECT text FROM messages WHERE media_type = 'note' ORDER BY created_at")]


def _lease_runs_out(rig):
    """Time passes (or the process restarts): nobody is sending any more."""
    _sql(rig, "UPDATE checkout_attempts SET lease_until = now() - interval '1 second' WHERE state = 'pending'")


# ── the request id is on durable record BEFORE the hub is asked ───────────────

def test_the_request_id_is_saved_before_the_hub_is_called_and_sent_with_the_order(rig):
    seen = {}
    # what Postgres holds at the moment the hub is called
    rig.hub.on_post = lambda body: seen.setdefault("rows", _attempts(rig))

    out = _order(rig)
    assert out["ok"] and out["order_number"] == "WA-1"
    (rid, state, _oid, tries), = seen["rows"]
    assert state == "pending" and tries == 1
    assert rig.hub.posts[0]["client_request_id"] == rid == out["client_request_id"]
    assert uuid.UUID(rid)
    assert _attempts(rig) == [(rid, "placed", 1, 1)]


# ── 1. a timeout after the hub saved ──────────────────────────────────────────

def test_a_timeout_after_the_hub_saved_is_one_order_and_one_reservation(rig):
    rig.hub.lose_answers = 1                       # saved, then the answer was lost
    out = _order(rig)
    assert out["ok"] is True and out["order_number"] == "WA-1"
    assert out["order_url"] == "https://neema.example/api/r/" + _sql(rig, "SELECT short_ref FROM order_events")[0][0]
    # asked twice, with ONE id; the hub made one order and reserved the stock once
    assert len(rig.hub.posts) == 2
    assert len({p["client_request_id"] for p in rig.hub.posts}) == 1
    assert len(rig.hub.orders) == 1 and rig.hub.reserved == 2
    assert len(_order_rows(rig)) == 1 and [a[1] for a in _attempts(rig)] == ["placed"]
    assert rig.state["cleared"] == 1


def test_when_every_answer_is_lost_the_next_try_still_finds_the_one_order(rig):
    rig.hub.lose_answers = 2                       # the call and its one retry both time out
    out = _order(rig)
    assert out["order_placed"] is False and "ORDER NOT PLACED" in out["error"]
    assert "did not confirm" in out["error"] and "Nothing was created" not in out["error"]
    assert "order_number" not in out and "order_url" not in out
    (rid, state, oid, _t), = _attempts(rig)
    assert state == "pending" and oid is None      # still open: the same id next time
    flag = _sql(rig, "SELECT note FROM intercepts")[0][0]
    assert "may have created it anyway" in flag and rid in flag
    assert rig.state["cleared"] == 0               # the cart stays

    # a colleague (or Neema, on the customer's next message) places the same cart again
    out2 = _order(rig)
    assert out2["ok"] is True and out2["order_number"] == "WA-1" and out2["order_url"]
    assert {p["client_request_id"] for p in rig.hub.posts} == {rid}
    assert len(rig.hub.orders) == 1 and rig.hub.reserved == 2
    assert len(_order_rows(rig)) == 1


def test_a_refusal_closes_the_attempt_and_the_next_try_is_a_new_id(rig):
    rig.hub.refuse = 1
    out = _order(rig)
    assert out["order_placed"] is False and "Nothing was created in the hub" in out["error"]
    assert [a[1] for a in _attempts(rig)] == ["refused"]
    out2 = _order(rig)
    assert out2["ok"] is True
    states = _attempts(rig)
    assert [a[1] for a in states] == ["refused", "placed"] and states[0][0] != states[1][0]
    assert len(rig.hub.orders) == 1 and rig.hub.reserved == 2


# ── 2. two submissions at once ────────────────────────────────────────────────

def test_two_submissions_at_once_are_one_order_and_both_get_its_link(rig):
    rig.hub.delay = 0.3

    async def both():
        return await asyncio.gather(_a_order(rig), _a_order(rig))
    a, b = asyncio.run(both())
    assert a["ok"] and b["ok"]
    assert a["order_number"] == b["order_number"] == "WA-1"
    assert a["order_url"] == b["order_url"] and a["order_url"].startswith("https://neema.example/api/r/")
    assert sum(1 for x in (a, b) if x.get("already_created")) == 1
    assert len(rig.hub.posts) == 1                 # the second waited for the first's answer
    assert len(rig.hub.orders) == 1 and rig.hub.reserved == 2
    assert len(_attempts(rig)) == 1 and len(_order_rows(rig)) == 1


def test_only_one_open_attempt_can_exist_for_a_thread(rig):
    """The database itself refuses a second open attempt — the guard does not
    rest on the order in which two requests happened to read."""
    from app.services import checkout

    async def go():
        async with rig.maker() as db:
            f = dict(channel="whatsapp", store_key=WA, fingerprint="f1")
            await checkout.store().create(db, client_request_id=checkout.new_request_id(), **f)
            with pytest.raises(checkout.Conflict):
                await checkout.store().create(db, client_request_id=checkout.new_request_id(), **f)
    asyncio.run(go())
    assert len(_attempts(rig)) == 1


# ── 3. a restart before Neema recorded the answer ─────────────────────────────

def test_a_restart_before_the_answer_was_recorded_finds_the_same_order(rig):
    rig.state["die_after_hub"] = 1                 # the hub answered; the process stopped
    with pytest.raises(SystemExit):
        _order(rig)
    assert len(rig.hub.orders) == 1 and _order_rows(rig) == []
    (rid, state, oid, _t), = _attempts(rig)
    assert state == "pending" and oid is None      # the id survived; the answer did not

    # straight after the restart the earlier submission still holds the attempt:
    # nothing is promised, nothing is created
    from app.services import checkout
    checkout.WAIT_S = 0.05
    try:
        soon = _order(rig)
    finally:
        checkout.WAIT_S = 30.0
    assert soon["order_placed"] is False and "NOT CONFIRMED YET" in soon["error"]
    assert len(rig.hub.posts) == 1

    _lease_runs_out(rig)
    out = _order(rig)
    assert out["ok"] is True and out["order_number"] == "WA-1" and out["order_url"]
    assert {p["client_request_id"] for p in rig.hub.posts} == {rid}
    assert len(rig.hub.orders) == 1 and rig.hub.reserved == 2
    rows = _order_rows(rig)
    assert len(rows) == 1 and rows[0][0] == 1 and rows[0][2] == out["order_url"]
    assert _attempts(rig)[0][1] == "placed"


def test_an_order_already_on_record_is_not_written_twice(rig, monkeypatch):
    """The order row was saved, the attempt was not closed, and the cart was
    not cleared: the next try gets the same hub order and the SAME row."""
    from app.services import checkout
    from app.agent import cart as cartmod
    real_placed, real_clear = checkout.placed, cartmod.clear_cart

    async def lost(*a, **k):
        raise RuntimeError("database went away")

    async def not_cleared(*a, **k):
        return {"items": []}
    monkeypatch.setattr(checkout, "placed", lost)
    monkeypatch.setattr(cartmod, "clear_cart", not_cleared)
    first = _order(rig)
    assert first["ok"] and len(_order_rows(rig)) == 1 and _attempts(rig)[0][1] == "pending"
    monkeypatch.setattr(checkout, "placed", real_placed)
    monkeypatch.setattr(cartmod, "clear_cart", real_clear)
    _lease_runs_out(rig)
    again = _order(rig)
    assert again["ok"] and again["order_number"] == first["order_number"]
    assert again["order_url"] == first["order_url"]
    assert len(_order_rows(rig)) == 1 and len(rig.hub.orders) == 1 and rig.hub.reserved == 2


# ── 4. a new purchase of the same items ───────────────────────────────────────

def test_the_same_items_bought_again_are_a_new_order_with_a_new_id(rig):
    first = _order(rig)
    assert first["ok"] and first["order_number"] == "WA-1"

    # the cart is rebuilt with the same things but the customer has said nothing
    # new: that is the same checkout, and the same order comes back
    rig.state["cart"] = [dict(i) for i in CART]
    echo = _order(rig)
    assert echo["already_created"] and echo["order_number"] == "WA-1" and echo["order_url"] == first["order_url"]
    assert len(rig.hub.posts) == 1 and len(rig.hub.orders) == 1

    # the customer comes back and confirms the same things again: a new purchase
    _says(rig, "Yes please, the same two trays again")
    rig.state["cart"] = [dict(i) for i in CART]
    second = _order(rig)
    assert second["ok"] and "already_created" not in second and second["order_number"] == "WA-2"
    ids = [a[0] for a in _attempts(rig)]
    assert len(ids) == 2 and ids[0] != ids[1]
    assert [p["client_request_id"] for p in rig.hub.posts] == ids
    # one order and one reservation for EACH attempt
    assert len(rig.hub.orders) == 2 and rig.hub.reserved == 4
    assert [r[0] for r in _order_rows(rig)] == [1, 2]


def test_a_changed_order_after_an_unanswered_attempt_tells_the_team_and_uses_a_new_id(rig):
    rig.hub.lose_answers = 2
    assert _order(rig)["order_placed"] is False
    _lease_runs_out(rig)
    rig.state["cart"] = [dict(CART[0], qty=3)]     # the customer changed the quantity
    out = _order(rig)
    assert out["ok"] is True
    states = _attempts(rig)
    assert [a[1] for a in states] == ["superseded", "placed"] and states[0][0] != states[1][0]
    note = next(n for n in _notes(rig) if "earlier order attempt" in n)
    assert states[0][0] in note and "Golden Communion Tray ×2" in note and "cancel it" in note


# ── 5. the currency and the total they accepted ───────────────────────────────

def test_a_kenyan_number_quoted_in_dollars_sends_the_agreed_currency(rig):
    """The phone says Kenya; the customer was quoted, and agreed, USD. With the
    hub's currency field configured the order is asked for in USD and the
    hub's USD total is checked against the quote."""
    rig.settings.hub_checkout_currency_field = "currency_code"
    rig.hub.honours_currency = "currency_code"
    out = _order(rig, currency="USD")
    body = rig.hub.posts[0]
    assert body["customer_country_code"] == "KE" and body["currency_code"] == "USD"
    assert out["ok"] and out["currency"] == "USD" and out["total"] == 440
    assert out["quoted_total"] == 440 and out["say_total_as"] == "USD 440"
    assert out["order_url"] and "link_held" not in out
    state = _order_rows(rig)[0][3]
    assert state["checkout"]["accepted"] == {"total": 440, "currency": "USD"} and "link_held" not in state


def test_when_the_hub_ignores_the_agreed_currency_no_link_goes_out(rig):
    rig.settings.hub_checkout_currency_field = "currency_code"     # asked for USD…
    rig.hub.honours_currency = None                                # …recorded in KES
    out = _order(rig, currency="USD")
    assert out["ok"] and out["order_number"] == "WA-1" and out["link_held"] is True
    assert "order_url" not in out and "payment_url" not in out and "say_total_as" not in out
    assert out["total_unconfirmed"] == {"accepted": "USD 440", "order_recorded_as": "KES 44,000"}
    assert "NO link" in out["next_step"]
    assert any("customer accepted USD 440" in n and "KES 44,000" in n and "NOT" in n for n in _notes(rig))
    assert _order_rows(rig)[0][3]["link_held"] == "currency"

    async def status():
        async with rig.maker() as db:
            ctx = rig.tools.ToolContext(db=db, redis=rig.redis, wa_id=WA, currency="USD", channel="whatsapp")
            return await rig.tools.run_tool("check_order_status", {}, ctx)
    st = asyncio.run(status())
    assert st["found"] and st["payment_url"] is None and st["link_held"] is True


def test_without_a_configured_field_the_hub_base_currency_is_checked_like_for_like(rig):
    """No currency field is configured (the hub's name for it is unconfirmed):
    nothing is invented into the request, and the hub's KES total is checked
    against the same cart in KES — the international order goes on as before."""
    out = _order(rig, currency="USD")
    assert "currency_code" not in rig.hub.posts[0]
    assert out["ok"] and out["order_url"] and "link_held" not in out
    assert out["say_total_as"] == "USD 440" and out["currency"] == "KES"
    assert any("INTERNATIONAL ORDER #WA-1" in n and "USD 440" in n for n in _notes(rig))


def test_a_changed_total_is_explained_and_confirmed_before_the_link(rig):
    rig.hub.total = 45500                          # the hub's order is KES 1,500 more
    out = _order(rig)
    assert out["ok"] and out["order_number"] == "WA-1" and out["link_held"] is True
    assert "order_url" not in out and "payment_url" not in out
    assert out["total_changed"] == {"accepted": "KES 44,000", "order_total": "KES 45,500",
                                    "difference": "KES 1,500 more"}
    assert "they accepted KES 44,000" in out["next_step"] and "Give NO link" in out["next_step"]
    assert any("accepted KES 44,000" in n and "KES 45,500" in n for n in _notes(rig))

    # they have not answered yet: asked again, still no link, no second order
    again = _order(rig)
    assert again["link_held"] is True and "order_url" not in again and len(rig.hub.posts) == 1

    # a "yes" from BEFORE the notice does not count
    _says(rig, "Yes, go ahead", seconds_ahead=-3600)
    assert "order_url" not in _order(rig)

    # the payment reminder does not carry the link meanwhile
    from app.jobs import payment_followup

    async def unpaid():
        async with rig.maker() as db:
            _sql(rig, "UPDATE order_events SET created_at = now() - interval '5 hours'")
            return await payment_followup.find_unpaid(db, None)
    assert asyncio.run(unpaid()) == []

    _says(rig, "Okay, that's fine, go ahead")
    released = _order(rig)
    assert released["revised_total_confirmed"] is True and released["order_number"] == "WA-1"
    assert released["order_url"].startswith("https://neema.example/api/r/")
    assert released["say_total_as"] == "KES 45,500"
    assert "link_held" not in _order_rows(rig)[0][3]
    assert len(rig.hub.orders) == 1 and rig.hub.reserved == 2


def test_a_wrong_price_on_an_international_order_is_told_in_their_currency(rig):
    rig.hub.total = 48400                          # 10% over the cart's KES 44,000
    out = _order(rig, currency="USD")
    assert out["link_held"] is True and "order_url" not in out
    assert out["total_changed"] == {"accepted": "USD 440", "order_total": "about USD 484 (KES 48,400)",
                                    "difference": "USD 44 more"}


# ── the parcel's recipient is not the buyer ───────────────────────────────────

def test_the_recipient_and_the_buyer_are_kept_apart(rig):
    delivery = {"method": "delivery", "recipient_name": "Rev. Otieno", "recipient_phone": "0711000222",
                "address": "Milimani, near the cathedral", "town": "Kisumu", "country": "Kenya"}
    out = _order(rig, {"notes": "needed by Sunday", "delivery": delivery})
    assert out["ok"]
    body = rig.hub.posts[0]
    # the hub's customer is the BUYER
    assert body["new_customer"] == {"first_name": "Joy", "phone": WA}
    # the recipient rides the order notes, named as the recipient
    assert ("Deliver to: Rev. Otieno, 0711000222 — Milimani, near the cathedral, Kisumu, Kenya "
            f"(parcel recipient; the buyer is Joy, {WA})") in body["notes"]
    assert "delivery" not in body                  # no unconfirmed field name in the request
    kept = _order_rows(rig)[0][3]["checkout"]
    assert kept["buyer"] == {"name": "Joy", "phone": WA}
    assert kept["delivery"]["recipient_name"] == "Rev. Otieno" and kept["delivery"]["town"] == "Kisumu"


def test_the_structured_delivery_is_sent_under_the_configured_name(rig):
    rig.settings.hub_checkout_delivery_field = "delivery"
    _order(rig, {"delivery": {"method": "pickup", "recipient_name": "Sr. Agnes"}})
    assert rig.hub.posts[0]["delivery"] == {"method": "pickup", "recipient_name": "Sr. Agnes"}
    assert "Collection by: Sr. Agnes (parcel recipient; the buyer is Joy" in rig.hub.posts[0]["notes"]


def test_a_changed_recipient_is_a_different_checkout(rig):
    from app.services import checkout
    a = checkout.fingerprint(WA, CART, "KES", {"recipient_name": "Rev. Otieno"})
    assert a != checkout.fingerprint(WA, CART, "KES", {"recipient_name": "Sr. Agnes"})
    assert a != checkout.fingerprint(WA, CART, "USD", {"recipient_name": "Rev. Otieno"})
    assert a == checkout.fingerprint(WA, list(reversed(CART)), "KES", {"recipient_name": "Rev. Otieno"})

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
        self.race_without_link = 0        # answer like the unique-index branch: no customer link
        self.refuse = 0                   # answer 422 this many times, saving nothing
        self.on_post = None               # called as each order request arrives
        self.usd = {50: 220}
        self.transform_saved_items = None
        self.reply_currency = None

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/customers/search"):
            return httpx.Response(200, json={"data": []})
        if request.method == "GET" and "/admin/orders/" in request.url.path:
            order_id = int(request.url.path.rsplit("/", 1)[-1])
            saved = next((o for o in self.orders if o["order_id"] == order_id), None)
            if saved is None:
                return httpx.Response(404, json={})
            return httpx.Response(200, json={"order": {
                "id": order_id, "order_number": saved["order_number"], "customer_id": saved["order"]["customer_id"],
                "status": "pending", "payment_status": "unpaid",
            }})
        body = json.loads(request.content)
        self.posts.append(body)
        if self.on_post:
            self.on_post(body)
        if self.refuse:
            self.refuse -= 1
            return httpx.Response(422, json={"message": "The outlet is closed."})
        if self.delay:
            await asyncio.sleep(self.delay)
        # ── the hub's own validation (PosController::createPendingOrder,
        #    SellableCurrency::chosen — read at bethany-house 51b91b5) ──
        country = str(body.get("customer_country_code") or "").upper()
        asked = str(body.get("currency_code") or "").upper()
        abroad = bool(country) and country != "KE"
        if len(str(body.get("notes") or "")) > 1000:
            return httpx.Response(422, json={"message": "The notes field must not be greater than 1000 characters."})
        if len(str(body.get("client_request_id") or "")) > 64:
            return httpx.Response(422, json={"message": "The client request id field must not be greater than 64 characters."})
        if asked and not abroad:
            return httpx.Response(422, json={"message": "A customer in Kenya pays in shillings. Set the "
                                                        "customer's country first to bill in another currency."})
        if asked == "KES" and abroad and not str(body.get("currency_reason") or "").strip():
            return httpx.Response(422, json={"message": "Say why a customer abroad is billed in KES."})
        rid = body.get("client_request_id")
        order = self.by_request.get(rid) if rid else None
        if order is not None and self.race_without_link:
            # the unique-index branch: the winner's order, WITHOUT public_url / public_token
            self.race_without_link -= 1
            return httpx.Response(200, json={k: v for k, v in order.items()
                                             if k not in ("public_url", "public_token", "order")} | {"replay": True})
        if order is None:
            n = len(self.orders) + 1
            ccy = asked or ("USD" if abroad else "KES")
            lines = body.get("items") or []
            if ccy == "USD":
                total = sum(self.usd[ln["product_id"]] * ln["quantity"] for ln in lines)
            else:
                total = sum(ln["unit_price"] * ln["quantity"] for ln in lines)
            saved_items = [
                {"product_id": line["product_id"], "variant_id": line.get("variant_id"),
                 "quantity": line["quantity"],
                 "unit_price": self.usd[line["product_id"]] if ccy == "USD" else line["unit_price"],
                 "discount_amount": 0}
                for line in lines
            ]
            if self.transform_saved_items:
                self.transform_saved_items(saved_items)
            order = {"order_id": n, "order_number": f"WA-{n}",
                     "total_amount": self.total if self.total is not None else total,
                     "currency_code": self.reply_currency or ccy, "order": {"items": saved_items, "customer_id": 84},
                     "public_url": f"https://hub/order/tok{n}",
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
        return state.get("catalog", [TRAY])

    async def fake_identity(ctx):
        return WA, "Joy", state.get("person_id")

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


def _lives_in(rig, iso, *, by="stated", confidence="high", attr="probable_country"):
    """The buyer's own record places them in this country (services/geography)."""
    async def go():
        from app.models.person import Person
        async with rig.maker() as db:
            p = Person(display_name="Joy", state={"geo": {attr: {
                "value": iso, "by": by, "confidence": confidence,
                "at": datetime.now(timezone.utc).isoformat()}}})
            db.add(p)
            await db.commit()
            return p.id
    rig.state["person_id"] = asyncio.run(go())


def _neema_says(rig, text, *, seconds_ahead=1):
    """Neema's own message in the thread."""
    async def go():
        from app.models.message import Message, MsgDirection, MsgSender
        async with rig.maker() as db:
            db.add(Message(wa_id=WA, channel="whatsapp", conversation_id=rig.conv_id,
                           direction=MsgDirection.outbound, sender=MsgSender.ai, text=text,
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


# ── 5. the currency and the total they accepted — by the HUB'S OWN RULE ──────
# bethany-house SellableCurrency (51b91b5): a customer in Kenya, or with no
# country, pays in shillings and a currency_code is refused (422); a customer
# abroad is billed in dollars unless a currency_code names another.

def test_a_kenyan_number_living_abroad_is_billed_in_the_dollars_they_agreed(rig):
    """The NUMBER is Kenyan; the buyer told us they live in Uganda and agreed a
    USD quote. The hub is sent the country they are IN, and the currency."""
    _lives_in(rig, "UG")
    out = _order(rig, currency="USD")
    body = rig.hub.posts[0]
    assert body["customer_country_code"] == "UG" and body["currency_code"] == "USD"
    assert out["ok"] and out["currency"] == "USD" and out["total"] == 440
    assert out["quoted_total"] == 440 and out["say_total_as"] == "USD 440"
    assert out["order_url"] and "link_held" not in out
    state = _order_rows(rig)[0][3]
    assert state["checkout"]["accepted"] == {"total": 440, "currency": "USD"} and "link_held" not in state


def test_a_dollar_quote_for_a_buyer_recorded_in_kenya_creates_nothing(rig):
    """Agreed USD, but nothing places them outside Kenya: the hub would refuse
    the currency, and without it would bill KES. No order is made in a
    currency nobody accepted, and no KES link follows a USD quote."""
    out = _order(rig, currency="USD")
    assert out["order_placed"] is False and "no order was created" in out["error"]
    assert "USD 440" in out["error"] and "KES" in out["error"]
    assert "ask which country they are in" in out["next_step"]
    assert "order_url" not in out and "order_number" not in out
    assert rig.hub.posts == [] and rig.hub.orders == [] and _attempts(rig) == [] and _order_rows(rig) == []
    assert rig.state["cleared"] == 0

    # they say where they live; the same checkout now goes through, in dollars
    _lives_in(rig, "US")
    ok = _order(rig, currency="USD")
    assert ok["ok"] and ok["currency"] == "USD" and ok["order_url"]
    assert rig.hub.posts[0]["customer_country_code"] == "US"


def test_shillings_for_a_buyer_abroad_go_to_a_colleague(rig):
    """The hub bills a customer abroad in KES only with a stated reason — a
    person's decision. Neema does not write the reason herself."""
    _lives_in(rig, "UG")
    out = _order(rig, currency="KES")
    assert out["order_placed"] is False and out["team_told"] is True
    assert rig.hub.posts == [] and _attempts(rig) == []
    assert any("agreed to pay in KES" in n and "NOT placed" in n for n in _notes(rig))


def test_a_residence_staff_confirmed_outranks_the_number_and_what_was_said(rig):
    from app.services import checkout

    async def go():
        from app.models.person import Person
        async with rig.maker() as db:
            p = Person(display_name="Joy", state={"geo": {
                "confirmed_residence": {"value": "ZA", "by": "operator", "confidence": "confirmed"},
                "probable_country": {"value": "UG", "by": "stated", "confidence": "high"}}})
            db.add(p)
            await db.commit()
            return await checkout.store().buyer_country(db, p.id), await checkout.store().buyer_country(db, None)
    assert asyncio.run(go()) == ("ZA", None)


def test_a_currency_the_hub_did_not_use_never_releases_a_link(rig):
    """Whatever the request said, the answer decides: an order recorded in
    another currency than the one accepted hands out no link."""
    _lives_in(rig, "UG")
    real = rig.hub.__class__.__call__

    async def kes_anyway(self, request):
        resp = await real(self, request)
        if request.url.path.endswith("/pending-order") and resp.status_code == 200:
            body = json.loads(resp.content)
            body.update(currency_code="KES", total_amount=44000)
            return httpx.Response(200, json=body)
        return resp
    rig.hub.__class__.__call__ = kes_anyway
    try:
        out = _order(rig, currency="USD")
    finally:
        rig.hub.__class__.__call__ = real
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
    # and a "yes" does not release a link held for the wrong currency
    _neema_says(rig, "Your order is recorded; a colleague will confirm how to pay in USD.")
    _says(rig, "Yes, go ahead", seconds_ahead=5)
    rig.state["cart"] = []
    assert "order_url" not in _order(rig, currency="USD")


def test_status_checks_the_named_order_and_keeps_other_orders_private(rig, monkeypatch):
    from app.models.checkout_attempt import CheckoutAttempt
    from app.models.order_event import OrderEvent

    looked_up = []

    async def live(order_id, redis):
        looked_up.append(order_id)
        return {"status": "shipped" if order_id == 901 else "pending"}

    monkeypatch.setattr("app.core.hub_client.fetch_order_status", live)

    async def verify():
        async with rig.maker() as db:
            for order_id, contact in ((901, WA), (902, WA), (903, "254700000999")):
                db.add(OrderEvent(id=f"test-{order_id}", wa_id=contact,
                                  hub_order_id=order_id, hub_order_number=f"WA-DEMO-{order_id}"))
            db.add(CheckoutAttempt(channel="whatsapp", store_key="web_fixture",
                                   client_request_id="test-attempt", fingerprint="test", state="placed",
                                   hub_order_id=901))
            await db.commit()
            ctx = rig.tools.ToolContext(db=db, redis=rig.redis, wa_id=WA)
            assert (await rig.tools.run_tool("check_order_status", {}, ctx))["ambiguous"]
            ctx.customer_words = ("Has WA-DEMO-901 shipped?",)
            selected = await rig.tools.run_tool("check_order_status", {"order_number": "WA-DEMO-902"}, ctx)
            assert selected["order_number"] == "WA-DEMO-901" and selected["milestones"] == ["shipped"]
            ctx.customer_words = ("Please tell me about WA-DEMO-903.",)
            assert not (await rig.tools.run_tool("check_order_status", {}, ctx))["found"]
            ctx.public_comment = True
            assert not (await rig.tools.run_tool("check_order_status", {"order_number": "WA-DEMO-901"}, ctx))["found"]
            web = rig.tools.ToolContext(db=db, redis=rig.redis, wa_id="web_fixture")
            assert (await rig.tools.run_tool("check_order_status", {}, web))["order_number"] == "WA-DEMO-901"
    asyncio.run(verify())
    assert looked_up == [901, 901]


def test_hub_outage_uses_only_dated_confirmed_status_of_the_linked_order(rig, monkeypatch):
    from app.agent.review import status_without_source
    from app.models.order_event import OrderEvent

    assert _order(rig)["ok"]
    assert _order_rows(rig)[0][3]["hub_customer_id"] == 84

    async def verify():
        async with rig.maker() as db:
            row = (await db.scalars(sa.select(OrderEvent))).one()
            at = "2026-12-08T12:00:00+00:00"
            row.state = {**row.state, "hub_seen": {
                "status": {"v": "shipped", "at": at, "explicit": True},
                "fulfillment": {"v": "delivered", "at": at},  # legacy inferred event, no proof
            }}
            await db.commit()
            ctx = rig.tools.ToolContext(db=db, redis=rig.redis, wa_id=WA)

            async def unavailable(order_id, redis):
                raise httpx.ConnectError("Hub unavailable")

            monkeypatch.setattr("app.core.hub_client.fetch_order_status", unavailable)
            report = await rig.tools.run_tool("check_order_status", {}, ctx)
            assert report["found"] and report["live"] is False and report["payment_url"] is None
            assert [entry.get("status") for entry in report["last_confirmed"]] == ["shipped"]
            assert not report["milestones"]
            tools = [{"tool": "check_order_status", "out": report}]
            assert status_without_source("Your order has been shipped.", tools, [])
            assert not status_without_source(
                "Your order was last confirmed shipped at 08 Dec 2026, 15:00 EAT. I can’t yet verify its current status.",
                tools, [],
            )
            assert status_without_source(
                "Your order was last confirmed delivered at 08 Dec 2026, 15:00 EAT. I can't confirm the current status.",
                tools, [],
            )

            async def revoked(order_id, redis):
                request = httpx.Request("GET", "https://hub.invalid/order/1")
                raise httpx.HTTPStatusError("not found", request=request,
                                            response=httpx.Response(404, request=request))

            monkeypatch.setattr("app.core.hub_client.fetch_order_status", revoked)
            hidden = await rig.tools.run_tool("check_order_status", {}, ctx)
            assert not hidden["found"] and "last_confirmed" not in hidden

            async def buyer_changed(order_id, redis):
                return {"hub_customer_id": 85, "status": "shipped"}

            monkeypatch.setattr("app.core.hub_client.fetch_order_status", buyer_changed)
            changed = await rig.tools.run_tool("check_order_status", {}, ctx)
            assert not changed["found"] and "order_number" not in changed
    asyncio.run(verify())


def test_a_changed_total_is_released_only_by_a_yes_to_the_revised_figure(rig):
    rig.hub.total = 45500                          # the hub's order is KES 1,500 more
    _says(rig, "Yes, KES 44,000 is fine, go ahead", seconds_ahead=-5)      # their yes to the ORIGINAL price
    out = _order(rig)
    assert out["ok"] and out["order_number"] == "WA-1" and out["link_held"] is True
    assert "order_url" not in out and "payment_url" not in out
    assert out["total_changed"] == {"accepted": "KES 44,000", "order_total": "KES 45,500",
                                    "difference": "KES 1,500 more"}
    assert "they accepted KES 44,000" in out["next_step"] and "Give NO link" in out["next_step"]
    assert any("accepted KES 44,000" in n and "KES 45,500" in n for n in _notes(rig))

    # nothing has been SHOWN to them yet: the earlier yes releases nothing
    again = _order(rig)
    assert again["link_held"] is True and "order_url" not in again and len(rig.hub.posts) == 1
    _says(rig, "Yes please", seconds_ahead=1)      # a yes, but before any message of ours carried the figure
    assert "order_url" not in _order(rig)

    # Neema tells them the revised total
    _neema_says(rig, "Your order came to KES 45,500, not the KES 44,000 you accepted — KES 1,500 more. "
                     "Are you happy to go ahead at KES 45,500?", seconds_ahead=2)
    assert "order_url" not in _order(rig)          # shown, not yet answered

    # THE REVIEW'S CASE: they ask why — their earlier yes must not release the link
    _says(rig, "Why did it change?", seconds_ahead=3)
    asked = _order(rig)
    assert "order_url" not in asked and asked["link_held"] is True
    assert "not a yes to the revised total" in asked["customer_has_not_accepted"]
    _says(rig, "Yes but why is it more?", seconds_ahead=4)       # still a question
    assert "order_url" not in _order(rig)
    _says(rig, "No, that is too expensive", seconds_ahead=5)     # a refusal
    assert "order_url" not in _order(rig)

    # the payment reminder does not carry the link meanwhile
    from app.jobs import payment_followup

    async def unpaid():
        async with rig.maker() as db:
            _sql(rig, "UPDATE order_events SET created_at = now() - interval '5 hours'")
            return await payment_followup.find_unpaid(db, None)
    assert asyncio.run(unpaid()) == []

    # their yes to the revised figure, after it was shown
    _says(rig, "Okay, that's fine, go ahead", seconds_ahead=6)
    released = _order(rig)
    assert released["revised_total_confirmed"] is True and released["order_number"] == "WA-1"
    assert released["order_url"].startswith("https://neema.example/api/r/")
    assert released["say_total_as"] == "KES 45,500"
    assert "link_held" not in _order_rows(rig)[0][3]
    assert len(rig.hub.orders) == 1 and rig.hub.reserved == 2


def test_the_hubs_race_answer_without_a_link_is_asked_again_for_it(rig):
    """The hub's unique-index branch returns the winner's order with no
    public_url. The same id asked once more returns it."""
    from app.services import checkout

    async def lost_the_race():
        # the twin request already made the order in the hub under this id
        async with rig.maker() as db:
            att = await checkout.store().create(db, client_request_id="11111111-2222-3333-4444-555555555555",
                                                channel="whatsapp", store_key=WA,
                                                fingerprint=checkout.fingerprint(WA, CART, "KES", {}))
            return att
    att = asyncio.run(lost_the_race())
    rig.hub.by_request[att["client_request_id"]] = {
        "order_id": 1, "order_number": "WA-1", "total_amount": 44000, "currency_code": "KES",
        "public_url": "https://hub/order/tok1", "public_token": "tok1",
        "order": {"items": [{"product_id": 50, "variant_id": None, "quantity": 2,
                             "unit_price": 22000, "discount_amount": 0}]}}
    rig.hub.orders.append(rig.hub.by_request[att["client_request_id"]])
    rig.hub.race_without_link = 1
    out = _order(rig)
    assert out["ok"] and out["order_number"] == "WA-1"
    assert out["order_url"].startswith("https://neema.example/api/r/")
    assert _sql(rig, "SELECT hub_public_url FROM order_events")[0][0] == "https://hub/order/tok1"
    assert len(rig.hub.posts) == 2 and len({p["client_request_id"] for p in rig.hub.posts}) == 1
    assert len(rig.hub.orders) == 1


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
    assert body["notes"].startswith(
        "Deliver to: Rev. Otieno, 0711000222 — Milimani, near the cathedral, Kisumu, Kenya "
        f"(parcel recipient; the buyer is Joy, {WA}).")
    # the hub takes no recipient / address field: nothing but its own fields is sent
    assert set(body) <= {"outlet_id", "channel", "source_channel", "notes", "items", "production_items",
                         "customer_country_code", "currency_code", "client_request_id",
                         "customer_id", "new_customer"}
    kept = _order_rows(rig)[0][3]["checkout"]
    assert kept["buyer"] == {"name": "Joy", "phone": WA}
    assert kept["delivery"]["recipient_name"] == "Rev. Otieno" and kept["delivery"]["town"] == "Kisumu"


def test_the_recipient_survives_the_hubs_notes_limit(rig):
    """The hub has no recipient or address field and refuses notes over 1,000
    characters (422 — the whole order). The delivery line leads the notes and
    the rest is cut to fit."""
    long_notes = "; ".join(f"line {i}: the customer said something that matters to the workshop" for i in range(40))
    assert len(long_notes) > 1500
    out = _order(rig, {"notes": long_notes,
                       "delivery": {"method": "pickup", "recipient_name": "Sr. Agnes"}})
    assert out["ok"], out
    notes = rig.hub.posts[0]["notes"]
    assert len(notes) <= 1000 and notes.endswith("…")
    assert notes.startswith(f"Collection by: Sr. Agnes (parcel recipient; the buyer is Joy, {WA}).")


def test_a_changed_recipient_is_a_different_checkout(rig):
    from app.services import checkout
    a = checkout.fingerprint(WA, CART, "KES", {"recipient_name": "Rev. Otieno"})
    assert a != checkout.fingerprint(WA, CART, "KES", {"recipient_name": "Sr. Agnes"})
    assert a != checkout.fingerprint(WA, CART, "USD", {"recipient_name": "Rev. Otieno"})
    assert a == checkout.fingerprint(WA, list(reversed(CART)), "KES", {"recipient_name": "Rev. Otieno"})


def _accept_variant_quote(rig, monkeypatch, *, unknown=False):
    """Exercise the reply gate, provider acceptance, inbox save and real scribe."""
    from app.agent import review, runtime
    from app.services import customer_state, messaging

    tray = dict(TRAY, variants=[
        {"variant_id": 501, "sku": "TRAY-GOLD", "name": "Gold",
         "label": "Golden Communion Tray — Gold", "price_kes": 22000, "price_usd": 220,
         "prices": {"KES": 22000, "USD": 220}, "in_stock": True},
        {"variant_id": 502, "sku": "TRAY-SILVER", "name": "Silver",
         "label": "Golden Communion Tray — Silver", "price_kes": 22000, "price_usd": 220,
         "prices": {"KES": 22000, "USD": 220}, "in_stock": True},
    ])
    rig.state["catalog"] = [tray]
    rig.state["cart"] = [dict(CART[0], sku="TRAY-SILVER", name="Golden Communion Tray — Silver",
                              variant_id=502)]
    monkeypatch.setattr(rig.settings, "quote_follow_up_enabled", True)
    monkeypatch.setattr(customer_state, "note_llm", lambda: None)

    accepted = "Two of the Golden Communion Tray — Silver are KES 22,000 each."
    question = "How much for two of the Golden Communion Tray in silver?"
    sent = []

    async def post(recipient, text):
        sent.append(text)
        if unknown:
            raise messaging.SendOutcomeUnknown("provider acknowledgement lost")
        return "wamid.quoted-price"

    async def review_pass(*args, **kwargs):
        return {"ok": True, "issues": []}

    async def generated_turn(db, redis, key, text, llm, *, turn_facts, **kwargs):
        ctx = rig.tools.ToolContext(db=db, redis=redis, wa_id=key, currency="KES", read_only=True)
        out = await rig.tools.run_tool("search_catalog", {"query": TRAY["name"]}, ctx)
        log = [{"tool": "search_catalog", "input": {"query": TRAY["name"]}, "out": out}]
        reply, held, outcome = await runtime._gate_turn_reply(
            accepted, user_text=text, transcript=[{"role": "user", "content": text}], tool_log=log,
            ctx=ctx, currency="KES", channel="whatsapp", public_comment=False, llm=llm,
            sys_blocks=["rules", "market"], redis=redis, db=db, key=key,
        )
        assert outcome == "pass" and not held and reply == accepted
        turn_facts["tools"] = log
        return reply

    monkeypatch.setattr(messaging, "_send_waba", post)
    monkeypatch.setattr(review, "reviewer_verdict", review_pass)
    monkeypatch.setattr(runtime, "build_llm", lambda **kwargs: None)
    monkeypatch.setattr(runtime, "run_turn", generated_turn)
    _says(rig, question, seconds_ahead=-60)
    assert asyncio.run(runtime._run_and_send(rig.redis, WA, question, hold_line=False))
    assert sent == [accepted]
    outbound = _sql(rig, "SELECT text, raw_meta FROM messages WHERE direction = 'outbound'")
    assert outbound[0][0] == accepted
    return outbound[0][1]


@pytest.mark.parametrize("change", [
    None, "variant", "quantity", "currency", "price", "repriced", "retry", "cart_variant", "followup_sent",
])
def test_accepted_quote_saved_followup_and_hub_checkout_use_the_same_line(rig, monkeypatch, change):
    meta = _accept_variant_quote(rig, monkeypatch)
    assert meta["verified_quote"] == [
        {"name": "Golden Communion Tray — Silver", "product_id": 50, "variant_id": 502,
         "sku": "TRAY-SILVER", "quantity": 2, "currency": "KES", "price": 22000}
    ]
    drafts = _sql(rig, "SELECT draft FROM agent_actions WHERE kind = 'quote_follow_up'")
    assert len(drafts) == 1
    assert "2 × Golden Communion Tray — Silver at KES 22,000 each" in drafts[0][0]

    if change == "variant":
        rig.hub.transform_saved_items = lambda items: items[0].update(variant_id=501)
    elif change == "quantity":
        rig.hub.transform_saved_items = lambda items: items[0].update(quantity=1)
    elif change == "currency":
        rig.hub.reply_currency = "USD"
    elif change == "price":
        rig.hub.transform_saved_items = lambda items: items[0].update(unit_price=23000)
    elif change == "repriced":
        rig.state["cart"][0]["unit_price"] = 23000
        variant = rig.state["catalog"][0]["variants"][1]
        variant["price_kes"] = 23000
        variant["prices"] = {**variant["prices"], "KES": 23000}
    elif change == "retry":
        rig.hub.lose_answers = 1
    elif change == "cart_variant":
        rig.state["cart"][0].update(variant_id=501, sku="TRAY-GOLD", name="Golden Communion Tray — Gold")

    if change == "followup_sent":
        from app.models.agent_action import AgentAction
        from app.models.conversation import Conversation
        from app.services import actions
        from sqlalchemy import select

        async def send_followup():
            async with rig.maker() as db:
                conv = await db.get(Conversation, rig.conv_id)
                action = (await db.scalars(select(AgentAction).where(
                    AgentAction.conversation_id == conv.id, AgentAction.kind == "quote_follow_up"
                ))).one()
                await actions._send(db, rig.redis, conv, action.draft, action=action)

        asyncio.run(send_followup())
        last = _sql(rig, "SELECT raw_meta FROM messages WHERE direction = 'outbound' "
                          "ORDER BY created_at DESC LIMIT 1")[0][0]
        assert last["verified_quote"] == meta["verified_quote"]

    _says(rig, "Yes, please order those two in silver.", seconds_ahead=-1)
    result = _order(rig)
    if change == "cart_variant":
        assert not rig.hub.posts and result["order_placed"] is False
        assert "cart differs" in result["error"]
    elif change in ("variant", "quantity", "price"):
        assert result["order_lines_unconfirmed"] and "order_url" not in result
        _says(rig, "Yes, proceed.", seconds_ahead=3)
        assert "order_url" not in _order(rig)
        assert len(rig.hub.orders) == 1
    elif change == "currency":
        assert result["link_held"] and "order_url" not in result
        assert _order_rows(rig)[0][3]["link_held"] == "currency"
    elif change == "repriced":
        assert result["total_changed"]["accepted"] == "KES 44,000"
        assert result["total_changed"]["order_total"] == "KES 46,000"
        assert "order_url" not in result and "order_url" not in _order(rig)
    else:
        order = rig.hub.orders[0]
        assert order["currency_code"] == "KES" and order["total_amount"] == 44000
        assert order["order"]["items"] == [
            {"product_id": 50, "variant_id": 502, "quantity": 2, "unit_price": 22000, "discount_amount": 0}
        ]
        assert result["order_url"] and result["quoted_total"] == 44000
        assert len(rig.hub.orders) == 1 and rig.hub.reserved == 2
        if change == "retry":
            assert len(rig.hub.posts) == 2
            assert rig.hub.posts[0]["client_request_id"] == rig.hub.posts[1]["client_request_id"]


def test_unconfirmed_provider_delivery_cannot_plan_the_quote_followup(rig, monkeypatch):
    meta = _accept_variant_quote(rig, monkeypatch, unknown=True)
    assert meta["delivery"]["status"] == "unknown" and "verified_quote" not in meta
    assert _sql(rig, "SELECT draft FROM agent_actions WHERE kind = 'quote_follow_up'") == []

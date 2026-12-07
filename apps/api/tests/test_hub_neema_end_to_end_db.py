"""ONE CUSTOMER, END TO END — checkout, payment and dispatch, with every
external service simulated (review, 2026-11-30).

The story the review set:

    A returning till buyer messages on Messenger to buy for their church,
    declines a relevant add-on, changes the parcel recipient, and accepts a
    quote in the agreed currency. The hub's answer to the checkout is lost.

    → ONE hub order, ONE stock reservation, the payment applied to the
      CORRECT deal, and a dispatch update with working tracking.

What is real here: Postgres, Neema's tools (`capture_contact`, `update_cart`,
`create_order`), her sales-context builder, the hub client, the signed hub
webhook route, the event inbox, the order short link, the staff panel.

What is simulated: the hub (its catalogue is a fixture; its pending-order
endpoint dedupes on `client_request_id` and counts stock; its by-phone
history), Meta's Messenger send, the announcement writer, and — because no
model is run — the model's choice of tool calls, which this test scripts.
The persisted records and the outbound messages are what is asserted.
"""
import asyncio
import hashlib
import hmac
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

PSID = "psid-e2e-7001"
PHONE = "254712345678"                   # a KENYAN number; the quote is agreed in US dollars
SECRET = "topsecret"

TRAY = {"hub_product_id": 50, "sku": "TRAY-GOLD", "slug": "golden-communion-tray",
        "name": "Golden Communion Tray", "price": 22000, "price_usd": 220,
        "prices": {"KES": 22000, "USD": 220}, "aliases": [], "category": "Communion Items",
        "product_type": "simple", "is_producible": False, "in_stock": True, "variants": []}
CUPS = {"hub_product_id": 51, "sku": "CUPS-500", "slug": "communion-cups-500",
        "name": "Communion Cups (500)", "price": 1500, "price_usd": 15,
        "prices": {"KES": 1500, "USD": 15}, "aliases": [], "category": "Communion Items",
        "product_type": "simple", "is_producible": False, "in_stock": True, "variants": []}
USD = {50: 220, 51: 15}


class Hub:
    """The hub, simulated: by-phone history, and a pending-order endpoint that
    returns the same order for a `client_request_id` it has already seen."""

    def __init__(self):
        self.history = [{                 # what they bought at the TILL last month
            "id": 900, "order_number": "T-0900", "customer_id": 12, "status": "completed",
            "payment_status": "paid", "order_type": "pos", "channel": "till", "invoice_number": None,
            "total_amount": 3000, "subtotal": 3000, "currency_code": "KES",
            "created_at": (datetime.now(timezone.utc) - timedelta(days=30)).isoformat(),
            "items": [{"product_name": "Communion Cups (500)", "quantity": 2, "unit_price": 1500,
                       "total_price": 3000}]}]
        self.by_request, self.orders, self.posts = {}, [], []
        self.reserved = 0
        self.lose_answers = 0
        self.history_asked = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/orders/by-phone"):
            digits = "".join(ch for ch in request.url.params.get("phone", "") if ch.isdigit())
            self.history_asked.append(digits)
            orders = self.history if digits == PHONE else []
            return httpx.Response(200, json={
                "phone": "+2••••", "customers": [{"id": 12, "name": "Peter K", "phone": "07••"}] if orders else [],
                "orders": orders, "orders_total": len(orders), "orders_truncated": False,
                "stats": {"total_orders": len(orders), "recognised_orders": len(orders),
                          "total_spent": 3000 if orders else 0, "average_order_value": 3000,
                          "money_basis": "KES at the reporting rate", "last_order_date": None}})
        if path.endswith("/customers/search"):
            return httpx.Response(200, json={"data": [{"id": 12, "name": "Peter K", "phone": "0712345678"}]})
        if path.endswith("/pos/pending-order"):
            body = json.loads(request.content)
            self.posts.append(body)
            rid = body["client_request_id"]
            order = self.by_request.get(rid)
            if order is None:
                n = 5000 + len(self.orders) + 1
                lines = body.get("items") or []
                # the hub's own rule (SellableCurrency, bethany-house 51b91b5):
                # Kenya or no country pays in shillings and may not name another
                # currency; abroad pays in dollars here (UGX is not sellable)
                home = (body.get("customer_country_code") or "KE") == "KE"
                if home and body.get("currency_code"):
                    return httpx.Response(422, json={"message": "A customer in Kenya pays in shillings."})
                ccy = "KES" if home else (body.get("currency_code") or "USD")
                total = sum((USD[ln["product_id"]] if ccy == "USD" else ln["unit_price"]) * ln["quantity"]
                            for ln in lines)
                # the saved lines, as the live hub returns them (order.items) —
                # what Neema checks against the lines the customer accepted
                saved = [{"product_id": ln["product_id"], "variant_id": ln.get("variant_id"),
                          "quantity": ln["quantity"],
                          "unit_price": USD[ln["product_id"]] if ccy == "USD" else ln["unit_price"],
                          "discount_amount": 0} for ln in lines]
                order = {"order_id": n, "order_number": f"WA-{n}", "total_amount": total,
                         "currency_code": ccy, "public_url": f"https://hub.example/order/tok{n}",
                         "public_token": f"tok{n}", "order": {"items": saved}}
                self.orders.append(order)
                self.reserved += sum(ln["quantity"] for ln in lines)
                self.by_request[rid] = order
            if self.lose_answers:
                self.lose_answers -= 1
                raise httpx.ReadTimeout("timed out", request=request)
            return httpx.Response(200, json=order)
        return httpx.Response(404, json={})


class _Redis:
    def __init__(self):
        self.kv, self.published = {}, []

    async def get(self, k):
        return self.kv.get(k)

    async def set(self, k, v, nx=False, ex=None):
        if nx and k in self.kv:
            return None
        self.kv[k] = v
        return True

    async def setex(self, k, ttl, v):
        self.kv[k] = v

    async def delete(self, *keys):
        for k in keys:
            self.kv.pop(k, None)

    async def publish(self, ch, payload):
        self.published.append((ch, json.loads(payload)))


@pytest.fixture
def rig(fresh_db, monkeypatch):  # noqa: F811
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool
    import app.main  # noqa: F401
    import app.database as dbmod
    from app.agent import tools
    from app.core import hub_client
    from app.core.config import settings
    from app.routers import order_link
    from app.services import hub_events as he
    from app.services import meta_send

    eng = sa.create_engine(fresh_db)
    with eng.begin() as c:
        c.execute(sa.text("TRUNCATE hub_event_inbox, checkout_attempts, agent_actions, deals, intercepts, "
                          "order_events, messages, conversations, identifiers, identities, users, persons CASCADE"))
    eng.dispose()
    url = fresh_db.replace("postgresql+psycopg2://", "postgresql+asyncpg://")
    maker = async_sessionmaker(create_async_engine(url, poolclass=NullPool),
                               class_=AsyncSession, expire_on_commit=False)
    hub, sent = Hub(), []
    real = httpx.AsyncClient
    monkeypatch.setattr(hub_client.httpx, "AsyncClient",
                        lambda *a, **k: real(*a, transport=httpx.MockTransport(hub), **k))
    monkeypatch.setattr(dbmod, "AsyncSessionLocal", maker)
    monkeypatch.setattr(order_link, "AsyncSessionLocal", maker)
    for name, value in (("hub_api_token", "t"), ("hub_api_url", "https://hub.example"),
                        ("hub_outlet_id", 3), ("hub_events_secret", SECRET),
                        ("media_public_url", "https://neema.example")):
        monkeypatch.setattr(settings, name, value, raising=False)

    async def catalog(db_, redis_):
        return [TRAY, CUPS]

    async def no_promise(*a, **k):
        return None

    async def send(channel, recipient, text, **kw):          # Meta's Messenger send
        sent.append((channel, recipient, text))
        return None

    async def compose(db, redis, conv, brief):               # the announcement writer
        import re
        link = re.search(r"https?://\S+", brief)
        trk = re.search(r"\(tracking: ([^)]+)\)", brief)
        order = re.search(r"order (WA-\d+)", brief)
        if "payment" in brief.lower():
            return f"Thank you — payment received for {order.group(1)}. Receipt: {link.group(0)}"
        return (f"{order.group(1)} is on its way. Tracking: {trk.group(1)}. "
                f"Follow it here: {link.group(0)}")

    async def in_window(db, conv):
        return True

    async def not_opted(db, redis, conv, **kw):
        return False

    monkeypatch.setattr(tools.svc, "catalog_items", catalog)
    monkeypatch.setattr("app.services.promotions.granted_promise", no_promise)
    monkeypatch.setattr(meta_send, "send_to_channel", send)
    monkeypatch.setattr(he, "_compose_announcement", compose)
    monkeypatch.setattr(he, "_within_window", in_window)
    monkeypatch.setattr(he, "is_quiet_hours", lambda now=None: False)
    monkeypatch.setattr("app.services.intent.opted_out", not_opted)
    return types.SimpleNamespace(maker=maker, url=fresh_db, hub=hub, sent=sent, redis=_Redis(), tools=tools)


def _sql(rig, q, **p):
    eng = sa.create_engine(rig.url)
    with eng.begin() as c:
        res = c.execute(sa.text(q), p)
        rows = res.all() if res.returns_rows else []
    eng.dispose()
    return rows


def _run(coro):
    return asyncio.run(coro)


def _tool(rig, name, args, currency="USD"):
    async def go():
        async with rig.maker() as db:
            ctx = rig.tools.ToolContext(db=db, redis=rig.redis, wa_id=PSID, currency=currency,
                                        channel="messenger")
            return await rig.tools.run_tool(name, args, ctx)
    return _run(go())


def _says(rig, conv_id, text):
    async def go():
        from app.models.message import Message, MsgDirection, MsgSender
        async with rig.maker() as db:
            db.add(Message(channel="messenger", external_id=PSID, conversation_id=conv_id,
                           direction=MsgDirection.inbound, sender=MsgSender.user, text=text))
            await db.commit()
    _run(go())


def _hub_event(rig, event):
    from app.routers import hub_events as route
    raw = json.dumps(event).encode()
    sig = "sha256=" + hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()

    async def go():
        async def body():
            return raw
        req = types.SimpleNamespace(body=body, headers={"x-hub-events-signature": sig},
                                    app=types.SimpleNamespace(state=types.SimpleNamespace(redis=rig.redis)))
        resp = await route.receive_event(req)
        await asyncio.gather(*list(route._bg), return_exceptions=True)
        return resp.status_code
    return _run(go())


def test_a_returning_till_buyer_on_messenger_from_first_message_to_dispatch(rig):
    # ── they write on Messenger; an older, unpaid order of theirs is still open ──
    async def seed():
        from app.models.deal import Deal
        from app.models.order_event import OrderEvent
        from app.services.channel import get_or_create_conversation
        from app.services.identity import resolve_or_create_person
        async with rig.maker() as db:
            ident = await resolve_or_create_person(db, "messenger", PSID, source="test")
            conv = await get_or_create_conversation(db, "messenger", PSID)
            conv.person_id = ident.person_id
            conv.last_message_at = datetime.now(timezone.utc)
            # the number is THEIRS beyond their say-so: an M-Pesa payment matched
            # it on the earlier order (a self-reported number would bring no history)
            from app.models.person import Identifier, Person
            db.add(Identifier(person_id=ident.person_id, type="phone", value=f"+{PHONE}",
                              source="mpesa_payment", confidence="deterministic"))
            # and they have told us they live in Uganda, whatever the number says
            person = await db.get(Person, ident.person_id)
            person.state = {**(person.state or {}), "geo": {"probable_country": {
                "value": "UG", "by": "stated", "confidence": "high",
                "at": datetime.now(timezone.utc).isoformat()}}}
            old = Deal(conversation_id=conv.id, person_id=ident.person_id, title="an earlier enquiry",
                       stage="proposal", status="open")
            db.add(old)
            await db.flush()
            db.add(OrderEvent(id="old_1", wa_id=PHONE, person_id=ident.person_id, event_type="confirmed",
                              items=[], subtotal=1500, currency="KES", status="pending", channel="messenger",
                              hub_order_id=4000, hub_order_number="WA-4000", hub_push_status="pushed",
                              hub_total=1500, hub_currency="KES", state={"deal_id": str(old.id)},
                              created_at=datetime.now(timezone.utc) - timedelta(days=9)))
            await db.commit()
            return conv.id, ident.person_id, str(old.id)
    conv_id, person_id, old_deal = _run(seed())

    _says(rig, conv_id, "Hello, I need communion trays for our church. My number is +254 712 345678")
    got = _tool(rig, "capture_contact", {"name": "Peter Kamau", "phone": "+254 712 345678",
                                         "location": "Kampala, Uganda",
                                         "organization": "St Paul's Church Kampala"})
    assert got["ok"]

    # ── Neema knows them: the till purchase, read from the shop's record ──────
    async def context():
        from app.agent import memory
        async with rig.maker() as db:
            return await memory.build_memory_context(db, rig.redis, PSID, channel="messenger")
    ctx_text = _run(context())
    assert PHONE in rig.hub.history_asked
    assert "RETURNING CUSTOMER — 1 paid purchase(s)" in ctx_text
    assert "T-0900" in ctx_text and "at the shop" in ctx_text and "Communion Cups (500) ×2" in ctx_text

    # ── two trays for the church; the cups (a relevant add-on) are declined ───
    assert _tool(rig, "update_cart", {"action": "add", "product": "Golden Communion Tray", "quantity": 2}).get("items")
    _says(rig, conv_id, "No thanks, we still have cups. Just the two trays.")
    from app.services.declines import customer_declined
    assert customer_declined("No thanks") is True
    cart = _tool(rig, "get_cart", {})
    assert [i["name"] for i in cart["items"]] == ["Golden Communion Tray"]
    assert cart["currency"] == "USD" and cart["total"] == 440

    # ── the parcel was for Rev. Otieno; they change it to Sr. Agnes, then say yes ──
    _says(rig, conv_id, "Send it to Rev. Otieno at the cathedral")
    _says(rig, conv_id, "Sorry — send it to Sr. Agnes Nabirye instead, 0772000111. Yes, USD 440 is fine, go ahead.")

    # ── the checkout: the hub saves the order and its answer is LOST ──────────
    rig.hub.lose_answers = 1
    out = _tool(rig, "create_order", {
        "notes": "For St Paul's Church Kampala; needed before Christmas",
        "delivery": {"method": "delivery", "recipient_name": "Sr. Agnes Nabirye",
                     "recipient_phone": "0772000111", "address": "St Paul's Church, Namirembe Road",
                     "town": "Kampala", "country": "Uganda"}})
    assert out["ok"] is True, out
    number = out["order_number"]

    # ONE hub order, ONE stock reservation — asked twice, with one request id
    assert len(rig.hub.posts) == 2 and len({p["client_request_id"] for p in rig.hub.posts}) == 1
    assert len(rig.hub.orders) == 1 and rig.hub.reserved == 2
    body = rig.hub.posts[0]
    assert [(ln["product_id"], ln["quantity"]) for ln in body["items"]] == [(50, 2)]       # no cups
    # the country the BUYER is in, though the phone is Kenyan — which is what
    # lets the hub bill the agreed dollars
    assert body["customer_country_code"] == "UG" and body["currency_code"] == "USD"
    assert (out["currency"], out["total"], out["say_total_as"]) == ("USD", 440, "USD 440")
    # the BUYER is the hub's customer; the RECIPIENT is on the order as the recipient
    assert body["customer_id"] == 12 and "new_customer" not in body
    assert ("Deliver to: Sr. Agnes Nabirye, 0772000111 — St Paul's Church, Namirembe Road, Kampala, Uganda "
            f"(parcel recipient; the buyer is Peter, {PHONE})") in body["notes"]
    assert "Otieno" not in body["notes"]
    assert body["source_channel"] == "messenger"

    # what Neema's own records hold
    (att_state, att_order, tries), = _sql(rig, "SELECT state, hub_order_number, tries FROM checkout_attempts")
    assert (att_state, att_order, tries) == ("placed", number, 1)
    (o_state, short_ref, link, o_person), = _sql(
        rig, "SELECT state, short_ref, hub_payment_url, person_id FROM order_events WHERE hub_order_number = :n",
        n=number)
    assert o_person == person_id and link == out["order_url"] == f"https://neema.example/api/r/{short_ref}"
    assert o_state["checkout"]["accepted"] == {"total": 440, "currency": "USD"}
    assert o_state["checkout"]["buyer"] == {"name": "Peter", "phone": PHONE}
    assert o_state["checkout"]["delivery"]["recipient_name"] == "Sr. Agnes Nabirye"
    assert "link_held" not in o_state
    # the order has a deal of its own — not the earlier enquiry's
    new_deal = o_state["deal_id"]
    assert new_deal != old_deal
    assert dict(_sql(rig, "SELECT id::text, status FROM deals")) == {old_deal: "open", new_deal: "open"}
    # the team was told about an order paid from abroad; Neema stays on the thread
    assert _sql(rig, "SELECT intercept_mode FROM conversations")[0][0] == "ai"

    # ── the hub reports the payment: the CORRECT deal is closed ───────────────
    hub_id = rig.hub.orders[0]["order_id"]
    assert _hub_event(rig, {"id": "evt-pay-1", "type": "order.paid", "hub_order_id": hub_id,
                            "order_number": number, "customer_phone": f"+{PHONE}",
                            "payment_status": "paid", "amount": 440, "currency": "USD",
                            "occurred_at": datetime.now(timezone.utc).isoformat()}) == 200
    assert dict(_sql(rig, "SELECT id::text, status FROM deals")) == {old_deal: "open", new_deal: "won"}
    pay, fulfil = _sql(rig, "SELECT hub_payment_status, hub_fulfillment_status FROM order_events "
                            "WHERE hub_order_number = :n", n=number)[0]
    assert pay == "paid" and fulfil is None
    # the older order is untouched
    assert _sql(rig, "SELECT hub_payment_status FROM order_events WHERE id = 'old_1'")[0][0] is None
    assert rig.sent[-1][:2] == ("messenger", PSID)
    assert rig.sent[-1][2] == f"Thank you — payment received for {number}. Receipt: {link}"

    # ── the hub reports the dispatch, with tracking ───────────────────────────
    assert _hub_event(rig, {"id": "evt-ship-1", "type": "order.shipped", "hub_order_id": hub_id,
                            "order_number": number, "customer_phone": f"+{PHONE}",
                            "fulfillment_status": "shipped",
                            "tracking": {"carrier": "DHL", "number": "DHL-5567001"},
                            "occurred_at": datetime.now(timezone.utc).isoformat()}) == 200
    assert rig.sent[-1][2] == f"{number} is on its way. Tracking: DHL DHL-5567001. Follow it here: {link}"
    assert _sql(rig, "SELECT hub_fulfillment_status FROM order_events WHERE hub_order_number = :n",
                n=number)[0][0] == "shipped"

    # the tracking link WORKS: Neema's short link opens the hub's page for this order
    async def follow():
        from app.routers import order_link
        resp = await order_link.order_redirect(short_ref, types.SimpleNamespace())
        return resp.status_code, resp.headers["location"]
    assert _run(follow()) == (302, rig.hub.orders[0]["public_url"])

    # ── the records, at the end ───────────────────────────────────────────────
    inbox = {r[0]: r[1:] for r in _sql(rig, "SELECT id, state, effect, notify FROM hub_event_inbox")}
    assert inbox == {"evt-pay-1": ("done", "applied", "sent"), "evt-ship-1": ("done", "applied", "sent")}
    out_rows = _sql(rig, "SELECT text, raw_meta FROM messages WHERE direction = 'outbound' "
                         "AND raw_meta->>'hub_event' IS NOT NULL ORDER BY created_at")
    assert [r[1]["hub_event"] for r in out_rows] == ["evt-pay-1", "evt-ship-1"]
    assert all(r[1]["class"] == "transactional" for r in out_rows)
    assert len(rig.sent) == 2                                    # one thank-you, one dispatch update
    assert len(rig.hub.orders) == 1 and rig.hub.reserved == 2    # still one order, one reservation
    assert len(_sql(rig, "SELECT 1 FROM order_events WHERE hub_order_number = :n", n=number)) == 1
    # nothing was left for a person to untangle
    assert _sql(rig, "SELECT count(*) FROM intercepts WHERE action = 'flag'")[0][0] == 0

    # a redelivery of the payment event changes nothing and says nothing again
    assert _hub_event(rig, {"id": "evt-pay-1", "type": "order.paid", "hub_order_id": hub_id,
                            "order_number": number, "customer_phone": f"+{PHONE}",
                            "payment_status": "paid"}) == 200
    assert len(rig.sent) == 2

    # ── and the panel a colleague opens shows the same story ──────────────────
    async def panel():
        from app.routers import crm
        req = types.SimpleNamespace(app=types.SimpleNamespace(state=types.SimpleNamespace(redis=None)))
        async with rig.maker() as db:
            return await crm.get_customer(PSID, req, db=db, agent=None, channel="messenger")
    p = _run(panel())
    assert p["purchase_history"]["status"] == "ok"
    assert p["purchase_history"]["collected"] == [{"currency": "KES", "amount": 3000.0, "orders": 1}]
    assert p["location"] == "Kampala, Uganda" and p["organization"] == "St Paul's Church Kampala"
    assert uuid.UUID(new_deal)

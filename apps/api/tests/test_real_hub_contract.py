"""NEEMA AGAINST A REAL HUB (second review, 2026-11-30).

Every other test of the hub's side uses a simulation written from reading the
hub's code. These run Neema's own client, tools, webhook route and inbox
against a RUNNING hub (the bethany-house Laravel app on a disposable
database), so what is asserted is what the hub actually does.

They are skipped unless a test hub is named in the environment:

    HUB_CONTRACT_URL      http://127.0.0.1:8099
    HUB_CONTRACT_TOKEN    a Sanctum token of a hub user
    HUB_CONTRACT_OUTLET   the outlet id to sell from
    HUB_CONTRACT_SECRET   the hub's NEEMA_EVENTS_SECRET
    HUB_CONTRACT_LISTEN   port the hub's NEEMA_API_URL points at (default 8098)

How the test hub is built is in docs/intelligence/REAL_HUB_CONTRACT_TESTS.md.
Never point these at production: they create orders and record payments.
"""
import asyncio
import json
import os
import random
import threading
import types
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
import pytest
import sqlalchemy as sa

from tests.test_security_db import _reachable, _sync_url, fresh_db  # noqa: F401

URL = os.environ.get("HUB_CONTRACT_URL", "").rstrip("/")
TOKEN = os.environ.get("HUB_CONTRACT_TOKEN", "")
OUTLET = int(os.environ.get("HUB_CONTRACT_OUTLET", "0") or 0)
SECRET = os.environ.get("HUB_CONTRACT_SECRET", "")
LISTEN = int(os.environ.get("HUB_CONTRACT_LISTEN", "8098") or 8098)

pytestmark = pytest.mark.skipif(
    not (URL and TOKEN and OUTLET and SECRET) or "bethanyhouse.co.ke" in URL
    or not _sync_url() or not _reachable(_sync_url()),
    reason="needs a TEST hub (HUB_CONTRACT_* in the environment) and a reachable Postgres")

PSID = "psid-real-hub-1"


def _phone() -> str:
    """A fresh, real-looking Kenyan mobile for each test (the hub refuses
    placeholder numbers such as 0712345678)."""
    return "2547" + random.choice("0129") + "".join(random.choice("0123456789") for _ in range(7))


class Events:
    """Stands where Neema's public address would: receives the hub's own
    POSTs (body and signature exactly as sent) so a test can hand them to
    Neema's real webhook route — or refuse them, as an outage would."""

    def __init__(self):
        self.got: list[tuple[bytes, str]] = []
        self.refuse = 0
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("content-length") or 0))
                if outer.refuse:
                    outer.refuse -= 1
                    outer.refused.append(raw)
                    self.send_response(503)
                else:
                    outer.got.append((raw, self.headers.get("x-hub-events-signature") or ""))
                    self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *a):
                pass
        self.refused: list[bytes] = []
        self.server = HTTPServer(("127.0.0.1", LISTEN), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def take(self, etype=None) -> list[tuple[bytes, str]]:
        out = [g for g in self.got if etype is None or json.loads(g[0]).get("type") == etype]
        self.got = [g for g in self.got if g not in out]
        return out

    def close(self):
        self.server.shutdown()
        self.server.server_close()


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
    monkeypatch.setattr(dbmod, "AsyncSessionLocal", maker)
    monkeypatch.setattr(order_link, "AsyncSessionLocal", maker)
    for name, value in (("hub_api_token", TOKEN), ("hub_api_url", URL), ("hub_outlet_id", OUTLET),
                        ("hub_events_secret", SECRET), ("media_public_url", "https://neema.example")):
        monkeypatch.setattr(settings, name, value, raising=False)
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(k, raising=False)

    sent = []

    async def send(channel, recipient, text, **kw):          # Meta is not part of the hub's contract
        sent.append((channel, recipient, text))
        return None

    async def compose(db, redis, conv, brief):               # nor is the announcement writer
        import re
        link = re.search(r"https?://\S+", brief)
        trk = re.search(r"\(tracking: ([^)]+)\)", brief)
        order = re.search(r"order (WA-[\w-]+)", brief)
        num = order.group(1) if order else "your order"
        if "payment" in brief.lower():
            return f"Thank you — payment received for {num}." + (f" Receipt: {link.group(0)}" if link else "")
        if "SHIPPED" in brief:
            return (f"{num} is on its way." + (f" Tracking: {trk.group(1)}." if trk else "")
                    + (f" Follow it here: {link.group(0)}" if link else ""))
        return f"An update on {num}."

    async def in_window(db, conv):
        return True

    async def not_opted(db, redis, conv, **kw):
        return False

    async def no_promise(*a, **k):
        return None

    monkeypatch.setattr(meta_send, "send_to_channel", send)
    monkeypatch.setattr(he, "_compose_announcement", compose)

    async def wa_send(to, text, context_wamid=None):         # Meta's WhatsApp send: not called for real
        sent.append(("whatsapp", to, text))
        return f"wamid.{len(sent)}"
    from app.services import messaging as _svc
    monkeypatch.setattr(_svc, "_send_waba", wa_send)
    monkeypatch.setattr(he, "_within_window", in_window)
    monkeypatch.setattr(he, "is_quiet_hours", lambda now=None: False)
    monkeypatch.setattr("app.services.intent.opted_out", not_opted)
    monkeypatch.setattr("app.services.promotions.granted_promise", no_promise)
    events = Events()
    catalog = asyncio.run(hub_client._load_hub_catalog(None))

    async def cat(db_, redis_):
        return catalog
    monkeypatch.setattr(tools.svc, "catalog_items", cat)
    out = types.SimpleNamespace(maker=maker, url=fresh_db, sent=sent, redis=_Redis(), tools=tools,
                                events=events, catalog=catalog, hub_client=hub_client, phone=_phone())
    try:
        yield out
    finally:
        events.close()


def _sql(rig, q, **p):
    eng = sa.create_engine(rig.url)
    with eng.begin() as c:
        res = c.execute(sa.text(q), p)
        rows = res.all() if res.returns_rows else []
    eng.dispose()
    return rows


def _staff(method: str, path: str, **kw) -> httpx.Response:
    """A colleague working in the hub (its own admin API)."""
    return httpx.request(method, f"{URL}{path}", timeout=30.0, trust_env=False,
                         headers={"Authorization": f"Bearer {TOKEN}", "Accept": "application/json"}, **kw)


def _product(rig, name):
    return next(p for p in rig.catalog if p["name"] == name)


def _line(rig, name, qty):
    p = _product(rig, name)
    return {"hub_product_id": p["hub_product_id"], "name": p["name"], "sku": p["sku"], "qty": qty,
            "unit_price": p["price"]}


def _hub_order(order_id) -> dict:
    body = _staff("GET", f"/api/v1/admin/orders/{order_id}").json()
    return body.get("order") or body


def _deliver(rig, etype=None, *, wait=4.0) -> list[dict]:
    """Hand what the hub posted to Neema's real, signed webhook route."""
    from app.routers import hub_events as route
    import time
    end = time.time() + wait
    while time.time() < end and not [g for g in rig.events.got
                                    if etype is None or json.loads(g[0]).get("type") == etype]:
        time.sleep(0.1)
    out = []
    for raw, sig in rig.events.take(etype):
        async def go(raw=raw, sig=sig):
            async def body():
                return raw
            req = types.SimpleNamespace(body=body, headers={"x-hub-events-signature": sig},
                                        app=types.SimpleNamespace(state=types.SimpleNamespace(redis=rig.redis)))
            resp = await route.receive_event(req)
            await asyncio.gather(*list(route._bg), return_exceptions=True)
            return resp.status_code
        assert asyncio.run(go()) == 200
        out.append(json.loads(raw))
    return out


async def _inbox_run(rig):
    from app.services import hub_inbox
    await hub_inbox.run_due(rig.redis)


# ── the checkout contract ─────────────────────────────────────────────────────

def test_the_hubs_catalogue_is_read_and_priced_in_both_currencies(rig):
    tray = _product(rig, "Golden Communion Tray")
    assert tray["price"] == 22000.0 and tray["prices"] == {"KES": 22000.0, "USD": 220.0}
    assert tray["in_stock"] is True and tray["product_type"] == "simple"


def test_the_same_request_id_returns_the_same_order_and_its_link_and_reserves_once(rig):
    rid = str(uuid.uuid4())
    items = [_line(rig, "Communion Cups (500)", 3)]

    async def push():
        return await rig.hub_client.push_pending_order(
            rig.catalog, wa_id=rig.phone, first_name="Joy", country_iso="KE", items=items,
            source_channel="whatsapp", client_request_id=rid)
    first = asyncio.run(push())
    again = asyncio.run(push())
    assert first["order_id"] == again["order_id"] and first["order_number"] == again["order_number"]
    assert first["public_url"] and first["public_url"] == again["public_url"]
    assert first["public_token"] == again["public_token"]
    assert float(first["total_amount"]) == float(again["total_amount"]) == 4500.0
    assert first["currency_code"] == again["currency_code"] == "KES"
    # ONE order for the id; a new id is a new order
    listed = _staff("GET", "/api/v1/admin/orders/by-phone", params={"phone": "+" + rig.phone}).json()
    assert [o["id"] for o in listed["orders"]] == [first["order_id"]]
    third = asyncio.run(rig.hub_client.push_pending_order(
        rig.catalog, wa_id=rig.phone, first_name="Joy", country_iso="KE", items=items,
        source_channel="whatsapp", client_request_id=str(uuid.uuid4())))
    assert third["order_id"] != first["order_id"]


def test_the_hubs_currency_rule_is_the_one_neema_follows(rig):
    from app.services import checkout
    items = [_line(rig, "Communion Cups (500)", 2)]

    async def push(country, currency):
        try:
            got = await rig.hub_client.push_pending_order(
                rig.catalog, wa_id=_phone(), first_name="Joy", country_iso=country, items=items,
                source_channel="messenger", client_request_id=str(uuid.uuid4()), currency=currency)
            return got["currency_code"], float(got["total_amount"])
        except httpx.HTTPStatusError as exc:
            return exc.response.status_code, exc.response.json().get("message")

    # Kenya: shillings; a currency_code is REFUSED
    assert asyncio.run(push("KE", None)) == ("KES", 3000.0)
    status, why = asyncio.run(push("KE", "USD"))
    assert status == 422 and "Kenya pays in shillings" in why
    assert checkout.billing("KE", "USD")["refuse"] == "home_country_foreign_currency"   # so Neema never sends it
    # abroad: dollars by default, and when named
    assert asyncio.run(push("UG", None)) == ("USD", 30.0)
    assert asyncio.run(push("UG", "USD")) == ("USD", 30.0)
    assert checkout.billing("UG", "USD") == {"country": "UG", "currency_code": "USD"}
    # shillings abroad need a reason — a person's call, so Neema does not send that either
    status, why = asyncio.run(push("UG", "KES"))
    assert status == 422 and "Say why" in why
    assert checkout.billing("UG", "KES")["refuse"] == "abroad_home_currency"


def test_the_hub_refuses_long_notes_and_neemas_fit(rig):
    long_note = "the customer said something that matters to the workshop; " * 30
    assert len(long_note) > 1000
    raw = _staff("POST", "/api/v1/admin/pos/pending-order", json={
        "outlet_id": OUTLET, "channel": "whatsapp", "client_request_id": str(uuid.uuid4()),
        "items": [{"product_id": _product(rig, "Communion Cups (500)")["hub_product_id"],
                   "quantity": 1, "unit_price": 1500}],
        "new_customer": {"first_name": "Joy", "phone": _phone()}, "notes": long_note})
    assert raw.status_code == 422 and "notes" in json.dumps(raw.json())
    got = asyncio.run(rig.hub_client.push_pending_order(
        rig.catalog, wa_id=rig.phone, first_name="Joy", country_iso="KE",
        items=[_line(rig, "Communion Cups (500)", 1)], source_channel="whatsapp",
        client_request_id=str(uuid.uuid4()), measurement_note=long_note,
        lead_note="Deliver to: Sr. Agnes Nabirye, 0772000111 — Namirembe Road, Kampala (parcel recipient)"))
    assert got["order_id"]
    notes = _hub_order(got["order_id"])["notes"]
    assert len(notes) <= 1000 and notes.startswith("Deliver to: Sr. Agnes Nabirye, 0772000111")


def test_the_hubs_history_row_has_no_paid_amount_and_a_deposit_reads_as_balance_unknown(rig):
    """The review's case, on the hub's real answer: an order with a deposit
    recorded. The row carries the total and the status; the balance is not
    shown as the full total owing."""
    from app.services import purchase_history as ph
    got = asyncio.run(rig.hub_client.push_pending_order(
        rig.catalog, wa_id=rig.phone, first_name="Joy", country_iso="KE",
        items=[_line(rig, "Communion Cups (500)", 2)], source_channel="whatsapp",
        client_request_id=str(uuid.uuid4())))
    paid = _staff("POST", f"/api/v1/admin/orders/{got['order_id']}/payments",
                  json={"method": "mpesa", "amount": 1000, "reference": "QDEP" + uuid.uuid4().hex[:6].upper()})
    assert paid.status_code in (200, 201), paid.text[:300]
    hist = asyncio.run(ph.read(None, [rig.phone]))
    assert hist["status"] == "ok"
    row = _staff("GET", "/api/v1/admin/orders/by-phone", params={"phone": "+" + rig.phone}).json()["orders"][0]
    assert set(row) == {"id", "order_number", "customer_id", "status", "payment_status", "order_type",
                        "channel", "invoice_number", "total_amount", "subtotal", "currency_code",
                        "created_at", "items"}                      # no amount_paid, no balance_due
    assert row["payment_status"] in ("partial", "deposit", "partially_paid") and row["total_amount"] == 3000
    assert hist["open"] == [{"currency": "KES", "amount": 0.0, "orders": 0,
                             "balance_unknown_orders": 1, "balance_unknown_order_total": 3000.0}]
    assert hist["collected"] == []
    assert asyncio.run(ph.read(None, [_phone()]))["status"] == "none"       # a number with nothing: a confirmed zero


# ── Messenger to dispatch, on the real hub ────────────────────────────────────

def test_messenger_to_dispatch_against_the_real_hub(rig):
    """A returning buyer (verified by an earlier M-Pesa payment) writes on
    Messenger from Uganda for their church: two trays, the cups declined, the
    recipient changed, USD agreed. The hub's answer to the checkout is lost.
    Then the hub — the real one — reports the payment and the dispatch."""
    PHONE = rig.phone
    # ── an earlier purchase under their number, in the hub ────────────────────
    before = asyncio.run(rig.hub_client.push_pending_order(
        rig.catalog, wa_id=PHONE, first_name="Peter", country_iso="KE",
        items=[_line(rig, "Communion Cups (500)", 2)], source_channel="whatsapp",
        client_request_id=str(uuid.uuid4())))
    assert _staff("POST", f"/api/v1/admin/orders/{before['order_id']}/payments",
                  json={"method": "mpesa", "amount": 3000, "reference": "QOLD" + uuid.uuid4().hex[:6].upper()}
                  ).status_code in (200, 201)
    assert _hub_order(before["order_id"])["payment_status"] == "paid"
    rig.events.take()                                              # that order's events are not this story

    async def seed():
        from app.models.message import Message, MsgDirection, MsgSender
        from app.models.person import Identifier
        from app.services.channel import get_or_create_conversation
        from app.services.identity import resolve_or_create_person
        async with rig.maker() as db:
            ident = await resolve_or_create_person(db, "messenger", PSID, source="test")
            conv = await get_or_create_conversation(db, "messenger", PSID)
            conv.person_id = ident.person_id
            conv.last_message_at = datetime.now(timezone.utc)
            # the number is theirs by proof: an M-Pesa payment matched it
            db.add(Identifier(person_id=ident.person_id, type="phone", value=f"+{PHONE}",
                              source="mpesa_payment", confidence="deterministic"))
            db.add(Message(channel="messenger", external_id=PSID, conversation_id=conv.id,
                           direction=MsgDirection.inbound, sender=MsgSender.user,
                           text="Hello, I need communion trays for our church in Kampala"))
            await db.commit()
            return conv.id, ident.person_id
    conv_id, person_id = asyncio.run(seed())

    def tool(name, args, currency="USD"):
        async def go():
            async with rig.maker() as db:
                ctx = rig.tools.ToolContext(db=db, redis=rig.redis, wa_id=PSID, currency=currency,
                                            channel="messenger")
                return await rig.tools.run_tool(name, args, ctx)
        return asyncio.run(go())

    assert tool("capture_contact", {"name": "Peter Kamau", "phone": "+" + PHONE,
                                    "location": "Kampala, Uganda",
                                    "organization": "St Paul's Church Kampala"})["ok"]

    async def context():
        from app.agent import memory
        async with rig.maker() as db:
            return await memory.build_memory_context(db, rig.redis, PSID, channel="messenger")
    ctx_text = asyncio.run(context())
    assert "RETURNING CUSTOMER — 1 paid purchase(s)" in ctx_text and before["order_number"] in ctx_text
    assert "Communion Cups (500) ×2" in ctx_text

    assert tool("update_cart", {"action": "add", "product": "Golden Communion Tray", "quantity": 2}).get("items")
    cart = tool("get_cart", {})
    assert [i["name"] for i in cart["items"]] == ["Golden Communion Tray"]        # the cups were declined
    assert (cart["currency"], cart["total"]) == ("USD", 440)

    # ── checkout: the hub saves the order; its answer is lost once ────────────
    real_push = rig.hub_client.push_pending_order
    calls = []

    async def lossy(*a, **k):
        out = await real_push(*a, **k)
        calls.append(k.get("client_request_id"))
        if len(calls) == 1:
            raise httpx.ReadTimeout("the hub's answer was lost")
        return out
    rig.hub_client.push_pending_order = lossy
    try:
        out = tool("create_order", {
            "notes": "For St Paul's Church Kampala; needed before Christmas",
            "delivery": {"method": "delivery", "recipient_name": "Sr. Agnes Nabirye",
                         "recipient_phone": "0772000111", "address": "Namirembe Road",
                         "town": "Kampala", "country": "Uganda"}})
    finally:
        rig.hub_client.push_pending_order = real_push
    assert out.get("ok") is True, out
    number = out["order_number"]
    assert len(calls) == 2 and calls[0] == calls[1]                # asked twice, one request id
    assert (out["currency"], float(out["total"]), out["say_total_as"]) == ("USD", 440.0, "USD 440")
    assert out["order_url"].startswith("https://neema.example/api/r/") and "link_held" not in out

    # ONE order in the hub for it, in the agreed currency, the buyer and the recipient apart
    listed = _staff("GET", "/api/v1/admin/orders/by-phone", params={"phone": "+" + PHONE}).json()["orders"]
    mine = [o for o in listed if o["order_number"] == number]
    assert len(mine) == 1 and len(listed) == 2
    assert mine[0]["currency_code"] == "USD" and mine[0]["total_amount"] == 440
    assert [(i["product_name"], i["quantity"]) for i in mine[0]["items"]] == [("Golden Communion Tray", 2)]
    hub_id = mine[0]["id"]
    order = _hub_order(hub_id)
    assert order["notes"].startswith("Deliver to: Sr. Agnes Nabirye, 0772000111 — Namirembe Road, Kampala, Uganda "
                                     f"(parcel recipient; the buyer is Peter, {PHONE}).")
    # stock: reserved once (the hub's own count of units held for this order)
    held = sum(float(i.get("quantity") or 0) for i in (order.get("items") or []))
    assert held == 2

    (att_state, att_no), = _sql(rig, "SELECT state, hub_order_number FROM checkout_attempts")
    assert (att_state, att_no) == ("placed", number)
    (o_state, short_ref, o_link), = _sql(
        rig, "SELECT state, short_ref, hub_public_url FROM order_events WHERE hub_order_number = :n", n=number)
    assert o_state["checkout"]["accepted"] == {"total": 440, "currency": "USD"}
    assert o_state["checkout"]["delivery"]["recipient_name"] == "Sr. Agnes Nabirye"
    deal_id = o_state["deal_id"]
    assert dict(_sql(rig, "SELECT id::text, status FROM deals")) == {deal_id: "open"}

    # ── a colleague records the full payment in the hub ───────────────────────
    assert _staff("POST", f"/api/v1/admin/orders/{hub_id}/payments",
                  json={"method": "mpesa", "amount": 440, "reference": "QPAY" + uuid.uuid4().hex[:6].upper()}
                  ).status_code in (200, 201)
    # WHAT THE HUB SENDS FOR IT (observed at 51b91b5): no order.paid — the
    # payment moves the order to "processing", and the news arrives as
    # order.production_started carrying payment_status "paid", posted more
    # than once under one id. Whichever events the hub sends, the outcome
    # must be: the deal closed, and ONE thank-you.
    import time
    time.sleep(3)
    got = _deliver(rig)
    assert got, "the hub sent nothing for a recorded payment"
    kinds = sorted({g["type"] for g in got})
    print("REAL HUB, full payment recorded →", [(g["type"], g.get("status"), g.get("payment_status")) for g in got])
    assert all(g["hub_order_id"] == hub_id and g["payment_status"] == "paid" for g in got)
    assert len({g["id"] for g in got}) == len(kinds)               # repeats share the id: deduplicated
    asyncio.run(_inbox_run(rig))
    assert dict(_sql(rig, "SELECT id::text, status FROM deals")) == {deal_id: "won"}
    thanks = [t for _c, _r, t in rig.sent if "payment received" in t]
    assert thanks == [f"Thank you — payment received for {number}. Receipt: {out['order_url']}"]
    assert len(rig.sent) == 1                                      # and nothing else said about it

    # ── and ships it, with a tracking number ──────────────────────────────────
    for step in ("shipped",):
        resp = _staff("PUT", f"/api/v1/admin/orders/{hub_id}/status",
                      json={"status": step, "tracking_number": "DHL-5567001"})
        assert resp.status_code == 200, resp.text[:300]
    shipped = _deliver(rig, "order.shipped")
    assert len(shipped) == 1 and shipped[0]["status"] == "shipped"
    tracking = shipped[0].get("tracking")
    print("REAL HUB, shipped with tracking_number given → tracking on the event:", repr(tracking))
    last = rig.sent[-1][2]
    assert number in last and "on its way" in last and out["order_url"] in last
    if tracking:
        assert f"Tracking: {tracking}." in last
    else:
        assert "Tracking" not in last                              # the hub gave none: none is stated
    assert _sql(rig, "SELECT hub_status FROM order_events WHERE hub_order_number = :n", n=number)[0][0] == "shipped"

    # the link works: Neema's short link opens the hub's own page for this order
    async def follow():
        from app.routers import order_link
        resp = await order_link.order_redirect(short_ref, types.SimpleNamespace())
        return resp.status_code, resp.headers["location"]
    assert asyncio.run(follow()) == (302, o_link)
    assert o_link == shipped[0]["public_url"]                      # the page the hub itself names for this order

    states = {r[0]: r[1:] for r in _sql(rig, "SELECT id, state, effect, notify FROM hub_event_inbox")}
    assert states[f"hub:{hub_id}:order.paid"] == ("done", "applied", "sent")
    assert states[f"hub:{hub_id}:order.shipped"] == ("done", "applied", "sent")
    assert _sql(rig, "SELECT count(*) FROM order_events WHERE hub_order_number = :n", n=number)[0][0] == 1


def test_an_event_the_real_hub_sent_into_a_503_is_recovered_by_the_poll(rig):
    """The hub posts once. Neema answers 503 (an outage): the hub does not
    try again. The poll reads the order from the hub and recovers it."""
    from app.services import hub_inbox
    PHONE = rig.phone
    got = asyncio.run(rig.hub_client.push_pending_order(
        rig.catalog, wa_id=PHONE, first_name="Joy", country_iso="KE",
        items=[_line(rig, "Communion Cups (500)", 2)], source_channel="whatsapp",
        client_request_id=str(uuid.uuid4())))
    hub_id = got["order_id"]

    async def seed():
        from app.models.deal import Deal
        from app.models.order_event import OrderEvent
        from app.services.channel import get_or_create_conversation
        async with rig.maker() as db:
            conv = await get_or_create_conversation(db, "whatsapp", PHONE, wa_id=PHONE)
            d = Deal(conversation_id=conv.id, title="cups", stage="proposal", status="open")
            db.add(d)
            await db.flush()
            db.add(OrderEvent(id=f"{PHONE}_1", wa_id=PHONE, event_type="confirmed", items=[], subtotal=3000,
                              currency="KES", status="pending", channel="whatsapp", hub_order_id=hub_id,
                              hub_order_number=got["order_number"], hub_currency="KES", hub_total=3000,
                              hub_push_status="pushed", hub_public_url=got["public_url"],
                              state={"deal_id": str(d.id)}))
            await db.commit()
    asyncio.run(seed())
    rig.events.take()
    rig.events.refuse = 50                                         # Neema is "down"
    assert _staff("POST", f"/api/v1/admin/orders/{hub_id}/payments",
                  json={"method": "mpesa", "amount": 3000, "reference": "Q503" + uuid.uuid4().hex[:6].upper()}
                  ).status_code in (200, 201)
    import time
    time.sleep(6)                                                  # longer than the hub's 4-second timeout
    refused = [json.loads(r) for r in rig.events.refused]
    print("REAL HUB, posts into a 503 →", [(r["type"], r.get("payment_status")) for r in refused])
    assert refused and all(r["hub_order_id"] == hub_id for r in refused)
    n_refused = len(refused)
    rig.events.refuse = 0
    time.sleep(6)
    assert rig.events.take() == [] and len(rig.events.refused) == n_refused   # NOTHING is sent again
    assert _sql(rig, "SELECT count(*) FROM hub_event_inbox")[0][0] == 0
    assert dict(_sql(rig, "SELECT title, status FROM deals")) == {"cups": "open"}

    assert asyncio.run(hub_inbox.poll_open_orders(rig.redis)) >= 1
    asyncio.run(hub_inbox.run_due(rig.redis))
    inbox = {r[0]: r[1:] for r in _sql(rig, "SELECT id, state, effect, notify FROM hub_event_inbox")}
    assert inbox[f"hub:{hub_id}:order.paid"] == ("done", "applied", "sent")
    assert [t for c, _r, t in rig.sent if c == "whatsapp" and "payment received" in t].__len__() == 1
    assert dict(_sql(rig, "SELECT title, status FROM deals")) == {"cups": "won"}
    assert _sql(rig, "SELECT hub_payment_status FROM order_events")[0][0] == "paid"

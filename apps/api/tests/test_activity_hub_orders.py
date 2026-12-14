"""An order the hub holds for a verified customer shows in Activity.

Live case (2026-12-12): enquiry ENQ-76EE9851E37E438D is verified against hub
customer #177. The hub's history for that customer holds order BH-1VXJ7IID
(id 692, customer_id 177). Neema had no local order event for it, so Activity
showed the enquiry and never the order.

The order is its own entry beside the enquiry, once per hub order id, only for
an agent who may see orders, and only when the hub's row names that customer.
The hub being down leaves the rest of Activity as it was.
"""
import asyncio
import types
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock

import httpx

from app.core import hub_client
from app.core.config import settings
from app.routers import admin

REF = "ENQ-76EE9851E37E438D"
HUB_ORDER = {"id": 692, "customer_id": 177, "order_number": "BH-1VXJ7IID", "status": "completed",
             "payment_status": "paid", "total_amount": "4500.00", "currency_code": "KES",
             "created_at": "2026-12-11T09:30:00+00:00",
             "items": [{"product_name": "Clergy Shirt", "quantity": 2, "unit_price": "2250"}]}


class _Res:
    def __init__(self, payload):
        self._p = payload

    def scalar_one_or_none(self):
        return self._p

    def scalars(self):
        return types.SimpleNamespace(all=lambda: self._p)

    def all(self):
        return self._p


class _SeqDB:
    def __init__(self, results):
        self._results = list(results)

    async def execute(self, *a, **k):
        return _Res(self._results.pop(0))


def _ts(day, h=8):
    return datetime(2026, 12, day, h, 0, tzinfo=timezone.utc)


def _enquiry(customer=177, ref=REF, day=10):
    # Fixed ids: a random one can contain "177" or "692" by chance, and one
    # test asserts those digits appear nowhere in the output.
    return types.SimpleNamespace(id=uuid.UUID("aaaaaaaa-0000-4000-8000-00000000000a"),
                                 reference=ref, hub_customer_id=customer, verified_at=_ts(day),
                                 source_id=uuid.UUID("bbbbbbbb-0000-4000-8000-00000000000b"))


def _local(hub_id, day=9):
    return types.SimpleNamespace(
        id=f"254700000177_{hub_id}", items=[{"name": "Clergy Shirt"}], subtotal=Decimal("4500"),
        currency="KES", status="confirmed", payment_status="paid", created_at=_ts(day),
        hub_order_id=hub_id, hub_order_number="BH-1VXJ7IID")


def _activity(monkeypatch, *, enquiries, hub, local=(), perms=("view_conversations", "view_orders")):
    """Run the endpoint for one WhatsApp chat. `hub` is what the hub client
    returns (a list, None, or an exception to raise)."""
    conv_id = uuid.UUID("cccccccc-0000-4000-8000-00000000000c")
    conv = types.SimpleNamespace(id=conv_id, person_id=None, wa_id="254700000177",
                                 channel="whatsapp", external_id="254700000177")
    monkeypatch.setattr(settings, "web_handoff_enabled", True)
    monkeypatch.setattr(admin, "permissions_of", AsyncMock(return_value=set(perms)))
    monkeypatch.setattr("app.services.web_handoff.linked_enquiries",
                        AsyncMock(return_value=list(enquiries)))
    fetch = AsyncMock(side_effect=hub) if isinstance(hub, Exception) else AsyncMock(return_value=hub)
    monkeypatch.setattr(hub_client, "fetch_customer_orders", fetch)
    # Query order: conv → intercepts → actions → deals → [orders] → steps → calls
    seq = [conv, [], [], []] + ([list(local)] if "view_orders" in perms else []) + [[], []]
    out = asyncio.run(admin.get_conversation_activity(
        str(conv_id), db=_SeqDB(seq), agent=types.SimpleNamespace(id=uuid.uuid4())))
    return out, fetch


def _mapped(order, customer=177):
    return {**hub_client._map_hub_order(order), "hub_order_id": order["id"], "customer_id": customer}


# ── the live case ────────────────────────────────────────────────────────────

def test_the_hub_order_of_the_verified_customer_is_its_own_entry(monkeypatch):
    out, fetch = _activity(monkeypatch, enquiries=[_enquiry()], hub=[_mapped(HUB_ORDER)])
    fetch.assert_awaited_once_with(177)
    orders = [e for e in out["events"] if e["kind"] == "order"]
    enquiry = [e for e in out["events"] if e["kind"] == "website_handoff"]
    assert len(orders) == 1 and len(enquiry) == 1
    o = orders[0]
    assert o["id"] == "hub-ord-692"
    assert o["hub_order_id"] == 692 and o["hub_order_number"] == "BH-1VXJ7IID"
    assert o["label"] == "Order completed · paid"
    assert o["detail"] == "1 item — KES 4,500"
    assert o["at"] == "2026-12-11T09:30:00+00:00"
    # the enquiry keeps its own words and its customer link; it gains no order
    assert enquiry[0]["detail"] == REF and enquiry[0]["hub_customer_id"] == 177
    assert "hub_order_id" not in enquiry[0]
    assert out["orders_visible"] is True
    # newest first: the order (11 Dec) above the enquiry (10 Dec)
    assert [e["kind"] for e in out["events"]] == ["order", "website_handoff"]


def test_two_enquiries_of_one_customer_ask_the_hub_once(monkeypatch):
    out, fetch = _activity(monkeypatch, hub=[_mapped(HUB_ORDER)],
                           enquiries=[_enquiry(day=10), _enquiry(ref="ENQ-0000000000000002", day=9)])
    fetch.assert_awaited_once_with(177)
    assert len([e for e in out["events"] if e["kind"] == "order"]) == 1
    assert len([e for e in out["events"] if e["kind"] == "website_handoff"]) == 2


# ── an unrelated order ───────────────────────────────────────────────────────

def test_a_row_that_names_another_customer_is_never_shown(monkeypatch):
    other = _mapped({**HUB_ORDER, "id": 693, "order_number": "BH-OTHER"}, customer=178)
    out, _ = _activity(monkeypatch, enquiries=[_enquiry()], hub=[other, _mapped(HUB_ORDER)])
    assert [e["hub_order_id"] for e in out["events"] if e["kind"] == "order"] == [692]
    assert "BH-OTHER" not in str(out)


def test_the_hub_client_keeps_only_orders_the_hub_puts_under_that_customer(monkeypatch):
    rows = [HUB_ORDER,
            {**HUB_ORDER, "id": 693, "customer_id": 178, "order_number": "BH-OTHER"},
            {**HUB_ORDER, "id": 694, "customer_id": None, "order_number": "BH-NOBODY"},
            {k: v for k, v in HUB_ORDER.items() if k != "customer_id"} | {"id": 695},
            {**HUB_ORDER, "id": "x"}, "junk"]
    asked = []

    def handler(request):
        asked.append(request.url.path)
        return httpx.Response(200, json={"customer": {"id": 177, "orders": rows}})
    real = httpx.AsyncClient
    monkeypatch.setattr(hub_client.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(settings, "hub_api_url", "https://hub.example.test")
    got = asyncio.run(hub_client.fetch_customer_orders(177))
    assert asked == ["/api/v1/admin/customers/177"]
    assert [(o["hub_order_id"], o["customer_id"], o["order_number"]) for o in got] == [
        (692, 177, "BH-1VXJ7IID")]


def test_the_hub_client_returns_nothing_when_the_hub_fails(monkeypatch):
    real = httpx.AsyncClient
    monkeypatch.setattr(settings, "hub_api_url", "https://hub.example.test")
    for handler in (lambda r: httpx.Response(503), lambda r: httpx.Response(200, text="<html>"),
                    lambda r: httpx.Response(200, json=[1, 2])):
        monkeypatch.setattr(hub_client.httpx, "AsyncClient",
                            lambda h=handler, **kw: real(transport=httpx.MockTransport(h)))
        assert asyncio.run(hub_client.fetch_customer_orders(177)) is None
    assert asyncio.run(hub_client.fetch_customer_orders("abc")) is None
    assert asyncio.run(hub_client.fetch_customer_orders(0)) is None


# ── a duplicate local event ──────────────────────────────────────────────────

def test_an_order_neema_already_recorded_is_shown_once(monkeypatch):
    out, _ = _activity(monkeypatch, enquiries=[_enquiry()], hub=[_mapped(HUB_ORDER)],
                       local=[_local(692)])
    orders = [e for e in out["events"] if e["kind"] == "order"]
    assert len(orders) == 1
    assert orders[0]["id"] == "ord-254700000177_692" and orders[0]["hub_order_id"] == 692


def test_the_hub_listing_one_order_twice_shows_it_once(monkeypatch):
    out, _ = _activity(monkeypatch, enquiries=[_enquiry()],
                       hub=[_mapped(HUB_ORDER), _mapped(HUB_ORDER)])
    assert [e["id"] for e in out["events"] if e["kind"] == "order"] == ["hub-ord-692"]


# ── an agent without order access ────────────────────────────────────────────

def test_without_order_access_the_hub_is_not_asked_and_nothing_of_the_order_shows(monkeypatch):
    out, fetch = _activity(monkeypatch, enquiries=[_enquiry()], hub=[_mapped(HUB_ORDER)],
                           perms=("view_conversations",))
    fetch.assert_not_awaited()
    assert out["orders_visible"] is False
    assert [e["kind"] for e in out["events"]] == ["website_handoff"]
    text = str(out)
    for secret in ("692", "BH-1VXJ7IID", "4,500", "hub_order_id", "hub_customer_id", "177"):
        assert secret not in text, secret


# ── the hub unavailable ──────────────────────────────────────────────────────

def test_activity_stays_usable_when_the_hub_does_not_answer(monkeypatch):
    for hub in (None, RuntimeError("hub down"), [{"hub_order_id": "?", "customer_id": 177}]):
        out, fetch = _activity(monkeypatch, enquiries=[_enquiry()], hub=hub, local=[_local(650)])
        fetch.assert_awaited_once_with(177)
        assert [e["kind"] for e in out["events"]] == ["website_handoff", "order"]
        assert out["events"][1]["hub_order_id"] == 650


def test_no_verified_customer_means_no_hub_call(monkeypatch):
    out, fetch = _activity(monkeypatch, enquiries=[_enquiry(customer=None)], hub=[_mapped(HUB_ORDER)])
    fetch.assert_not_awaited()
    assert [e["kind"] for e in out["events"]] == ["website_handoff"]

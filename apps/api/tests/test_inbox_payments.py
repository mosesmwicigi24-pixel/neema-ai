import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.routers import admin
from app.services import inbox_payments as review
from app.services.payment_picker import prioritize_report_orders

AT = "2026-12-08T08:30:00+00:00"


def test_phone_matches_rank_the_order_on_the_report_and_flag_later_orders():
    recent = {"id": 20, "number": "POS-20", "at": "2026-12-10T12:00:00+03:00", "match": "phone"}
    matching = {"id": 10, "number": "WA-10", "at": "2026-12-07T12:00:00+03:00", "match": "phone"}
    same_day = {"id": 19, "number": "WA-19", "at": "2026-12-08T10:30:00+03:00", "match": "phone"}
    result = {"orders": [recent, matching, same_day]}
    claim = {"reference": "WA-10", "hub_id": 10, "at": AT}

    prioritize_report_orders(result, claim)
    assert [order["id"] for order in result["orders"]] == [10, 19, 20]
    assert matching["report_reference"] and not matching["after_report"]
    assert recent["after_report"] and not recent["report_reference"]
    assert not same_day["after_report"]

    same_day["match"] = "receipt"
    prioritize_report_orders(result, claim)
    assert result["orders"][0]["id"] == 19


def order(**changes):
    return dict(id=42, order_number="BH-42", total_amount="220.00", currency_code="USD",
                payment_status="paid", payments=[dict(order_id=42, status="paid", counted_amount="220.00",
                approval_status="approved", approved_at=AT, approved_by=8, **changes)])


def test_payment_evidence_is_minimal_and_tied_to_exact_hub_order():
    assert review.approval(order(), 42, "BH-42") == {"at": AT, "currency": "USD", "amount": "220.00"}
    for oid, number in [(41, "BH-42"), (42, "BH-4"), (42, None)]:
        with pytest.raises(ValueError):
            review.approval(order(), oid, number)
    with pytest.raises(ValueError):
        review.approval({**order(), "payments": None}, 42, "BH-42")


@pytest.mark.parametrize("change", [
    {"counted_amount": "20.00"}, {"order_id": 41}, {"status": "pending"}, {"approval_status": "rejected"},
    {"approval_status": "pending"}, {"approved_by": None}, {"approved_at": None},
    {"voided_at": AT}, {"refunded_at": AT}, {"refund_amount": "1.00"},
])
def test_never_count_unverified_payments(change):
    data = order()
    data["payments"][0].update(change)
    assert review.approval(data, 42, "BH-42") is None


def test_cancelled_partial_or_automated_remainder_cannot_count():
    for change in ({"status": "cancelled"}, {"payment_status": "partial"}, {"payments": []}):
        assert review.approval({**order(), **change}, 42, "BH-42") is None
    data = order()
    data["payments"].append({**data["payments"][0], "approved_by": None})
    assert review.approval(data, 42, "BH-42") is None


@pytest.mark.parametrize("permissions", [[], ["view_orders"], ["view_conversations"]])
def test_both_permissions_are_required_before_any_read(monkeypatch, permissions):
    async def effective(*args):
        return set(permissions)

    monkeypatch.setattr("app.core.permissions.permissions_of", effective)
    with pytest.raises(HTTPException) as error:
        asyncio.run(admin.inbox_payment_review(None, db=None, agent=SimpleNamespace()))
    assert error.value.status_code == 403


def test_api_route_and_invalid_filters():
    paths = [r.path for r in admin.router.routes]
    assert paths.index("/conversations/payment-review") < paths.index("/conversations/{conv_id}")
    for bad in ({"queue": "paid"}, {"owner": "other"}):
        with pytest.raises(HTTPException):
            admin._inbox_conditions(agent_id=None, **bad)


def test_cache_miss_without_opening_payment_tab_makes_no_hub_call():
    assert asyncio.run(review._verify(None, None, 42, "BH-42", False)) == (None, True)


def test_hub_error_is_unknown_and_does_not_create_an_approval(monkeypatch):
    monkeypatch.setattr(review.settings, "hub_api_url", "https://hub.invalid")
    import httpx

    async def run():
        async def fail(request):
            raise httpx.ReadTimeout("offline")

        async with httpx.AsyncClient(transport=httpx.MockTransport(fail)) as client:
            assert await review._verify(client, None, 42, "BH-42", True) == (None, True)

    asyncio.run(run())


def test_real_read_path_caches_only_reduced_evidence(monkeypatch):
    import httpx

    monkeypatch.setattr(review.settings, "hub_api_url", "https://hub.invalid")
    saved = {}

    class Cache:
        async def get(self, key):
            return saved.get(key)

        async def set(self, key, value, ex):
            assert ex == 60
            saved[key] = value

    async def run():
        def detail(request):
            assert request.method == "GET" and request.url.path == "/api/v1/admin/orders/42"
            return httpx.Response(200, json={"order": {**order(), "customer_name": "private"}})

        async with httpx.AsyncClient(transport=httpx.MockTransport(detail)) as client:
            result = await review._verify(client, Cache(), 42, "BH-42", True)
        evidence, missing = result
        assert not missing and evidence["hub_checked_at"]
        assert {key: value for key, value in evidence.items() if key != "hub_checked_at"} == {
            "at": AT, "currency": "USD", "amount": "220.00",
        }
        assert await review._verify(None, Cache(), 42, "BH-42", False) == result
        assert await review._verify(None, Cache(), 42, "BH-43", False) == (None, True)
        assert "private" not in str(saved) and "approved_by" not in str(saved)

    asyncio.run(run())


@pytest.mark.parametrize("text", [
    "Paid", "I paid for BH-42", "I’ve paid KES 22,000 by M-Pesa. Can you check?",
    "We have already paid", "Hi, I sent the deposit", "Nimeshalipa", "Tumetuma pesa",
    "J’ai déjà payé", "Ya pagué", "Payment made.", "Paid via M-Pesa",
])
def test_explicit_payment_statement(text):
    assert review.explicit_payment_claim(text)


@pytest.mark.parametrize("text", [
    "", None, "Have I paid?", "Paid?", "What if I paid today?", "I will pay", "I haven't paid yet",
    "He has paid", "I sent the design", "My receipt", "Here is my payment screenshot",
    "Paid orders", "I paid nothing", "I said I paid but it failed", "Can I pay by Mpesa?",
    "I paid? No", "Please confirm if I paid", "If I paid, would you send it?", "Sijalipa",
])
def test_no_guessing_payment(text):
    assert not review.explicit_payment_claim(text)


def test_hub_display_fields_are_brief_and_do_not_leak_payment_details():
    data = order(payment_method="inmpaybill", account_number="private")
    data["items"] = [{"product_name": "Tray", "quantity": 2, "variant_name": "Gold"}, None]
    data["payments"].append({**data["payments"][0], "payment_method": "mpesa", "counted_amount": "5"})
    data["dispatched_at"] = AT
    assert review._desk_fields(data) == {
        "confirmed_amount": "225.00", "products": ["2 × Tray · Gold"],
        "methods": ["I&M Paybill", "M-Pesa"], "fulfillment": "Dispatched"}
    assert review._desk_fields(order()) == {}


def test_only_staff_approved_deposits_surface_as_partial_and_never_as_paid():
    data = order()
    data.update(payment_status="deposit")
    data["payments"][0].update(counted_amount="70.25", payment_method="mpesa")
    assert review.approval(data, 42, "BH-42") is None
    result = review._review_detail(data, 42, "BH-42")
    assert result["review_state"] == "partial" and result["balance"] == "149.75"
    assert result["confirmed_amount"] == "70.25" and result["methods"] == ["M-Pesa"]
    data["payments"][0].update(approved_by=None)
    assert review._review_detail(data, 42, "BH-42") is None
    with pytest.raises(ValueError):
        review._review_detail({**data, "status": "cancelled"}, 43, "BH-42")


def test_unpaid_order_shows_products_without_implying_staff_approval():
    data = {**order(), "payment_status": "pending", "status": "processing",
            "items": [{"product_name": "Tray", "quantity": 1}]}
    assert review._review_detail(data, 42, "BH-42") == {
        "review_state": "awaiting", "currency": "USD", "amount": "220.00",
        "products": ["1 × Tray"], "fulfillment": "Processing"}
    data["payment_status"] = "cancelled"
    assert review._review_detail(data, 42, "BH-42") == {"review_state": "cancelled"}

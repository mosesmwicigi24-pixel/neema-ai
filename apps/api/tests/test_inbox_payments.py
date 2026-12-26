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
        assert await review._verify(None, Cache(), 42, "BH-42", False) == (None, True)
        assert await review._verify(None, Cache(), 42, "BH-43", False) == (None, True)
        assert "private" not in str(saved) and "approved_by" not in str(saved)

    asyncio.run(run())


def test_cached_order_approval_requires_a_fresh_read_after_refund(monkeypatch):
    import json
    import httpx

    class Cache:
        async def get(self, key):
            return json.dumps({"at": AT, "currency": "USD", "amount": "220.00"})

        async def set(self, *args, **kwargs):
            pass

    monkeypatch.setattr(review.settings, "hub_api_url", "https://hub.invalid")

    async def run():
        assert await review._verify(None, Cache(), 42, "BH-42", False) == (None, True)
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"order": {**order(), "status": "refunded"}})
        )) as client:
            evidence, unavailable = await review._verify(client, Cache(), 42, "BH-42", True)
        assert not unavailable and evidence["review_state"] == "refunded"

    asyncio.run(run())


@pytest.mark.parametrize("text", [
    "Paid", "I paid for BH-42", "I’ve paid KES 22,000 by M-Pesa. Can you check?",
    "We have already paid", "Hi, I sent the deposit", "Nimeshalipa", "Tumetuma pesa",
    "J’ai déjà payé", "Ya pagué", "Payment made.", "Paid via M-Pesa",
    "Je viens d'effectuer le paiement pour les deux articles.",
    "Bonjour, j’ai envoyé l’argent hier.", "Nous avons fait un virement.",
    "Je viens de payer", "Nous venons de transférer le solde.",
    "J'ai effectué le paiement par Western Union.", "J'ai effectué un transfert d'argent.",
    "Hello j'ai déjà payé",
])
def test_explicit_payment_statement(text):
    assert review.explicit_payment_claim(text)


@pytest.mark.parametrize("text", [
    "", None, "Have I paid?", "Paid?", "What if I paid today?", "I will pay", "I haven't paid yet",
    "He has paid", "I sent the design", "My receipt", "Here is my payment screenshot",
    "Paid orders", "I paid nothing", "I said I paid but it failed", "Can I pay by Mpesa?",
    "I paid? No", "Please confirm if I paid", "If I paid, would you send it?", "Sijalipa",
    "Je vais effectuer le paiement demain.", "Je n’ai pas effectué le paiement.",
    "Je n'ai pas pu effectuer le paiement des autres articles.",
    "Pouvez-vous confirmer la réception de l'argent envoyé hier ?",
    "J'ai envoyé les photos.", "Si j'ai effectué le paiement, est-ce suffisant ?",
    "J'ai fait un virement mais il a échoué.", "Je viens d'envoyer un devis.",
    "J'ai fait un transfert de fichiers.",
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
    unclear = review._review_detail(data, 42, "BH-42")
    assert unclear["review_state"] == "awaiting" and unclear["hub_payment_pending"]
    assert "confirmed_amount" not in unclear
    with pytest.raises(ValueError):
        review._review_detail({**data, "status": "cancelled"}, 43, "BH-42")


def test_unpaid_order_shows_products_without_implying_staff_approval():
    data = {**order(), "payment_status": "pending", "status": "processing",
            "items": [{"product_name": "Tray", "quantity": 1}]}
    # A stale pending order label with an actual recorded payment requires review.
    assert review._review_detail(data, 42, "BH-42") == {
        "review_state": "awaiting", "currency": "USD", "amount": "220.00",
        "products": ["1 × Tray"], "fulfillment": "Processing", "hub_payment_pending": True}
    data["payments"] = []
    assert not review._review_detail(data, 42, "BH-42").get("hub_payment_pending")
    data["payment_status"] = "cancelled"
    assert review._review_detail(data, 42, "BH-42") == {"review_state": "cancelled"}


def test_linked_approved_payment_with_insufficient_order_evidence_is_not_paid(monkeypatch):
    data = order()
    data["payments"][0].update(id=81, payment_number="PAY-81", counted_amount="20.00")
    data["receipt_documents"] = []

    async def detail(*args):
        return data

    monkeypatch.setattr(review.picker, "order_detail", detail)
    result, failed = asyncio.run(review._verify_picker(
        None, None, 42, "BH-42", {"receipt": "PAY-81", "payment_id": 81}, True))
    assert not failed
    assert result["review_state"] in {"awaiting", "partial"}
    assert "at" not in result


def test_receipt_payment_recheck_rejects_removed_and_rejected():
    from app.services.payment_picker import usable_payment
    base = {"status": "paid", "approval_status": "pending_review"}
    assert usable_payment(base)
    assert not usable_payment({**base, "approval_status": "rejected"})
    assert not usable_payment({**base, "removed_at": AT})
    assert not usable_payment({**base, "refunded_at": AT})


def test_unapproved_link_preserves_verified_partial_balance(monkeypatch):
    data = order()
    data["payment_status"] = "partial"
    data["payments"][0].update(id=81, payment_number="PAY-81", counted_amount="20.00")
    data["payments"].append({"id": 82, "order_id": 42, "status": "pending", "approval_status": "pending_review", "payment_number": "PENDING-82"})
    data["receipt_documents"] = []

    async def detail(*args):
        return data

    monkeypatch.setattr(review.picker, "order_detail", detail)
    result, failed = asyncio.run(review._verify_picker(
        None, None, 42, "BH-42", {"receipt": "PENDING-82", "payment_id": 82}, True))
    assert not failed
    assert result["review_state"] == "awaiting"
    assert result["balance"] == "200.00"


def test_receipt_codes_allow_internal_spaces_and_punctuation_but_not_controls():
    from app.services.payment_picker import valid_receipt, reference_key
    assert valid_receipt(reference_key("  ab 12:#&  "))
    assert not valid_receipt("A\nB")
    assert not valid_receipt("A" * 256)


def test_receipt_verification_refreshes_cached_approval_after_refund(monkeypatch):
    import json
    data = order()
    data["payment_status"] = "refunded"
    data["payments"][0].update(id=81, payment_number="PAY-81", refunded_at=AT)
    data["receipt_documents"] = []
    class Cache:
        async def get(self, key):
            return json.dumps({"checked_at": "2099-01-01", "evidence": {"at": AT}, "codes": {}, "approved": [81], "transactions": {}})
        async def set(self, *args, **kwargs):
            pass
    async def detail(*args):
        return data
    monkeypatch.setattr(review.picker, "order_detail", detail)
    result, failed = asyncio.run(review._verify_picker(None, Cache(), 42, "BH-42", {"receipt": "PAY-81", "payment_id": 81}, True))
    assert not failed and result["review_state"] == "refunded"


def test_cached_receipt_paid_is_not_reused_without_fresh_verification():
    import json
    from app.services.payment_picker import fingerprint

    class Cache:
        def __init__(self, evidence):
            self.evidence = evidence

        async def get(self, key):
            return json.dumps({"evidence": self.evidence, "codes": {fingerprint("PAY-81"): [81]},
                               "approved": [81], "transactions": {}})

    saved = {"receipt": "PAY-81", "payment_id": 81}
    result, unavailable = asyncio.run(review._verify_picker(None, Cache({"at": AT}), 42, "BH-42", saved, False))
    assert result is None and unavailable

    # Known pending evidence remains pending and is never promoted to Paid.
    result, unavailable = asyncio.run(review._verify_picker(None, Cache({"review_state": "awaiting"}), 42, "BH-42", saved, False))
    assert not unavailable and result["review_state"] == "awaiting"


def test_exact_order_cached_paid_never_overrides_fresh_refund(monkeypatch):
    import json

    pair = ("+254712000111", "BH-42")
    calls = []

    class Cache:
        async def mget(self, keys):
            return [json.dumps({"state": "matched", "hub_id": 42,
                                "reference": "BH-42", "evidence": {"at": AT}})]

    async def fresh(client, redis, phone, reference):
        calls.append((phone, reference))
        return {"state": "matched", "hub_id": 42, "reference": "BH-42",
                "evidence": {"review_state": "refunded"}}

    monkeypatch.setattr(review, "check_exact_order", fresh)
    passive = asyncio.run(review._exact_checks(None, Cache(), [pair], False))
    assert passive[pair] == {"state": "unavailable"}
    assert not calls
    active = asyncio.run(review._exact_checks(None, Cache(), [pair], True))
    assert active[pair]["evidence"]["review_state"] == "refunded"
    assert calls == [pair]

def test_hub_automatic_settlement_is_paid_only_with_explicit_no_approval_and_paid_timestamp():
    data = order()
    data["payments"][0].update(requires_approval=False, approval_status=None,
                               approved_by=None, approved_at=None, paid_at=AT)
    assert review.approval(data, 42, "BH-42") == {"at": AT, "currency": "USD", "amount": "220.00"}
    data["payments"][0]["approval_status"] = "not_required"
    assert review.approval(data, 42, "BH-42")["at"] == AT


@pytest.mark.parametrize("changes", [
    {"requires_approval": True}, {"requires_approval": None}, {"paid_at": None},
    {"approval_status": "pending_review"}, {"approval_status": "rejected"},
    {"status": "pending"}, {"order_id": 99}, {"removed_at": AT},
    {"voided_at": AT}, {"refunded_at": AT}, {"refund_amount": "5.00"},
    {"counted_amount": "10.00"},
])
def test_automatic_settlement_never_bypasses_identity_and_credit_validation(changes):
    data = order()
    data["payments"][0].update(requires_approval=False, approval_status=None,
                               approved_by=None, approved_at=None, paid_at=AT)
    data["payments"][0].update(changes)
    assert review.approval(data, 42, "BH-42") is None


@pytest.mark.parametrize("state", ["pending_approval", "partial", "deposit", "paid"])
def test_hub_label_needing_clearing_can_be_visible_without_a_customer_report(state):
    data = {**order(), "payment_status": state, "payments": []}
    assert review.approval(data, 42, "BH-42") is None
    result = review._review_detail(data, 42, "BH-42")
    assert result["review_state"] == "awaiting" and result["hub_payment_pending"]
    assert "at" not in result and "confirmed_amount" not in result


def test_unpaid_gateway_attempt_does_not_create_hub_approval_work():
    data = {**order(), "payment_status": "pending"}
    data["payments"][0].update(status="pending", requires_approval=False,
                               approval_status=None, approved_by=None, approved_at=None)
    assert not review._review_detail(data, 42, "BH-42").get("hub_payment_pending")
    data["payments"][0].update(requires_approval=True, approval_status="pending_review")
    assert review._review_detail(data, 42, "BH-42")["hub_payment_pending"]


def test_automatically_settled_receipt_uses_same_authoritative_evidence(monkeypatch):
    data = order()
    data["payments"][0].update(id=81, payment_number="PAY-81", requires_approval=False,
                               approval_status=None, approved_by=None, approved_at=None, paid_at=AT)
    data["receipt_documents"] = []

    async def detail(*args):
        return data
    monkeypatch.setattr(review.picker, "order_detail", detail)
    result, failed = asyncio.run(review._verify_picker(
        None, None, 42, "BH-42", {"receipt": "PAY-81", "payment_id": 81}, True))
    assert not failed and result["at"] == AT and not result.get("review_state")

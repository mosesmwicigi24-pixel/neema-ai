"""Cross-feature fictional scenarios, no inference, external sends or Hub writes.

The quotation lifecycle uses a strict in-memory contract fixture and does
not certify Hub itself or DB concurrency. Drafts are scripted, never AI output.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import UUID

import httpx
import pytest

import app.main  # noqa: F401 - register SQLAlchemy models
from app.agent import review, runtime
from app.core import catalog_metadata, companions, hub_client, synonyms
from app.core.config import settings
from app.models.conversation import ConvStatus, InterceptMode
from app.services import (
    checkout, intent, names, new_year_greeting, payment_picker, payment_reports,
    product_interest, quotation_automation, quotation_intake, quote_followup,
)


@pytest.fixture(autouse=True)
def offline_only(monkeypatch):
    """An unexpected HTTP call or inference attempt fails locally."""
    async def forbidden(*args, **kwargs):
        pytest.fail("Offline scenario attempted external HTTP")

    def forbidden_llm(*args, **kwargs):
        pytest.fail("Offline scenario attempted model inference")

    monkeypatch.setattr(httpx.AsyncClient, "request", forbidden)
    monkeypatch.setattr(runtime, "build_llm", forbidden_llm)


@pytest.mark.parametrize("profile,address", [
    ("Rev. Fr. Mathew Kilonzo", "Reverend Father Mathew"),
    ("Dr. Ana Pires", "Doctor Ana"), ("John 3:16", ""), ("Grace Ministries", ""),
    ("Spirit", ""), ("Pastor Dr.", ""),
])
def test_personal_address_without_inference(profile, address):
    assert names.address_name(profile) == address
    greeting = new_year_greeting.greeting("en", address)
    assert (", " + address in greeting) if address else greeting.startswith("Happy and blessed New Year 2027!")


def test_alias_is_replaced_by_the_customers_own_identity():
    state, _ = names.observe({}, "Spirit", by="whatsapp")
    assert not names.address_name("Spirit", state)
    supplied = names.self_introduction("My name is Peter Otieno and I need a collar")
    assert supplied == "Peter Otieno"
    state, _ = names.observe(state, supplied, by="stated")
    assert names.decide(state)["value"] == supplied
    assert names.address_name(supplied, state) == "Peter"


@pytest.mark.parametrize("preferred,opening", [
    ("sw", "Heri ya mwaka mpya"), ("fr", "Bonne"), ("tl", "Maligaya"),
])
def test_stored_language_avoids_language_model_call(preferred, opening, monkeypatch):
    reader = AsyncMock(side_effect=AssertionError("Known language must not call model"))
    monkeypatch.setattr(new_year_greeting.customer_state, "note", reader)
    person = SimpleNamespace(state={"contact_preferences": {"language": preferred}})
    got = asyncio.run(new_year_greeting.preferred_language(person, "How much?", "Certainly."))
    assert got == preferred
    assert new_year_greeting.greeting(got, "Peter").startswith(opening)
    reader.assert_not_awaited()


@pytest.mark.parametrize("message,wrong,corrected,language", [
    ("Habari, kasoki ni bei gani?", "The Cassock is KES 4,500 and we ship worldwide.",
     "Habari! Cassock ni KES 4,500, inashonwa kwa kipimo chako.", "Swahili"),
    ("Bonjour, combien coûte la chasuble ?", "Hello, the Chasuble is USD 120 and we ship worldwide.",
     "Bonjour ! La Chasuble est à USD 120, livrée chez vous par DHL.", "French"),
    ("Olá, quanto custa a estola?", "Hello, the Stole is USD 35 and we ship worldwide.",
     "Olá! A Estola custa USD 35.", "Portuguese"),
])
def test_scripted_language_failure_and_correction(message, wrong, corrected, language):
    findings = review.rule_findings(message, wrong, [], tool_results=[], mode="dm")
    assert any(f["kind"] == "language" and f["hard"] and language in f["text"] for f in findings)
    corrected_findings = review.rule_findings(message, corrected, [], tool_results=[], mode="dm")
    assert not any(f["kind"] == "language" for f in corrected_findings)


@pytest.mark.parametrize("message,expected", [
    ("Please stop messaging me", True), ("Do not contact me again", True),
    ("How much for a collar?", False), ("I do not want this colour", False),
    ("I want to speak to a human", False),
])
def test_consent_floor_distinguishes_sales_intent_from_optout(message, expected):
    assert intent.is_opt_out(message) is expected


@pytest.mark.parametrize("message,expected", [
    ("I want to speak to a human", True), ("Can I talk to a human agent?", True),
    ("Could you show me a silver tray?", False),
])
def test_human_request_is_honoured_at_floor(message, expected):
    assert intent.wants_a_person(message) is expected


@pytest.mark.parametrize("message,severity", [
    ("This is wrong", 1), ("I paid and nothing came, I want a refund", 2),
    ("The stole was stolen from the parcel", 3), ("I will report you to the police", 3),
])
def test_complaint_severity_without_a_classifier(message, severity):
    assert runtime.grade_complaint(message) == severity


@pytest.mark.parametrize("message,review_kind,automatable", [
    # The specialized command parser recognizes this explicit SKU syntax;
    # schedule_reply supplies the review kind from its parsed operation.
    ("Please quote 2 x CAS-42 for pickup", None, True),
    ("Please send a quote for both gold and silver including cups", "request", False),
    ("Please send quote for 350 cups and 8 trays", "request", False),
    ("Please send a quotation for 2 x CAS-42, 1 x cas-42 for collection", "request", False),
    ("Please resend my quotation", None, False),
    ("Do not send a quote", None, False),
    ("I accept quotation QUO-2027-0001 revision 2", "accept", True),
    ("I accept quotation QUO-2027-0001", "accept", False),
    ("I accept the quote. Remove the tray from the quote.", "change", False),
    ("I accept quote QUO-2027-0001 rev 2 but remove the cups", "change", False),
    ("I do not accept QUO-2027-0001", None, False),
    ("Change CAS-42 to 3 on quotation QUO-2027-0001 rev 2", "change", True),
])
def test_quotes_choose_the_safe_path(message, review_kind, automatable):
    assert quotation_intake.classify_request(message) == review_kind
    assert bool(quotation_automation.parse(message)) is automatable


@pytest.mark.parametrize("message,automation_called,review_kind", [
    ("Please quote 2 x CAS-42 for pickup", True, "request"),
    ("Please send a quotation for 350 cups and 8 trays", False, "request"),
    ("I accept quotation QUO-2027-0001 revision 2", True, "accept"),
    ("I accept the quote. Remove the tray from the quote.", False, "change"),
])
def test_real_entry_sends_explicit_command_or_staff_review_without_model(
        message, automation_called, review_kind, monkeypatch):
    monkeypatch.setattr(settings, "hub_quotation_intake_enabled", True)
    monkeypatch.setattr(settings, "hub_quotation_automation_enabled", True)
    monkeypatch.setattr(runtime, "_is_paused", AsyncMock(return_value=False))
    automatic = AsyncMock(return_value=(False, None, False))
    staff = AsyncMock(return_value=True)
    monkeypatch.setattr(quotation_automation, "try_handle", automatic)
    monkeypatch.setattr(quotation_intake, "route_whatsapp", staff)
    inbound_ids = [str(UUID(int=80))]
    assert asyncio.run(runtime.schedule_reply(None, "254700000001", message, None,
                                              inbound_ids=inbound_ids)) is True
    assert automatic.await_count == int(automation_called)
    staff.assert_awaited_once_with(None, "254700000001", message, inbound_ids,
                                  review_kind, None, True)


def _catalogue_row(product_id, sku, name, price, **metadata):
    return {"hub_product_id": product_id, "sku": sku, "slug": f"fictional-{product_id}",
            "name": name, "price": price, "price_kes": price,
            "price_usd": price / 100, "prices": {"KES": price, "USD": price / 100},
            "catalog_metadata": metadata, "variants": [], "in_stock": True}


@pytest.mark.parametrize("quantity,scope,expected", [
    (350, "pieces", 35), (351, "pieces", None), (7, "packs", 35),
])
def test_package_quantity_uses_catalogue_unit_not_model_guess(quantity, scope, expected):
    pack = _catalogue_row(1, "CUP-P50", "Fictional 50-cup Pack", 500,
                          selling_unit="pack", units_per_sale=50)
    assert catalog_metadata.quantity_terms(pack, 5, (quantity, scope)).get("line_total") == expected


def test_distinct_cassock_variant_prices_survive_to_checkout():
    small = {"variant_id": 11, "sku": "CAS-BL-38", "name": "38 / Black",
             "attributes": {"Size": "38", "Colour": "Black"}, "price_kes": 12500,
             "price_usd": 125, "prices": {"KES": 12500, "USD": 125}, "is_default": True}
    large = {"variant_id": 12, "sku": "CAS-BL-42", "name": "42 / Black",
             "attributes": {"Size": "42", "Colour": "Black"}, "price_kes": 14000,
             "price_usd": 140, "prices": {"KES": 14000, "USD": 140}}
    catalog = [_catalogue_row(10, "CAS-BL", "Fictional Black Cassock", 12500)]
    catalog[0]["product_type"] = "variable"
    catalog[0]["variants"] = [small, large]
    resolved = hub_client.resolve_hub_line({"sku": "CAS-BL-42", "qty": 2}, catalog)
    assert resolved["variant_id"] == 12 and resolved["unit_price"] == 14000
    expected = [{"product_id": 10, "variant_id": 12, "quantity": 2, "unit_price": 140}]
    saved = {"hub_order_items": [expected[0] | {"discount_amount": 0}]}
    assert checkout.check_order_lines(expected, saved, quote_prices=True) is None
    saved["hub_order_items"][0]["variant_id"] = 11
    assert checkout.check_order_lines(expected, saved, quote_prices=True) == "items"
    assert hub_client.resolve_hub_line({"sku": "CAS-BL-42", "qty": 2}, []) is None


def test_bundle_and_alias_information_remains_server_authoritative():
    cup = _catalogue_row(51, "CUP-S", "Fictional Silver Communion Cup", 100)
    tray = _catalogue_row(52, "TRAY-S", "Fictional Silver Tray", 10000,
                          included_items=[{"product_id": 51, "quantity": 50}])
    kettle = _catalogue_row(53, "KET-S", "Fictional Silver Kettle", 4000)
    tray["aliases"] = ["silver serving tray"]
    tray["catalog_metadata"]["related_products"] = [{"product_id": 53, "relationship": "companion"}]
    fixture = [cup, tray, kettle]
    assert synonyms.canonical("silver serving tray", fixture) == tray["name"]
    assert companions.part_of_set(cup, fixture) == tray
    assert companions.pieces_priced(tray, fixture)[0]["quantity"] == 50
    assert companions.goes_with(tray, fixture) == [kettle]
    assert companions.goes_with(tray, [cup, tray]) == []


@pytest.mark.parametrize("draft,expected", [
    ("The Fictional Gold Tray costs USD 170.", 170),
    ("The Fictional Gold Tray costs USD 135.", None),
    ("The Fictional Gold Tray costs KES 170.", None),
    ("The Fictional Gold Tray costs USD 153 with the offer.", None),
])
def test_scripted_quote_is_bound_to_product_currency_and_actual_offer(draft, expected):
    rows = [{"name": "Fictional Gold Tray", "product_id": 9, "price": 170, "currency": "USD",
             "offer_available": {"offer_price": 153}},
            {"name": "Fictional Silver Tray", "product_id": 8, "price": 135, "currency": "USD"}]
    tools = [{"tool": "search_catalog", "out": {"currency": "USD", "results": rows}}]
    result = quote_followup.extract_quote(tools, draft)
    if expected is None:
        assert result == []
    else:
        assert [(r["product_id"], r["price"], r["currency"]) for r in result] == [(9, expected, "USD")]


@pytest.mark.parametrize("saved_total,saved_currency,reason", [
    (340, "USD", None), (34000, "KES", "currency"),
    (270, "USD", "amount"), (None, "USD", "unreadable"),
])
def test_customer_confirmed_total_controls_release_of_payment_link(saved_total, saved_currency, reason):
    mismatch = checkout.verify_total(340, "USD", saved_total, saved_currency)
    assert (mismatch or {}).get("kind") == reason


def test_checkout_retry_and_new_customer_request_use_distinct_equal_cart_attempts(checkout_store):
    async def simulate():
        item = {"sku": "CAS-BL-42", "name": "Black Cassock", "qty": 2, "unit_price": 14000}
        delivery = checkout.clean_delivery({"method": "collect", "recipient_name": "Fictional Buyer"})
        fp = checkout.fingerprint("254700000001", [item], "KES", delivery)
        fields = {"items": [item]}
        route, attempt = await checkout.begin(None, channel="whatsapp", key="fixture", fp=fp, fields=fields)
        assert route == "send"
        route, repeated = await checkout.begin(None, channel="whatsapp", key="fixture", fp=fp, fields=fields)
        assert route == "send" and repeated["client_request_id"] == attempt["client_request_id"]
        assert (await checkout.take_or_wait(None, attempt))[0] == "go"
        await checkout.placed(None, attempt["id"], result={"order_id": 1}, hub_order_id=1,
                              hub_order_number="WA-FICTIONAL", review=None)
        route, replay = await checkout.begin(None, channel="whatsapp", key="fixture", fp=fp, fields=fields)
        assert route == "replay" and replay["result"]["order_id"] == 1
        checkout_store.inbound_at = checkout.now() + timedelta(seconds=1)
        route, fresh = await checkout.begin(None, channel="whatsapp", key="fixture", fp=fp, fields=fields)
        assert route == "send" and fresh["client_request_id"] != attempt["client_request_id"]
        assert len(checkout_store.rows) == 2
    asyncio.run(simulate())


@pytest.mark.parametrize("message,expected", [
    ("I paid via M-Pesa", True), ("I have sent the money", True),
    ("I will pay tomorrow", False), ("Can I pay by M-Pesa?", False),
])
def test_customer_payment_claim_is_not_the_same_as_verified_payment(message, expected):
    assert bool(payment_reports.explicit_payment_claim(message)) is expected


def test_only_issued_receipt_for_the_matching_order_and_live_payment_is_usable():
    matching = {"id": 51, "order_id": 10, "status": "paid", "approval_status": "approved"}
    unrelated = {"id": 52, "order_id": 11, "status": "paid", "payment_number": "RCP-DEMO"}
    order = {"id": 10, "payments": [matching, unrelated], "receipt_documents": [
        {"payment_id": 51, "number": "RCP-DEMO", "status": "issued"},
        {"payment_id": 51, "number": "RCP-DRAFT", "status": "draft"},
    ]}
    assert payment_picker.receipt_matches(order, "RCP-DEMO") == [matching]
    assert not payment_picker.receipt_matches(order, "RCP-DRAFT")
    assert payment_picker.usable_payment(matching)
    assert not payment_picker.usable_payment(matching | {"refunded_at": "2027-01-01"})
    assert not payment_picker.usable_payment(matching | {"approval_status": "rejected"})


def test_quoted_message_and_current_order_reference_stay_distinct():
    refs = payment_picker.order_references('[replying to your message: "order WA-OLD"] I paid order WA-NEW')
    assert refs == {"WA-NEW"}


class MemoryRedis:
    def __init__(self):
        self.items = {}

    async def get(self, key):
        return self.items.get(key)

    async def set(self, key, value, **kwargs):
        self.items[key] = value


def test_photo_only_customer_context_is_contact_specific_and_revalidated():
    async def simulate():
        redis = MemoryRedis()
        old = {"name": "Fictional Bronze Thurible", "slug": "bronze-demo", "in_stock": False}
        await product_interest.remember(redis, "messenger", "customer-a", [old])
        await product_interest.remember(redis, "messenger", "customer-b", [{"name": "Fictional Chalice", "slug": "other"}])
        records = await product_interest.recall(redis, "messenger", "customer-a")
        context = product_interest.context_block(records)
        assert "Fictional Bronze Thurible" in context and "OUT OF STOCK" in context
        assert "search_catalog" in context and "fresh" in context
        assert "Fictional Chalice" not in context
        await product_interest.remember(redis, "messenger", "customer-a", [old | {"in_stock": True}])
        assert len(await product_interest.recall(redis, "messenger", "customer-a")) == 1
    asyncio.run(simulate())


class QuoteSession:
    """Fixture for object reads and durable-attempt metadata, no DB connection."""
    def __init__(self, *rows):
        self.rows = iter(rows)
        self.commits = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def scalar(self, _):
        return next(self.rows)

    async def commit(self):
        self.commits += 1

    async def refresh(self, _):
        pass

    async def rollback(self):
        pass


def test_issued_quote_revision_acceptance_duplicate_and_receipt_handoff(monkeypatch):
    """Run actual Neema orchestration against a strict fictional Hub contract."""
    from app.services import messaging
    from app.services.hub_events import _receipt_link_for

    async def simulate():
        phone = "254700000001"
        person_id = UUID(int=10)
        conv = SimpleNamespace(id=UUID(int=20), person_id=person_id,
                               status=ConvStatus.open, intercept_mode=InterceptMode.ai)
        calls, outgoing = [], []
        state = {"quotation_id": 5, "status": "sent", "revision": 1,
                 "quote_number": "QUO-2027-0001", "quote_token": "FictionalQuote_001" * 3,
                 "currency": "KES", "outlet_id": 1, "items": []}
        fixture_key = str(UUID(int=30))

        async def hub(_client, key, action, payload):
            assert key == fixture_key
            assert payload["person_id"] == str(person_id)
            assert payload["conversation_id"] == str(conv.id)
            calls.append((action, dict(payload)))
            if action == "state":
                return dict(state)
            if action == "write":
                assert payload["currency"] == "KES" and payload["fulfillment"] == "collection"
                if state["items"]:
                    assert payload["expected_revision"] == state["revision"]
                    state["revision"] += 1
                assert payload["issue"] is True
                state["items"] = payload["items"]
            elif action == "accept":
                assert payload["expected_revision"] == state["revision"]
                state.update(status="converted", invoice_number="INV-FICTIONAL",
                             pay_token="FictionalInvoice_001" * 3)
            else:
                pytest.fail(f"Unexpected Hub action: {action}")
            return dict(state)

        async def save(_db, _redis, _phone, reply, **kwargs):
            outgoing.append((reply, kwargs["raw_meta"]))

        monkeypatch.setattr(settings, "hub_api_url", "https://hub.example.invalid")
        monkeypatch.setattr(settings, "hub_api_token", "FictionalToken")
        monkeypatch.setattr(settings, "hub_outlet_id", 1)
        monkeypatch.setattr(quotation_automation, "_hub", hub)
        monkeypatch.setattr(runtime, "_answered_after", AsyncMock(return_value=False))
        monkeypatch.setattr(intent, "opted_out", AsyncMock(return_value=False))
        monkeypatch.setattr(messaging, "_send_waba", AsyncMock(return_value="wamid.fictional"))
        monkeypatch.setattr(messaging, "save_outbound_message", save)

        async def turn(number, text, notice=None, inbound=None):
            row = inbound or SimpleNamespace(id=UUID(int=number), raw_meta={}, text=text, created_at=datetime.now(timezone.utc))
            session = QuoteSession(conv, row, notice)
            monkeypatch.setattr("app.database.AsyncSessionLocal", lambda: session)
            parsed = quotation_automation.parse(text)
            assert parsed
            result = await quotation_automation.try_handle(None, phone, parsed, [str(row.id)])
            return result, row

        created, inbound = await turn(30, "Quote 2 x CAS-42 for collection")
        assert created == (True, None, True)
        assert "quotation QUO-2027-0001 (revision 1)" in outgoing[-1][0]
        duplicate, _ = await turn(30, "Quote 2 x CAS-42 for collection", inbound=inbound)
        assert duplicate[0] and len(calls) == len(outgoing) == 1
        notice = SimpleNamespace(raw_meta=outgoing[-1][1])
        changed, _ = await turn(31, "Add 1 x CUP-S to QUO-2027-0001 rev 1", notice)
        assert changed == (True, None, True) and state["revision"] == 2
        assert state["items"] == [{"sku": "CAS-42", "quantity": 2}, {"sku": "CUP-S", "quantity": 1}]
        notice = SimpleNamespace(raw_meta=outgoing[-1][1])
        stale, _ = await turn(32, "I accept QUO-2027-0001 rev 1", notice)
        assert stale == (False, None, False) and len(outgoing) == 2
        other_notice = SimpleNamespace(raw_meta={quotation_automation.META: {
            **notice.raw_meta[quotation_automation.META], "person_id": str(UUID(int=99))}})
        foreign, _ = await turn(33, "I accept QUO-2027-0001 rev 2", other_notice)
        assert foreign == (False, None, False) and len(outgoing) == 2
        accepted, _ = await turn(34, "I accept QUO-2027-0001 rev 2", notice)
        assert accepted == (True, None, True) and "INV-FICTIONAL" in outgoing[-1][0]
        notice = SimpleNamespace(raw_meta=outgoing[-1][1])
        again, _ = await turn(35, "I accept QUO-2027-0001 rev 2", notice)
        assert again == (True, None, False)
        assert [c[0] for c in calls] == ["write", "state", "write", "accept"]
        assert len(outgoing) == 3

        receipt_db, rows = Mock(), Mock()
        rows.scalar_one_or_none.return_value = None
        receipt_db.execute = AsyncMock(return_value=rows)
        event = {"order_number": "WA-FICTIONAL", "invoice_number": "INV-FICTIONAL",
                 "receipt_number": "RCP-FICTIONAL", "public_url": "https://hub.example.invalid/order/FictionalReceiptToken"}
        assert await _receipt_link_for(receipt_db, None, event) == event["public_url"]
        assert not await _receipt_link_for(receipt_db, None, event | {"receipt_number": None})
        assert not await _receipt_link_for(receipt_db, None, event | {"public_url": "https://attacker.invalid/order/token"})
    asyncio.run(simulate())


def _variant_search_fixture(*, selected=None, detail="auto", small_price=125, large_price=140,
                            partial=False, marker_price=None, comparison=False):
    rows = [{"name": "Fictional Cassock", "product_id": 10, "sku": "CAS-FX", "currency": "USD",
             "price": small_price, "variants": [
                 {"variant_id": 11, "sku": "CAS-FX-S", "label": "Fictional Cassock — Small", "price": small_price},
                 {"variant_id": 12, "sku": "CAS-FX-L", "label": "Fictional Cassock — Large", "price": large_price},
             ]}]
    if partial:
        rows[0]["match"] = "partial"
    if comparison:
        rows[0]["comparison_option"] = True
    out = {"currency": "USD", "results": rows}
    args = {"query": "CAS-FX", "detail": detail}
    if selected is not None:
        variant = next(v for v in rows[0]["variants"] if v["variant_id"] == selected)
        out["selected_variant"] = {"product_id": 10, **variant, "currency": "USD"}
        if marker_price is not None:
            out["selected_variant"]["price"] = marker_price
        args["variant"] = variant["sku"]
    return {"tool": "search_catalog", "input": args, "out": out}


@pytest.mark.parametrize("small_price,draft,expected", [
    (125, "Fictional Cassock Large is USD 140.", 12),
    (125, "Fictional Cassock Large is USD 125.", None),
    (125, "Fictional Cassock Small is USD 125.", None),
    (140, "Fictional Cassock Small is USD 140.", None),
    (125, "CAS-FX-S costs USD 125.", None),
])
def test_candidate_selected_variant_binding_is_enforced_in_review_and_followup(small_price, draft, expected):
    tools = [_variant_search_fixture(small_price=small_price),
             _variant_search_fixture(selected=12, small_price=small_price)]
    findings = review.selected_variant_issues(draft, tools)
    # Also exercise the real deterministic reply gate; it must include the
    # focused finding rather than relying on the generic variant-price pool.
    gate = review.rule_findings("Please quote the Large cassock", draft, [], tool_results=tools)
    assert bool(findings) is (expected is None)
    assert bool([f for f in gate if f["hard"] and f["kind"] == "variants"]) is (expected is None)
    quotes = quote_followup.extract_quote(tools, draft)
    assert [q["variant_id"] for q in quotes] == ([] if expected is None else [expected])


@pytest.mark.parametrize("tools", [
    [_variant_search_fixture(selected=12), _variant_search_fixture(selected=11)],
    [_variant_search_fixture(selected=12), _variant_search_fixture(detail="full", comparison=True)],
    [_variant_search_fixture()],
])
def test_multiple_selections_later_explicit_comparison_and_legacy_all_retain_choices(tools):
    draft = "Fictional Cassock Large is USD 140. Fictional Cassock Small is USD 125."
    assert not review.selected_variant_issues(draft, tools)
    assert [q["variant_id"] for q in quote_followup.extract_quote(tools, draft)] == [12, 11]


def test_routine_full_hydration_does_not_reopen_selected_scope():
    tools = [_variant_search_fixture(selected=12), _variant_search_fixture(detail="full")]
    draft = "Fictional Cassock Small costs USD 125."
    assert review.selected_variant_issues(draft, tools)
    assert not quote_followup.extract_quote(tools, draft)


def test_wrong_sibling_price_on_second_product_fails_and_valid_offer_or_total_passes():
    other = {"tool": "search_catalog", "out": {"currency": "USD", "results": [
        {"name": "Fictional Kettle", "product_id": 20, "currency": "USD", "price": 30}]}}
    tools = [other, _variant_search_fixture(selected=12)]
    wrong = "Fictional Kettle is USD 30. Fictional Cassock Large is USD 125."
    assert any(f["hard"] and "belongs to another variant" in f["text"]
               for f in review.rule_findings("Kettle and Large Cassock", wrong, [], tool_results=tools))
    assert not review.selected_variant_issues("Two Fictional Cassock Large come to USD 280.", tools)
    # A customer budget is never a product's verified selling price.
    assert not review.selected_variant_issues("Your budget for Fictional Cassock Large is USD 125.", tools)
    offer = {"tool": "apply_offer", "out": {"granted": True, "product_id": 10,
                                            "variant_id": 12, "currency": "USD", "offer_price": 125}}
    offered = "Fictional Cassock Large is USD 125."
    assert not review.selected_variant_issues(offered, tools + [offer])
    assert [q["variant_id"] for q in quote_followup.extract_quote(tools + [offer], offered)] == [12]


@pytest.mark.parametrize("selected_result", [
    _variant_search_fixture(selected=12, partial=True),
    _variant_search_fixture(selected=12, large_price=None),
])
def test_unverified_selected_variant_cannot_reuse_earlier_broad_price(selected_result):
    tools = [_variant_search_fixture(), selected_result]
    draft = "Fictional Cassock Large is USD 140."
    assert review.selected_variant_issues(draft, tools)
    assert quote_followup.extract_quote(tools, draft) == []


def test_selector_money_and_unrelated_product_are_not_confused_with_selected_evidence():
    other = {"tool": "search_catalog", "out": {"currency": "USD", "results": [
        {"name": "Fictional Kettle", "product_id": 20, "sku": "KET-FX", "currency": "USD", "price": 30}]}}
    tools = [_variant_search_fixture(selected=12, marker_price=777), other]
    assert 777 not in review.figures_in_results(tools)
    assert quote_followup.extract_quote(tools, "Fictional Cassock Large is USD 777.") == []
    assert not review.selected_variant_issues("I can show photos of the Fictional Cassock Small.", tools)
    draft = "Fictional Kettle is USD 30. Fictional Cassock Large is USD 140."
    assert not review.selected_variant_issues(draft, tools)
    assert [(q["product_id"], q.get("variant_id")) for q in quote_followup.extract_quote(tools, draft)] == [(20, None), (10, 12)]


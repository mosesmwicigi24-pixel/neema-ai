"""Fictional checks at shared writer/reviewer and optional selling seams."""
from app.agent import inquiry_context, prompt, review
from app.services import cassock_ladder


def test_compact_profile_retains_corrected_shared_rules_and_fails_on_drift():
    shared = prompt.shared_rules()
    compact = inquiry_context.compact_system(shared)
    assert compact
    for rule in ("catalogue price", "verified OUR RATE", "UNLESS ASKED",
                 "selected reply language", "unverified item or configuration"):
        assert rule in compact
    assert inquiry_context.compact_system(shared.replace("UNLESS ASKED", "ALWAYS")) is None


def test_pending_ack_uses_current_language_over_a_stale_preference():
    assert review.pending_check_language("¿Cuánto cuesta?", "en") == "es"
    assert review.pending_check_language("Magkano?", "en") == "tl"
    assert review.pending_check_language("2", "fil_PH") == "tl"
    assert review.pending_check_language("2") is None


def test_reviewer_has_authoritative_context_and_routes_real_risk(monkeypatch):
    monkeypatch.setattr(review.settings, "review_model_main", "fictional-main")
    monkeypatch.setattr(review.settings, "review_model_light", "fictional-light")
    assert review._reviewer_model("Hello", "Welcome") == "fictional-light"
    assert review._reviewer_model("Bonjour", "Le paiement a été reçu.") == "fictional-main"
    assert review._reviewer_model("Okay", "A colleague will confirm.",
                                  tool_results=[{"tool": "create_order"}]) == "fictional-main"
    block = review._verified_turn_evidence(
        fx={"ZAR": 16, "BAD": float("nan"), "invalid": 2},
        promise={"product": "Cassock", "percent": 5, "secret": "omit"},
        active_subject={"name": "Silver Tray", "variant_id": 9, "description": "omit"},
        preferred_language="fr",
    )
    assert '"ZAR": 16.0' in block
    assert '"variant_id": 9' in block
    assert '"product": "Cassock"' in block and '"selected_reply_language": "fr"' in block
    assert "omit" not in block and "NaN" not in block


def test_queued_and_failed_actions_cannot_be_rewritten_as_completed():
    tools = [
        {"tool": "create_order", "out": {"ok": False}},
        {"tool": "send_product_cards", "input": {"products": ["Cassock"]},
         "out": {"ok": True, "sent_cards": 2, "queued": True}},
        {"tool": "send_measurement_guide", "out": {"ok": True, "queued": True}},
    ]
    notes = review.actions_text(tools)
    assert "CREATED" not in notes and "were SENT" not in notes
    assert notes.count("queued") == 2
    tools[1]["out"].update(queued=False, delivery="sent")
    assert "were SENT" in review.actions_text(tools)


def test_explicit_independent_requests_can_remain_open_after_a_price_answer():
    query = "How much is a cassock? Where are you? Do you deliver to Entebbe? Send me photos."
    result = review.request_coverage_gaps(query, "The Cassock is $130.")
    assert set(result) == {"location", "delivery", "media"}
    delivered = [{"tool": "send_product_cards", "out": {"ok": True, "sent_cards": 2}}]
    answer = "The Cassock is $130. We are in Nairobi and we deliver to Entebbe by DHL."
    assert review.request_coverage_gaps(query, answer, tool_results=delivered) == []
    delivered[0]["out"]["queued"] = True
    assert review.request_coverage_gaps(query, answer, tool_results=delivered) == ["media"]
    assert review.request_coverage_gaps("Harga berapa? Lokasi Bethany House di mana?",
                                        "We can ship to you.") == ["location"]


def test_contents_and_quantity_requests_and_pending_confirmation():
    assert review.request_coverage_gaps("How many cups per tray? What does the tray include?", "The tray is $80.") == [
        "quantity", "contents",
    ]
    assert review.request_coverage_gaps(
        "How many cups per tray? What does the tray include?", "It comes with 40 cups and a lid.",
    ) == []
    question = "How much is the special tray?"
    ack = "I've asked our team to confirm the exact item and its price."
    assert review.request_coverage_gaps(question, ack) == ["price"]
    tools = [{"tool": "check_availability", "out": {"team_check_open": True, "team_check_recorded": True}}]
    assert review.request_coverage_gaps(question, ack, tool_results=tools) == []


def test_upgrade_requires_an_answered_single_price_request():
    cassock = {"name": "Cassock", "hub_product_id": 1,
               "catalog_metadata": {"related_products": [{"product_id": 2, "relationship": "upgrade"}]}}
    assert cassock_ladder.applies([cassock], "How much is a cassock?", "Cassock is $130.")
    assert not cassock_ladder.applies([cassock], "Cassock price?", "Cassock is $130.",
                                     preferred_language="fr")
    assert not cassock_ladder.applies([cassock], "How much is a cassock? Where is your shop?", "Cassock is $130.")
    assert not cassock_ladder.applies([cassock], "How much is a cassock and do you ship to Entebbe?", "Cassock is $130.")
    assert not cassock_ladder.applies([cassock], "How much is a cassock?", "Cassock is $130. Which size would you like?")


def test_budget_and_cache_telemetry_keep_existing_key_labels():
    from app.core.telemetry import telemetry_slug
    from app.services import ai_budget, cache_gaps

    assert ai_budget._slug is cache_gaps._slug is telemetry_slug
    for original in (None, "", "REVIEW:WhatsApp", "Agent Review v1.0", "ÅB/é", "a" * 45):
        historical = "".join(ch if ch.isalnum() or ch in "-_." else "-"
                             for ch in str(original or "other").lower())[:40] or "other"
        assert telemetry_slug(original) == historical


def test_shop_hours_are_not_a_live_opening_or_delivery_promise():
    shared = prompt.shared_rules()
    compact = inquiry_context.compact_system(shared)
    assert compact
    assert "SHOP HOURS are the published standing schedule" in compact
    assert "tool confirms it was recorded" in compact
    assert "authorized scoped offer" in compact


def test_schedule_helpers_keep_each_caller_and_existing_nairobi_arithmetic():
    from datetime import datetime, timezone
    from app.jobs import cart_recovery, payment_followup, seasonal_outreach
    from app.services import hub_events
    from app.core import local_time

    for hour, expected in [(0, 3), (5, 8), (17, 20), (23, 2)]:
        stamp = datetime(2027, 1, 1, hour, tzinfo=timezone.utc)
        assert local_time.nairobi_hour(stamp) == expected
        assert cart_recovery._nairobi_hour(stamp) == payment_followup._nairobi_hour(stamp) == expected
        assert seasonal_outreach._nairobi_hour(stamp) == hub_events._nairobi_hour(stamp) == expected


def test_live_shop_assurance_needs_more_than_published_schedule():
    question = "Are you working today?"
    for unsupported in ("Yes, we are working today.", "Our shop is open right now.",
                        "Tuko wazi leo.", "Nous sommes ouverts aujourd'hui."):
        findings = review.rule_findings(question, unsupported, [])
        assert any(f["kind"] == "shop_open_unverified" and f["hard"] for f in findings)
    for supported in ("Our usual shop hours are Monday–Saturday, 8 AM–5 PM.",
                      "Please call our team to confirm whether we are open today.",
                      "I've asked the team to confirm today's opening."):
        assert not review.live_shop_assurance(supported)


def test_whole_local_conversion_below_one_hundred_is_verified():
    row = {"name": "Wafer Pack", "price": 450, "price_kes": 450, "price_usd": 4.50,
           "prices": {"KES": 450, "USD": 4.50}}
    findings = review.rule_findings("How much is a wafer pack in rands?", "Wafer Pack is R74.",
                                    [row], fx={"ZAR": 16.43}, currency="USD")
    assert not any(f["kind"] in ("figure", "binding") for f in findings)
    wrong = review.rule_findings("How much is a wafer pack in rands?", "Wafer Pack is R78.",
                                 [row], fx={"ZAR": 16.43}, currency="USD")
    assert any(f["kind"] in ("figure", "binding") for f in wrong)


def test_timezone_and_tally_helpers_preserve_existing_contracts():
    import asyncio
    from datetime import datetime, timedelta, timezone
    from app.core.local_time import utc_aware
    from app.core.telemetry import parse_integer_tally
    from app.services import actions, customer_state, commitments, photo_memory
    from app.agent import cooling, domain

    naive = datetime(2027, 1, 1, 5)
    aware = naive.replace(tzinfo=timezone(timedelta(hours=3)))
    for owner in (actions, customer_state, commitments, photo_memory):
        assert owner._aware(None) is None
        assert owner._aware(naive) == utc_aware(naive) == naive.replace(tzinfo=timezone.utc)
        assert owner._aware(aware) is aware

    raw = {b"ok": b"4", "missing": None, b"invalid": b"x", "negative": -2}
    assert parse_integer_tally(raw) == {"ok": 4, "negative": -2}
    class Redis:
        def __init__(self):
            self.keys = []
        async def hgetall(self, key):
            self.keys.append(key)
            return raw
    redis = Redis()
    for owner in (cooling, domain):
        assert asyncio.run(owner.read_tally(redis)) == {"ok": 4, "negative": -2}
    assert redis.keys[0].startswith("cool:") and redis.keys[1].startswith("guard:")

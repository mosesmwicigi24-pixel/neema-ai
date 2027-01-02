"""Fictional regression scenarios for the commercial instruction harmonization."""
from types import SimpleNamespace
from datetime import datetime, timezone
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest

from app.agent import policy, tools, order_sheet
from app.core.config import settings


@pytest.mark.parametrize("latest", ["No, wait", "What is the delivery fee?", "Do not place it yet",
                                    "Yes, but I need a quotation", "Yes, don't place the order",
                                    "Yes, if my committee agrees", "Ndiyo lakini subiri",
                                    "Confirm the price", "Nataka bei", "Nitumie picha", "Yes, send more photos"])
def test_latest_customer_message_supersedes_old_consent(latest):
    assert not policy.customer_agreed([latest, "Yes please, go ahead"])
    assert not tools._accepts(latest)


def test_initial_payment_request_is_not_a_revised_total_acceptance():
    assert policy.customer_agreed(["How do I pay?"])
    assert not tools._accepts("How do I pay?")
    assert tools._accepts("Yes, proceed")
    assert tools._accepts("Yes, I accept the quote")
    assert not policy.customer_agreed(["Yes, I accept QUO-2027-0001 rev 2"])


def test_accepting_a_priced_basket_cannot_omit_a_quoted_line():
    from app.services.checkout import quote_for_cart

    tray = {"product_id": 1, "quantity": 1, "currency": "KES", "price": 200}
    cups = {"product_id": 2, "quantity": 2, "currency": "KES", "price": 50}
    assert quote_for_cart([tray], [tray, cups], "KES") == []
    assert quote_for_cart([tray, cups], [tray, cups], "KES") == [tray, cups]
    # The customer may select one of explicitly quoted alternatives.
    options = [{**tray, "comparison_option": True}, {**cups, "comparison_option": True}]
    assert quote_for_cart([tray], options, "KES") == [options[0]]


@pytest.mark.asyncio
async def test_enforced_consent_hold_survives_unavailable_telemetry(monkeypatch):
    monkeypatch.setattr(settings, "policy_mode", "enforce")
    monkeypatch.setattr(settings, "policy_enforce", "ORD-01")

    async def cart(*args):
        return {"items": [{"name": "Fictional cup", "qty": 1, "unit_price": 500}]}

    async def words(*args, **kwargs):
        return ["No, wait", "Yes please"]

    async def telemetry(*args, **kwargs):
        raise RuntimeError("fictional outage")

    monkeypatch.setattr(tools.cartmod, "get_cart", cart)
    monkeypatch.setattr(tools, "_recent_customer_words", words)
    monkeypatch.setattr(policy, "record", telemetry)
    ctx = SimpleNamespace(db=None, redis=None, wa_id="fictional", channel="messenger", read_only=False)
    assert "no order was created" in (await tools._create_order({}, ctx))["error"]


@pytest.mark.asyncio
async def test_persisted_newer_message_blocks_a_debounced_order_turn(monkeypatch):
    class Record:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def execute(self, query):
            return SimpleNamespace(all=lambda: [("new", "No"), ("old", "Yes")])

    monkeypatch.setattr("app.database.AsyncSessionLocal", Record)
    ctx = SimpleNamespace(wa_id="fictional", channel="messenger", inbound_ids=("old",), customer_words=("Yes",))
    assert await tools._recent_customer_words(ctx, require_current=True) == []
    ctx.inbound_ids = ("old", "new")
    assert not policy.customer_agreed(await tools._recent_customer_words(ctx, require_current=True))


@pytest.mark.parametrize("reply", ["Your budget is ZMW 300", "The price is USD 300 in total",
                                  "We have 300 cups", "Each tray costs ZMW 300",
                                  "The fictional tray totals ZMW 300", "A deposit of ZMW 300"])
def test_only_a_current_whole_cart_total_gets_the_line_breakdown(reply):
    items = [{"name": "Fictional tray", "qty": 1, "unit_price": 200},
             {"name": "Fictional cup", "qty": 2, "unit_price": 50}]
    assert order_sheet.total_breakdown(reply, items, 300, "ZMW") == reply
    actual = order_sheet.total_breakdown("Your order total is ZMW 300.", items, 300, "ZMW")
    assert "1 × Fictional tray = ZMW 200" in actual and "2 × Fictional cup = ZMW 100" in actual
    # Never list figures that do not reconcile to the spoken total.
    assert order_sheet.total_breakdown("Total ZMW 250", items, 250, "ZMW") == "Total ZMW 250"


def test_failed_lookup_cannot_validate_a_stale_price_or_order_claim():
    earlier = ["The fictional tray costs USD 300."]
    assert policy.stale_figures("The fictional tray costs USD 300.",
                               [{"tool": "search_catalog", "out": {"error": "unavailable"}}], earlier) == [300]
    assert policy.stale_figures("The fictional tray costs USD 300.",
                               [{"tool": "search_catalog", "out": {"results": []}}], earlier) == [300]
    assert policy.stale_figures("The fictional tray costs USD 300.",
                               [{"tool": "search_catalog", "out": {"results": [{"price": 200}]}}], earlier) == [300]
    findings = policy.evaluate("Your order has been placed.", route=policy.LIVE,
                               tool_log=[{"tool": "check_order_status", "out": {"found": False}}])
    assert any(f["policy"] == "ORD-02" for f in findings)
    findings = policy.evaluate("We can offer 10% off.", route=policy.LIVE,
                               tool_log=[{"tool": "apply_offer", "out": {"offer": {"percent": 10}, "granted": False}}])
    assert any(f["policy"] == "FIN-02" for f in findings)


def test_failed_or_unrelated_actions_do_not_support_promises():
    ask = "Let me confirm with my colleague."
    for out in ({"ok": False}, {"ok": True, "team_check_recorded": False}, {"ok": True, "team_asked": False}):
        findings = policy.evaluate(ask, route=policy.LIVE, tool_log=[{"tool": "check_availability", "out": out}])
        assert any(f["policy"] == "ACT-01" for f in findings)
    follow = "I'll check in on Friday."
    findings = policy.evaluate(follow, route=policy.LIVE,
                               tool_log=[{"tool": "handoff_to_human", "out": {"ok": True, "team_told": True}}])
    assert any(f["policy"] == "ACT-04" for f in findings)
    findings = policy.evaluate(follow, route=policy.LIVE,
                               tool_log=[{"tool": "schedule_check_in", "out": {"ok": True, "preview": True}}])
    assert any(f["policy"] == "ACT-04" for f in findings)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["superseded", "mismatched"])
async def test_formal_quote_approval_must_match_the_latest_persisted_command(monkeypatch, mode):
    from app.models.conversation import InterceptMode
    from app.services import quotation_automation as quote

    person_id, conversation_id, accepted_id = uuid4(), uuid4(), uuid4()
    latest = SimpleNamespace(id=uuid4() if mode == "superseded" else accepted_id,
                             text="No, wait", created_at=datetime.now(timezone.utc), raw_meta={})
    conversation = SimpleNamespace(id=conversation_id, person_id=person_id, intercept_mode=InterceptMode.ai)

    class Record:
        async def __aenter__(self):
            self.rows = iter((conversation, latest))
            return self

        async def __aexit__(self, *args):
            pass

        async def scalar(self, query):
            return next(self.rows)

    monkeypatch.setattr("app.database.AsyncSessionLocal", Record)
    monkeypatch.setattr(settings, "hub_api_token", "fictional")
    monkeypatch.setattr(settings, "hub_outlet_id", 1)
    hub = AsyncMock()
    monkeypatch.setattr(quote, "_hub", hub)
    command = quote.parse("I accept QUO-2027-0001 rev 2")
    assert await quote.try_handle(None, "254700000001", command, [str(accepted_id)]) == (False, None, False)
    hub.assert_not_awaited()


@pytest.mark.parametrize("text", ["We have 300 cups. Shall we proceed?", "The order total is USD 300. Proceed?",
                                  "Your original amount was KES 300. Do you agree?", "Order number 300. Proceed?",
                                  "Your total is KES 300.", "Which colour should we use?"])
def test_revised_total_always_needs_a_current_currency_bearing_total_request(text):
    from app.models.message import MsgDirection
    from app.services.checkout import confirmation_after_total
    inbound = [(MsgDirection.inbound, "Yes", {})]
    older = [(MsgDirection.outbound, "The revised order total is KES 300. Do you accept?", {})]
    assert confirmation_after_total(inbound + [(MsgDirection.outbound, text, {})] + older, 300, "KES") == (False, [])
    shown, words = confirmation_after_total(inbound + older, 300, "KES")
    assert shown and policy.customer_agreed(words, allow_payment_request=False)
    uncertain = [(MsgDirection.outbound, older[0][1], {"delivery": {"status": "unknown"}})]
    assert confirmation_after_total(inbound + uncertain, 300, "KES") == (False, [])


@pytest.mark.asyncio
@pytest.mark.parametrize("missing_id", [True, False])
async def test_queued_measurement_guide_does_not_claim_an_uncertain_send(monkeypatch, missing_id):
    from app.services import messaging

    monkeypatch.setattr(settings, "measurement_guide_url", "https://fictional.example/guide.jpg")
    send = AsyncMock(return_value=None) if missing_id else AsyncMock(side_effect=messaging.SendOutcomeUnknown())
    monkeypatch.setattr(messaging, "_send_waba_image", send)
    save = AsyncMock()
    monkeypatch.setattr(messaging, "save_outbound_message", save)
    ctx = tools.ToolContext(db=None, redis=None, wa_id="254700000001", channel="whatsapp", outbox=[])
    queued = await tools._send_measurement_guide({}, ctx)
    assert queued["queued"] and queued["queue_key"] == "measurement_guide"
    send.assert_not_awaited()
    result = await ctx.outbox[0]["send"]()
    assert result == {"ok": False, "sent_cards": 0, "delivery": "unknown"}
    assert save.await_args.kwargs["raw_meta"] == {"delivery": {"status": "unknown"}}
    send.assert_awaited_once()

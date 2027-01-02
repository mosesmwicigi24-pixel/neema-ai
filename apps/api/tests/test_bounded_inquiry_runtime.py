"""Shared-turn replay of the recorded cost failure, using fictional handles."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.agent import cart, runtime
from app.agent.llm import FakeLLM
from app.models.conversation import InterceptMode
from app.services import active_product, customer_state, deals, promotions
from test_catalog_runtime_transport import _DB


QUESTION = "Good morning do you have wooden commomion set double with cup na po. Magkano"
SUBJECT = "wooden communion set double with cup"


def setup_clean_turn(monkeypatch, *, language=None, active_order=False, mode=InterceptMode.ai):
    monkeypatch.setattr(runtime.settings, "tier2_bounded_product_context", True)
    monkeypatch.setattr(runtime, "_history", AsyncMock(return_value=[]))
    monkeypatch.setattr(active_product, "recall", AsyncMock(return_value={}))
    monkeypatch.setattr(active_product, "remember", AsyncMock())
    monkeypatch.setattr(promotions, "granted_promise", AsyncMock(return_value=None))
    monkeypatch.setattr(promotions, "campaign_now", AsyncMock(return_value=None))
    monkeypatch.setattr(cart, "get_cart", AsyncMock(return_value={"items": [{"name": "Fictional"}] if active_order else []}))
    monkeypatch.setattr(deals, "_conversation_of", AsyncMock(return_value=SimpleNamespace(intercept_mode=mode, person_id=None, id=None)))
    monkeypatch.setattr(deals, "guidance_for", AsyncMock(return_value=None))
    monkeypatch.setattr(customer_state, "live_note", AsyncMock(return_value=None))
    monkeypatch.setattr(customer_state, "language_for", AsyncMock(return_value=language))
    monkeypatch.setattr("app.core.hub_client.fetch_hub_catalog", AsyncMock(return_value=[]))


@pytest.mark.parametrize("channel,key", [("whatsapp", "254700000001"),
                                        ("messenger", "fictional-messenger"),
                                        ("whatsapp", "web_fictional")])
def test_recorded_pending_check_replay_zero_provider_calls(monkeypatch, channel, key):
    setup_clean_turn(monkeypatch)
    attempts = []

    async def tool(name, args, ctx):
        attempts.append(name)
        assert ctx.enquiry_subject == SUBJECT
        assert ctx.allowed_tools == {"search_catalog", "check_availability", "handoff_to_human"}
        if name == "search_catalog":
            assert args["query"] == SUBJECT
            return {"count": 0, "results": [], "confirmation_required": True, "subject": SUBJECT}
        assert name == "check_availability" and args["item"] == SUBJECT
        return {"ok": True, "item": SUBJECT, "team_check_open": True, "team_check_recorded": True}

    monkeypatch.setattr(runtime, "run_tool", tool)
    llm = FakeLLM([])
    llm.complete = AsyncMock(side_effect=AssertionError("The verified check never needs a writer"))
    facts = {}
    reply = asyncio.run(runtime.run_turn(_DB(), None, key, QUESTION, llm, channel=channel,
                                        external_id=(key if channel == "messenger" else None), turn_facts=facts))
    assert "Salamat po" in reply
    assert facts["intent_lane"] == "verified_pending_check"
    assert facts["review"] == "pass"
    assert attempts == ["search_catalog", "check_availability"]
    assert not any(facts["usage"].values())
    llm.complete.assert_not_awaited()


@pytest.mark.parametrize("condition", ["failed_check", "ambiguous", "unsupported_language", "owner", "cart", "switch"])
def test_unproved_or_sensitive_turn_does_not_send_deterministic_ack(monkeypatch, condition):
    setup_clean_turn(monkeypatch, language="ja" if condition == "unsupported_language" else None,
                     active_order=condition == "cart", mode=InterceptMode.human if condition == "owner" else InterceptMode.ai)
    if condition == "switch":
        monkeypatch.setattr(runtime.settings, "tier2_bounded_product_context", False)
    attempts = []

    async def tool(name, args, ctx):
        attempts.append(name)
        if name == "search_catalog":
            return {"count": 0, "results": [], "confirmation_required": True,
                    "ambiguous_matches": condition == "ambiguous", "subject": SUBJECT}
        return {"ok": False, "item": SUBJECT, "team_check_recorded": False}

    monkeypatch.setattr(runtime, "run_tool", tool)
    llm = FakeLLM([{"text": "Thank you for your inquiry."}])
    writer = AsyncMock(wraps=llm.complete)
    llm.complete = writer
    from app.agent import review
    monkeypatch.setattr(review, "review_reply", AsyncMock(return_value={"ok": True, "issues": [], "hard": [], "soft": [], "kinds": [], "by": "rules"}))
    facts = {}
    reply = asyncio.run(runtime.run_turn(_DB(), None, "254700000001", QUESTION, llm, turn_facts=facts))
    assert "asked our team" not in reply
    assert facts.get("intent_lane") != "verified_pending_check"
    assert writer.await_count >= 1
    if condition == "failed_check":
        assert attempts[:2] == ["search_catalog", "check_availability"]
    elif condition == "ambiguous":
        assert attempts == ["search_catalog"]
    else:
        assert attempts == []
    if condition in {"failed_check", "ambiguous", "unsupported_language"}:
        assert facts.get("intent_lane") == "bounded_product"
        assert {t["name"] for t in writer.call_args_list[0].kwargs["tools"]} == {"search_catalog", "check_availability", "handoff_to_human"}
    else:
        assert len(writer.call_args_list[0].kwargs["tools"]) > 3

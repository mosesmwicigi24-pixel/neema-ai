import json
from types import SimpleNamespace

import pytest

from app.agent import usage_attribution as usage


@pytest.mark.asyncio
async def test_web_turn_trace_counts_real_completions_without_customer_text(caplog):
    @usage.tracked_turn
    async def turn(wa_id, llm, channel="whatsapp", turn_facts=None, inbound_ids=None):
        assert usage.current_trace_id() == turn_facts["trace_id"]
        usage.record_request("fixture-model", "web", "private instructions", [
            {"content": "fictional customer secret"},
            {"content": [{"type": "tool_result", "content": "private price"}]},
        ], [{"name": "lookup"}])
        usage.record_completion("fixture-model", "web", fresh=100, cached=20, written=10,
                                written_1h=0, output=15, usd=.001)
        return "fictional reply"

    caplog.set_level("INFO", logger="neema.usage")
    facts = {}
    assert await turn("web_fictional", SimpleNamespace(purpose="web"), turn_facts=facts,
                      inbound_ids=["fixture-inbound"]) == "fictional reply"
    events = [json.loads(r.message.split(" ", 1)[1]) for r in caplog.records if r.name == "neema.usage"]
    assert len(events) == 3
    assert {e["trace_id"] for e in events} == {facts["trace_id"]}
    assert events[-1]["channel"] == "web"
    assert events[-1]["input_tokens"] == 130 and events[-1]["calls"] == 1
    assert events[-1]["estimated_cost_microusd"] == 1000
    assert "secret" not in caplog.text and "private price" not in caplog.text
    assert usage.current_trace_id() is None


@pytest.mark.asyncio
async def test_failed_trace_cannot_leak_to_following_turn():
    @usage.tracked_turn
    async def turn(wa_id, llm):
        assert usage.current_trace_id()
        raise RuntimeError("fixture")

    with pytest.raises(RuntimeError, match="fixture"):
        await turn("fake", SimpleNamespace(purpose="web"))
    assert usage.current_trace_id() is None

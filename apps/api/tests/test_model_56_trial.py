"""Offline provider and billing scenarios for the integrated Sonnet 5.6 configuration."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace

import pytest

import app.main  # noqa: F401 — register SQLAlchemy models
from app.agent import llm
from app.core.ai_pricing import estimate_cost_usd
from app.core.config import Settings, settings
from app.services import messaging


def test_candidate_price_entry_does_not_match_the_legacy_sonnet_prefix():
    for model in ("claude-sonnet-5-6", "claude-sonnet-5-6-20261221"):
        # 10k fresh, 60k read, 20k 5m write, 10k 1h write, 1k output.
        assert estimate_cost_usd(model, 100_000, 1_000, 60_000, 30_000, 10_000) == pytest.approx(0.126)
    assert estimate_cost_usd("claude-sonnet-5", 100_000, 0, 100_000) == pytest.approx(0.02)
    assert estimate_cost_usd("claude-sonnet-5-5", 100_000, 0, 100_000) == pytest.approx(0.01)


def test_haiku_threshold_counts_cache_reads_and_writes_and_prices_output_at_same_tier():
    # This includes all cache classes, so the extra token raises the rate of
    # the entire request. Output length alone never selects the premium tier.
    assert estimate_cost_usd("claude-haiku-5-5", 100_000, 10_000, 40_000, 20_000, 5_000) == pytest.approx(0.012275)
    assert estimate_cost_usd("claude-haiku-5-5", 100_001, 10_000, 40_000, 20_000, 5_000) == pytest.approx(0.0613755, abs=0.000001)
    assert estimate_cost_usd("claude-haiku-5-5", 100_000, 128_000) == pytest.approx(0.074)
    assert estimate_cost_usd("claude-haiku-5-5", 100_000, 1_000, 100_000) == pytest.approx(0.0015)
    assert estimate_cost_usd("claude-haiku-5-5", 100_001, 1_000, 100_001) == pytest.approx(0.0075)


def test_integrated_configuration_uses_sonnet_56_and_preserves_the_reviewers(monkeypatch):
    fields = Settings.model_fields
    assert fields["tier2_model"].default == "claude-sonnet-5-6"
    assert fields["tier2_model_light"].default == "claude-haiku-5-5"
    assert fields["review_model_main"].default == "claude-sonnet-5"
    assert fields["review_model_light"].default == "claude-haiku-5-5"
    assert fields["catalog_compact_results"].default is True
    assert fields["tier2_state_sensitive_routing"].default is True
    assert fields["tier2_sonnet_56_effort"].default == "high"
    monkeypatch.setattr(settings, "tier2_sonnet_56_effort", "medium")
    monkeypatch.setattr(settings, "model_fallbacks", fields["model_fallbacks"].default)
    assert llm._model_params("claude-sonnet-5-6") == {"output_config": {"effort": "medium"}}
    assert llm._model_params("claude-sonnet-5-5") == {"output_config": {"effort": "high"}}
    assert llm._model_params("claude-haiku-5-5") == {"output_config": {"effort": "low"}}
    assert llm._model_params("claude-sonnet-5") == {}
    assert llm.fallback_model("claude-sonnet-5-6") == "claude-sonnet-5-5"
    assert llm.fallback_model("claude-sonnet-5-5") == "claude-sonnet-5"
    # An operator-supplied mapping remains authoritative; no implicit fallback.
    monkeypatch.setattr(settings, "model_fallbacks", "")
    assert llm.fallback_model("claude-sonnet-5-6") is None


def test_environment_can_independently_roll_back_the_integrated_defaults(monkeypatch):
    monkeypatch.setenv("TIER2_MODEL", "claude-sonnet-5-5")
    monkeypatch.setenv("CATALOG_COMPACT_RESULTS", "false")
    monkeypatch.setenv("TIER2_STATE_SENSITIVE_ROUTING", "false")
    restored = Settings(_env_file=None, database_url="postgresql+asyncpg://fixture@localhost/fixture",
                        database_url_sync="postgresql+psycopg2://fixture@localhost/fixture",
                        secret_key="offline-fixture")
    assert restored.tier2_model == "claude-sonnet-5-5"
    assert restored.tier2_model_light == "claude-haiku-5-5"
    assert restored.catalog_compact_results is False
    assert restored.tier2_state_sensitive_routing is False


class ScriptedClient:
    """Records request shape, then returns the next fake SDK result."""

    def __init__(self, responses):
        self.messages = self
        self.responses = list(responses)
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(deepcopy(kwargs))
        return self.responses.pop(0)


def _response(content, *, stop="end_turn", fresh=10_000, output=100, read=0, written=0, one_hour=0):
    return SimpleNamespace(
        content=content,
        stop_reason=stop,
        stop_details=None,
        usage=SimpleNamespace(input_tokens=fresh, output_tokens=output,
                              cache_read_input_tokens=read, cache_creation_input_tokens=written,
                              cache_creation=SimpleNamespace(ephemeral_1h_input_tokens=one_hour)),
    )


def _candidate(client, *, model="claude-sonnet-5-6"):
    obj = llm.AnthropicLLM.__new__(llm.AnthropicLLM)
    obj._client, obj._model, obj._max_tokens, obj._cache = client, model, 4096, True
    obj.purpose = "model-56-offline"
    return obj


@pytest.fixture
def metered(monkeypatch):
    seen = []

    async def meter(model, usage, purpose):
        seen.append((model, dict(usage), purpose))

    async def noop(*args, **kwargs):
        pass

    monkeypatch.setattr("app.services.ai_budget.meter", meter)
    monkeypatch.setattr("app.services.ai_budget.count", noop)
    monkeypatch.setattr("app.services.cache_gaps.record", noop)
    monkeypatch.setattr(settings, "model_fallbacks", "claude-sonnet-5-6:claude-sonnet-5-5")
    monkeypatch.setattr(settings, "tier2_sonnet_56_effort", "medium")
    return seen


def test_candidate_tool_loop_keeps_signed_thinking_and_never_returns_it_as_reply(metered):
    signature = {"type": "thinking", "thinking": "", "signature": "fictional-signed-block"}
    redacted = {"type": "redacted_thinking", "data": "fictional-redacted-block"}
    tool = {"type": "tool_use", "id": "tool_1", "name": "search_catalog", "input": {"query": "cassock"}}
    client = ScriptedClient([
        _response([signature, redacted, tool], stop="tool_use"),
        _response([{"type": "text", "text": "Which colour would you prefer?"}]),
    ])
    writer = _candidate(client)
    history = [{"role": "user", "content": "Cassock please."}]
    system = ["Shared rules", "Market rules", "Customer facts"]
    tools = [{"name": "search_catalog", "input_schema": {"type": "object"}}]
    first = asyncio.run(writer.complete(system=system, messages=history, tools=tools))
    assert first.text == ""
    assert first.assistant_content == [signature, redacted, tool]
    assert first.tool_calls[0].id == "tool_1"
    history.append({"role": "assistant", "content": first.assistant_content})
    history.append({"role": "user", "content": [{"type": "tool_result", "tool_use_id": "tool_1", "content": "Colour options"}]})
    second = asyncio.run(writer.complete(system=system, messages=history, tools=tools))
    assert second.text == "Which colour would you prefer?"
    request1, request2 = client.calls
    assert request1["system"] == request2["system"] and request1["tools"] == request2["tools"]
    assert request2["messages"][1]["content"] == [signature, redacted, tool]
    assert all(c["output_config"] == {"effort": "medium"} for c in client.calls)
    assert len(metered) == 2


@pytest.mark.parametrize("stop,content", [
    ("model_context_window_exceeded", [{"type": "text", "text": "The colour is"}]),
    ("max_tokens", [{"type": "thinking", "thinking": "", "signature": "fictional"}]),
    ("refusal", [{"type": "text", "text": ""}]),
])
def test_unusable_candidate_result_falls_back_once_and_bills_both_attempts(metered, stop, content):
    client = ScriptedClient([
        _response(content, stop=stop, fresh=50_000, output=200, read=10_000, written=10_000, one_hour=6_000),
        _response([{"type": "text", "text": "Please choose a size."}], fresh=20_000, output=100),
    ])
    writer = _candidate(client)
    result = asyncio.run(writer.complete(system="Rules", messages=[{"role": "user", "content": "Help me choose"}], tools=[]))
    assert result.text == "Please choose a size." and writer.last_model == "claude-sonnet-5-5"
    assert [r["model"] for r in client.calls] == ["claude-sonnet-5-6", "claude-sonnet-5-5"]
    assert client.calls[0]["messages"] == client.calls[1]["messages"]
    assert [x[0] for x in metered] == ["claude-sonnet-5-6", "claude-sonnet-5-5"]
    assert metered[0][1]["cache_write_1h_tokens"] == 6_000
    assert result.usage["input_tokens"] == 70_000
    assert result.usage["estimated_cost_microusd"] == 178_000


def test_normal_truncation_is_left_to_the_turn_handler(metered):
    client = ScriptedClient([_response([{"type": "text", "text": "Partial answer"}], stop="max_tokens")])
    writer = _candidate(client)
    result = asyncio.run(writer.complete(system="Rules", messages=[{"role": "user", "content": "Help"}], tools=[]))
    assert result.stop_reason == "max_tokens" and len(client.calls) == 1


def test_thinking_blocks_never_receive_cache_controls():
    signed = {"type": "thinking", "thinking": "", "signature": "fictional"}
    messages = [{"role": "assistant", "content": [signed]}]
    assert llm._cache_last_message(messages) == messages
    assert "cache_control" not in signed


def test_tool_bearing_context_stop_is_left_to_turn_handler(metered):
    tool = {"type": "tool_use", "id": "tool_1", "name": "search_catalog", "input": {"query": "tray"}}
    client = ScriptedClient([_response([tool], stop="model_context_window_exceeded")])
    writer = _candidate(client)
    result = asyncio.run(writer.complete(system="Rules", messages=[{"role": "user", "content": "Help"}], tools=[]))
    assert result.stop_reason == "model_context_window_exceeded"
    assert len(client.calls) == len(metered) == 1


class MemoryDB:
    def __init__(self):
        self.rows = []

    def add(self, row):
        self.rows.append(row)

    async def commit(self):
        pass


def test_ledger_sums_two_individual_haiku_rates_instead_of_long_context_aggregate(metered):
    client = ScriptedClient([
        _response([{"type": "text", "text": "One"}], fresh=60_000, output=200),
        _response([{"type": "text", "text": "Two"}], fresh=60_000, output=200),
    ])
    writer = _candidate(client, model="claude-haiku-5-5")
    responses = [asyncio.run(writer.complete(system="Rules", messages=[{"role": "user", "content": "Help"}], tools=[])) for _ in range(2)]
    totals = {k: sum(r.usage[k] for r in responses) for k in responses[0].usage}
    db = MemoryDB()
    result = asyncio.run(messaging.log_agent_usage(db, "fictional", "claude-haiku-5-5", totals))
    assert totals["input_tokens"] == 120_000
    assert result["cost_usd"] == pytest.approx(0.0122)
    assert db.rows[0].cost_usd == pytest.approx(0.0122)
    # Legacy callers keep a usable estimate in the absence of call breakdowns.
    del totals["estimated_cost_microusd"]
    result = asyncio.run(messaging.log_agent_usage(db, "fictional", "claude-haiku-5-5", totals))
    assert result["cost_usd"] == pytest.approx(0.061)

from collections import Counter
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from anthropic import BadRequestError

from app.agent import llm
from app.services import ai_budget


class _Batch:
    def __init__(self, counts):
        self.counts = counts
        self.pending = Counter()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass

    def hincrby(self, key, field, value):
        assert key == ai_budget.request_metrics_key()
        self.pending[field] += value

    def expire(self, key, ttl):
        assert key == ai_budget.request_metrics_key()
        assert ttl >= 7 * 86400

    async def execute(self):
        self.counts.update(self.pending)


def _reply(stop_reason="end_turn", *, cache_split=True):
    return SimpleNamespace(
        usage=SimpleNamespace(
            input_tokens=400, output_tokens=80, cache_read_input_tokens=100,
            cache_creation_input_tokens=900,
            cache_creation=SimpleNamespace(ephemeral_5m_input_tokens=200,
                                           ephemeral_1h_input_tokens=700) if cache_split else None,
        ),
        content=[{"type": "text", "text": "A verified reply"}],
        stop_reason=stop_reason,
    )


def _client(monkeypatch, *responses):
    monkeypatch.setattr(llm, "fallback_model", lambda _: "claude-sonnet-5")
    monkeypatch.setattr(ai_budget, "meter", AsyncMock())
    from app.services import cache_gaps
    monkeypatch.setattr(cache_gaps, "record", AsyncMock())
    client = llm.AnthropicLLM(api_key="unused", model="claude-sonnet-5-5", purpose="comment")
    client._client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock(side_effect=responses)))
    return client


@pytest.mark.asyncio
async def test_billed_refusal_and_fallback_each_count_once(monkeypatch):
    counts = Counter()
    monkeypatch.setattr(ai_budget, "_sink", SimpleNamespace(pipeline=lambda **_: _Batch(counts)))
    client = _client(monkeypatch, _reply("refusal"), _reply())
    reply = await client.complete(system=["rules"], messages=[{
        "role": "user", "content": [{"type": "tool_result", "tool_use_id": "ignored",
                                     "content": [{"type": "image", "source": {}}]}],
    }], tools=[])

    assert reply.text == "A verified reply"
    assert counts["comment:claude-sonnet-5-5:fallback_refusal"] == 0
    assert counts["comment:claude-sonnet-5:fallback_refusal"] == 1
    for model in ("claude-sonnet-5-5", "claude-sonnet-5"):
        prefix = f"comment:{model}:"
        fallback = {"fallback_refusal": 1} if model == "claude-sonnet-5" else {}
        assert {key.removeprefix(prefix): value for key, value in counts.items()
                if key.startswith(prefix) and "microusd" not in key} == {
            "attempts": 1, "image_attempts": 1, "calls": 1, "fresh": 400,
            "cached": 100, "output": 80, "write_5m": 200, "write_1h": 700,
            "rules_write_calls": 1, "image_calls": 1, **fallback,
        }
        assert counts[prefix + "estimated_microusd"] == counts[prefix + "image_call_microusd"]
    assert counts["comment:claude-sonnet-5-5:estimated_microusd"] == 4910
    assert counts["comment:claude-sonnet-5:estimated_microusd"] == 4920


@pytest.mark.asyncio
async def test_unbilled_rejection_and_missing_ttl_are_distinct(monkeypatch):
    counts = Counter()
    monkeypatch.setattr(ai_budget, "_sink", SimpleNamespace(pipeline=lambda **_: _Batch(counts)))
    refusal = BadRequestError("unavailable", response=httpx.Response(
        400, request=httpx.Request("POST", "https://example.invalid")), body={})
    client = _client(monkeypatch, refusal, _reply(cache_split=False))
    await client.complete(system=["rules"], messages=[], tools=[])

    assert counts["comment:claude-sonnet-5-5:failed_attempts"] == 1
    assert counts["comment:claude-sonnet-5-5:calls"] == 0
    assert counts["comment:claude-sonnet-5:fallback_bad_request"] == 1
    assert counts["comment:claude-sonnet-5:write_unknown_ttl"] == 900
    assert counts["comment:claude-sonnet-5:write_5m"] == 0
    assert counts["comment:claude-sonnet-5:rules_write_calls"] == 0


@pytest.mark.asyncio
async def test_redis_failure_preserves_provider_result_and_error(monkeypatch):
    def pipeline(**kwargs):
        raise ConnectionError("Redis unavailable")

    monkeypatch.setattr(ai_budget, "_sink", SimpleNamespace(pipeline=pipeline))
    client = _client(monkeypatch, _reply(), TimeoutError("provider timeout"))
    assert (await client.complete(system="classify", messages=[], tools=[])).text == "A verified reply"
    with pytest.raises(TimeoutError, match="provider timeout"):
        await client.complete(system="classify", messages=[], tools=[])


@pytest.mark.asyncio
async def test_cache_variant_tracks_exact_prefix_without_storing_private_text(monkeypatch):
    counts = Counter()
    monkeypatch.setattr(ai_budget, "_sink", SimpleNamespace(pipeline=lambda **_: _Batch(counts)))
    client = _client(monkeypatch, _reply(), _reply(), _reply())
    dimensions = ("facebook", "comment", "KES", "known")
    for tail, tools in (("customer-a", []), ("customer-b", []),
                        ("customer-a", [{"name": "catalogue"}])):
        await client.complete(system=llm.AgentSystemBlocks(["private directive", tail], dimensions),
                              messages=[], tools=tools)
    variants = {k: v for k, v in counts.items() if k.startswith("variant:") and k.endswith(":calls")}
    assert sorted(variants.values()) == [1, 2]
    assert all(":facebook:comment:kes:known:" in name for name in variants)
    assert not any(part in name for name in counts for part in ("customer-", "private directive", "catalogue"))

"""Offline proof that the writer's compact catalogue path keeps the evidence.

No external model, catalogue service, message delivery or database is used.
"""
import asyncio
import copy
import json
import types

import pytest

from app.agent import runtime
from app.agent.llm import FakeLLM, LLMResponse, ToolCall
from app.agent.tools import ToolContext
from app.core.config import settings


def _catalogue_result():
    variants = [
        {"label": f"Cassock — size {size}", "options": {"Size": str(size)},
         "sku": f"FIC-CAS-{size}", "variant_id": size, "price": 100 + size}
        for size in range(30, 51)
    ]
    return {"count": 2, "currency": "USD", "results": [{
        "name": "Fictional Cassock", "sku": "FIC-CAS", "product_id": 101,
        "category": "Cassocks", "currency": "USD", "price": 130,
        "made_to_order": False, "availability": "available", "variants": variants,
        "price_range": {"from": 130, "to": 150},
        "ask_next": "Offer the appropriate size and ask only for the next open detail.",
    }, {"name": "Fictional Formal Cassock", "sku": "FIC-FORMAL", "product_id": 102,
         "category": "Cassocks", "currency": "USD", "price": 190,
         "made_to_order": True, "availability": "available"}]}


def _context(enabled):
    return ToolContext(db=None, redis=None, wa_id="fictional", currency="USD",
                       channel="messenger", compact_catalog=enabled)


def test_legacy_catalogue_tool_encoding_is_identical():
    out = _catalogue_result()
    call = ToolCall(id="first", name="search_catalog", input={"query": "cassock"})
    expected = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
    seen = {}
    assert runtime._model_tool_result(call, out, _context(False), seen) == expected
    assert runtime._model_tool_result(call, out, _context(False), seen) == expected
    assert not seen


def test_repeated_catalogue_result_references_first_full_evidence_only():
    out = _catalogue_result()
    snapshot = copy.deepcopy(out)
    seen = {}
    ctx = _context(True)
    query = {"query": "cassock"}
    initial = runtime._model_tool_result(ToolCall("first", "search_catalog", query), out, ctx, seen)
    repeated = runtime._model_tool_result(ToolCall("second", "search_catalog", query), out, ctx, seen)
    assert json.loads(repeated)["same_as_tool_use_id"] == "first"
    assert len(repeated) < len(initial)
    assert out == snapshot


@pytest.mark.parametrize("change", ["price", "variant_price", "variant_request", "quantity_request"])
def test_changed_evidence_or_query_never_references_stale_result(change):
    out = _catalogue_result()
    query = {"query": "cassock"}
    ctx = _context(True)
    seen = {}
    runtime._model_tool_result(ToolCall("first", "search_catalog", query), out, ctx, seen)
    revised = copy.deepcopy(out)
    revised_query = dict(query)
    if change == "price":
        revised["results"][0]["price"] = 128
    elif change == "variant_price":
        revised["results"][0]["variants"][-1]["price"] = 200
    elif change == "variant_request":
        revised_query["variant"] = "FIC-CAS-40"
    else:
        revised_query["query"] = "two cassocks"
    content = json.loads(runtime._model_tool_result(
        ToolCall("second", "search_catalog", revised_query), revised, ctx, seen))
    assert "same_as_tool_use_id" not in content
    assert content["count"] == 2


def test_non_catalogue_or_error_results_are_never_referenced():
    ctx = _context(True)
    remembered = {}
    for name, result in (("get_cart", {"items": [], "total": 0}),
                         ("search_catalog", {"count": 0, "results": [], "error": "unavailable"})):
        for call_id in ("first", "second"):
            call = ToolCall(call_id, name, {"query": "cassock"})
            assert json.loads(runtime._model_tool_result(call, result, ctx, remembered)) == result


class _Res:
    def scalar_one_or_none(self):
        return None

    def scalars(self):
        return types.SimpleNamespace(all=lambda: [], first=lambda: None)

    def first(self):
        return None

    def all(self):
        return []


class _DB:
    bind = None

    async def execute(self, *args, **kwargs):
        return _Res()

    async def get(self, *args, **kwargs):
        return None

    async def commit(self):
        pass

    async def flush(self):
        pass

    def add(self, row):
        pass


class _RecordingLLM(FakeLLM):
    def __init__(self):
        query = {"name": "search_catalog", "input": {"query": "cassock"}}
        super().__init__([{"tools": [query]}, {"tools": [query]},
                          {"text": "Which size would you like?"}])
        self.requests: list[dict] = []

    async def complete(self, *, system, messages, tools, **kwargs):
        self.requests.append(copy.deepcopy({"messages": messages, "tools": tools}))
        return await super().complete(system=system, messages=messages, tools=tools, **kwargs)


def test_candidate_runs_through_real_turn_and_keeps_complete_tool_log(monkeypatch):
    monkeypatch.setattr(settings, "catalog_compact_results", True)
    out = _catalogue_result()
    executions = []

    async def fake_tool(name, args, ctx):
        assert ctx.compact_catalog is True
        executions.append(name)
        return copy.deepcopy(out)

    async def no_hub(*args, **kwargs):
        return []

    monkeypatch.setattr(runtime, "run_tool", fake_tool)
    monkeypatch.setattr("app.core.hub_client.fetch_hub_catalog", no_hub)
    llm = _RecordingLLM()
    facts = {}
    reply = asyncio.run(runtime.run_turn(_DB(), None, "fictional-contact", "How much is a cassock?",
                                        llm, channel="messenger", external_id="fictional-contact",
                                        read_only=True, turn_facts=facts))
    assert reply == "Which size would you like?"
    assert executions == ["search_catalog", "search_catalog"]
    assert [entry["out"] for entry in facts["tools"]] == [out, out]
    requests = llm.requests
    result_blocks = [block for message in requests[-1]["messages"]
                     if isinstance(message.get("content"), list)
                     for block in message["content"] if block.get("type") == "tool_result"]
    assert len(result_blocks) == 2
    first, second = result_blocks
    assert len(first["content"]) < len(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    assert json.loads(second["content"])["same_as_tool_use_id"] == first["tool_use_id"]
    assert requests[0]["tools"] == requests[1]["tools"] == requests[2]["tools"]
    assert [x["name"] for x in runtime.TOOLS] == [x["name"] for x in requests[0]["tools"]]


def test_integrated_defaults_reach_selected_models_and_compact_tools(monkeypatch):
    """Exercise both default routes at the actual writer/client boundary, offline."""
    from app.core.config import Settings

    fields = Settings.model_fields
    for name in ("tier2_model", "tier2_model_light", "tier2_model_routing",
                 "tier2_sonnet_56_effort", "catalog_compact_results",
                 "tier2_state_sensitive_routing"):
        monkeypatch.setattr(settings, name, fields[name].default)
    out = _catalogue_result()
    provider_requests = []

    class Provider:
        def __init__(self, **kwargs):
            self.messages = self
            self.calls = 0

        async def create(self, **kwargs):
            provider_requests.append(copy.deepcopy(kwargs))
            self.calls += 1
            if kwargs["model"] == "claude-sonnet-5-6" and self.calls == 1:
                content = [{"type": "thinking", "thinking": "", "signature": "fixture"},
                           {"type": "tool_use", "id": "catalogue-1", "name": "search_catalog",
                            "input": {"query": "cassock"}}]
                stop = "tool_use"
            else:
                content = [{"type": "text", "text": "Which size would you like?"
                            if kwargs["model"] == "claude-sonnet-5-6" else "Hello!"}]
                stop = "end_turn"
            return types.SimpleNamespace(content=content, stop_reason=stop, usage=types.SimpleNamespace(
                input_tokens=100, output_tokens=30, cache_read_input_tokens=0, cache_creation_input_tokens=0))

    async def fake_tool(name, args, ctx):
        assert ctx.compact_catalog
        return copy.deepcopy(out)

    async def noop(*args, **kwargs):
        return None

    async def no_hub(*args, **kwargs):
        return []

    monkeypatch.setattr("anthropic.AsyncAnthropic", Provider)
    monkeypatch.setattr(runtime, "run_tool", fake_tool)
    monkeypatch.setattr("app.core.hub_client.fetch_hub_catalog", no_hub)
    monkeypatch.setattr("app.services.ai_budget.meter", noop)
    monkeypatch.setattr("app.services.cache_gaps.record", noop)

    async def simulate():
        facts = {}
        text = "How much is a cassock?"
        main = runtime.build_llm(model=runtime.route_model(text), purpose="messenger")
        reply = await runtime.run_turn(_DB(), None, "fictional-main", text, main,
                                       channel="messenger", external_id="fictional-main",
                                       read_only=True, turn_facts=facts)
        routine = runtime.build_llm(model=runtime.route_model("Hello"), purpose="messenger")
        hello = await runtime.run_turn(_DB(), None, "fictional-light", "Hello", routine,
                                       channel="messenger", external_id="fictional-light", read_only=True)
        return reply, hello, facts

    reply, hello, facts = asyncio.run(simulate())
    assert (reply, hello) == ("Which size would you like?", "Hello!")
    assert [r["model"] for r in provider_requests] == ["claude-sonnet-5-6", "claude-sonnet-5-6",
                                                       "claude-haiku-5-5"]
    assert [r["output_config"]["effort"] for r in provider_requests] == ["high", "high", "low"]
    messages = provider_requests[1]["messages"]
    blocks = [b for m in messages if isinstance(m.get("content"), list) for b in m["content"]]
    assert any(b.get("signature") == "fixture" for b in blocks)
    result = next(json.loads(b["content"]) for b in blocks if b.get("type") == "tool_result")
    assert "variant_summary" in result["results"][0]
    assert facts["tools"][0]["out"] == out


def test_context_window_limit_retry_does_not_send_partial_price():
    class _Limited(FakeLLM):
        async def complete(self, **kwargs):
            return LLMResponse(assistant_content=[], text="I can help with your order. USD 120",
                               stop_reason="model_context_window_exceeded")

    reply = asyncio.run(runtime._reply_in_words(_Limited([]), "test", [], []))
    assert reply == ""


def test_context_limit_does_not_execute_a_partial_tool_call(monkeypatch):
    calls = []

    class _Limited(FakeLLM):
        async def complete(self, **kwargs):
            return LLMResponse(assistant_content=[], text="I will charge",
                               tool_calls=[ToolCall("incomplete", "create_order", {})],
                               stop_reason="model_context_window_exceeded")

    async def fake_tool(*args, **kwargs):
        calls.append(args)
        return {"ok": True}

    async def no_hub(*args, **kwargs):
        return []

    monkeypatch.setattr(runtime, "run_tool", fake_tool)
    monkeypatch.setattr("app.core.hub_client.fetch_hub_catalog", no_hub)
    reply = asyncio.run(runtime.run_turn(_DB(), None, "fictional-contact", "Make an order",
                                        _Limited([]), channel="messenger",
                                        external_id="fictional-contact", read_only=True))
    assert not calls
    assert "I will charge" not in reply


@pytest.mark.parametrize("message,previous,active,expected", [
    ("sawa", "Would you like me to prepare the quotation?", False, True),
    ("OK", "Which finish would you like?", False, True),
    ("ok", "Your question is answered.", True, True),
    ("sawa", "We are located in Nairobi.", False, False),
    ("thanks", "Would you like me to prepare the quotation?", True, False),
    ("🙏", "Which size do you want?", True, False),
    ("Hello", "Should we create an invoice?", True, False),
    ("ok I need two", "Would you like me to prepare the quotation?", True, False),
])
def test_state_sensitive_ack_routing_uses_commercial_context(message, previous, active, expected):
    items = [{"role": "assistant", "content": previous}, {"role": "user", "content": message}]
    assert runtime._needs_full_ack_reasoning(message, items, active_order=active) is expected


@pytest.mark.parametrize("budget,enabled,cart_open,expected_upgrade", [
    ("ok", True, True, True),
    ("ok", True, False, False),
    ("ok", False, True, False),
    ("economy", True, True, False),
])
def test_candidate_ack_route_runs_on_real_turn_and_respects_budget(monkeypatch, budget, enabled,
                                                                 cart_open, expected_upgrade):
    from app.services import ai_budget
    from app.agent import cart, tools

    monkeypatch.setattr(settings, "tier2_state_sensitive_routing", enabled)
    monkeypatch.setattr(settings, "catalog_compact_results", False)
    upgrades = []

    async def guard(*args, **kwargs):
        return budget

    async def fake_cart(*args, **kwargs):
        return {"items": [{"name": "Fictional tray"}]} if cart_open else {"items": []}

    async def display(*args, **kwargs):
        return [], 0

    async def no_hub(*args, **kwargs):
        return []

    async def gate(reply, **kwargs):
        return reply, [], "pass"

    def build(*, model, purpose):
        upgrades.append((model, purpose))
        return FakeLLM([{"text": "Main model response."}])

    monkeypatch.setattr(ai_budget, "guard_turn", guard)
    monkeypatch.setattr(cart, "get_cart", fake_cart)
    monkeypatch.setattr(tools, "_cart_display", display)
    monkeypatch.setattr(runtime, "build_llm", build)
    monkeypatch.setattr(runtime, "_gate_turn_reply", gate)
    monkeypatch.setattr("app.core.hub_client.fetch_hub_catalog", no_hub)
    llm = FakeLLM([{"text": "Light model response."}])
    llm._model = settings.tier2_model_light
    llm.purpose = "messenger"
    reply = asyncio.run(runtime.run_turn(_DB(), None, "fictional-contact", "sawa", llm,
                                        channel="messenger", external_id="fictional-contact"))
    assert reply == ("Main model response." if expected_upgrade else "Light model response.")
    assert upgrades == ([(settings.tier2_model, "messenger")] if expected_upgrade else [])

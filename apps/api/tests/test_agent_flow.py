"""End-to-end Tier 2 agent loop with fakes (no DB, no network).

Drives runtime.run_turn through a full sell→confirm→order turn using FakeLLM for
the model and a stubbed tool runner, asserting the loop threads tool results back
to the model and closes on the order. Requires Python 3.11 (SQLAlchemy models).
"""
import asyncio
import types

import app.agent.runtime as runtime
from app.agent.llm import FakeLLM


class _Res:
    def __init__(self, one=None, many=None):
        self._one, self._many = one, many or []

    def scalar_one_or_none(self):
        return self._one

    def scalars(self):
        return types.SimpleNamespace(all=lambda: self._many)


class _FakeDB:
    """Returns queued results for each execute() in call order."""
    def __init__(self, results):
        self._results, self._i = list(results), 0

    async def execute(self, *a, **k):
        r = self._results[self._i]
        self._i += 1
        return r


def test_full_order_turn(monkeypatch):
    calls = []

    async def fake_run_tool(name, args, ctx):
        calls.append((name, args))
        return {
            "search_catalog": {"count": 1, "currency": "KES", "results": [{"name": "Cassock", "price": 12000, "currency": "KES", "made_to_order": True}]},
            "update_cart": {"ok": True, "items": [{"name": "Cassock", "qty": 3}], "total": 36000, "currency": "KES"},
            "create_order": {"ok": True, "order_number": "ORD-250707-ABCD", "total": 36000,
                              "currency": "KES", "payment_url": "https://hub.example/pay/tok123",
                              "made_to_order_items": ["Cassock"]},
        }[name]

    monkeypatch.setattr(runtime, "run_tool", fake_run_tool)

    llm = FakeLLM([
        {"tools": [{"name": "search_catalog", "input": {"query": "cassock"}}]},
        {"tools": [{"name": "update_cart", "input": {"action": "add", "product": "Cassock", "quantity": 3}}]},
        {"text": "Added 3 cassocks (KES 36,000). Shall I place the order?"},
        {"tools": [{"name": "create_order", "input": {}}]},
        {"text": "Done! Order ORD-250707-ABCD, KES 36,000. Pay here: https://hub.example/pay/tok123"},
    ])

    user = types.SimpleNamespace(name="Moses")
    # run_turn queries per turn: User, standing-orders AppSetting,
    # learned-rules AppSetting, house-voice AppSetting (all none),
    # then Message history.
    db1 = _FakeDB([_Res(one=user), _Res(one=None), _Res(one=None), _Res(one=None), _Res(many=[])])

    async def go():
        r1 = await runtime.run_turn(db1, None, "254700000001", "I want 3 white cassocks", llm)
        assert "place the order" in r1        # first turn ends by asking to confirm
        db2 = _FakeDB([_Res(one=user), _Res(one=None), _Res(one=None), _Res(one=None), _Res(many=[])])
        r2 = await runtime.run_turn(db2, None, "254700000001", "yes, confirm", llm)
        return r1, r2

    r1, r2 = asyncio.run(go())

    names = [c[0] for c in calls]
    assert names == ["search_catalog", "update_cart", "create_order"]
    assert "ORD-250707-ABCD" in r2 and "hub.example/pay/tok123" in r2


def test_readonly_tool_set_never_mutates_or_sends():
    """Draft mode must never offer a tool that creates an order, edits the cart,
    or sends a message to the customer."""
    from app.agent.runtime import _READONLY_TOOL_NAMES
    for bad in ("create_order", "update_cart", "send_product_cards", "capture_customer",
                "capture_contact", "handoff_to_human", "pause_conversation",
                "set_lead_source", "add_tags", "whatsapp_checkout_link", "share_catalog"):
        assert bad not in _READONLY_TOOL_NAMES
    assert "search_catalog" in _READONLY_TOOL_NAMES


def test_run_turn_read_only_offers_only_readonly_tools():
    from app.agent.runtime import _READONLY_TOOL_NAMES
    seen = {}

    class _RecLLM:
        async def complete(self, *, system, messages, tools, **kw):
            seen["tools"] = [t["name"] for t in tools]
            return types.SimpleNamespace(text="Here's a suggested reply.",
                                         tool_calls=[], assistant_content=[], usage={})

    user = types.SimpleNamespace(name="Moses")
    db = _FakeDB([_Res(one=user), _Res(one=None), _Res(one=None), _Res(one=None), _Res(many=[])])
    out = asyncio.run(runtime.run_turn(db, None, "254700000001", "how much is a mitre?",
                                       _RecLLM(), read_only=True))
    assert out == "Here's a suggested reply."
    # Shown: the SAME list every call is shown (2026-12-06 — tools render
    # before the rules, so a list of its own gave the draft its own copy of the
    # whole cached rules block). What a draft may RUN is the look-only tools,
    # refused at the call otherwise: tests/test_one_tool_list.py and
    # test_a_draft_can_only_run_its_look_only_tools below.
    from app.core.config import settings as _s
    assert seen["tools"] == [t["name"] for t in runtime.TOOLS if _s.tier2_memory or t["name"] != "remember"]
    assert _READONLY_TOOL_NAMES <= set(seen["tools"])


def test_a_draft_can_only_run_its_look_only_tools():
    from app.agent.tools import ToolContext, run_tool
    ctx = ToolContext(db=None, redis=None, wa_id="254700000001",
                      read_only=True, allowed_tools=frozenset(runtime._READONLY_TOOL_NAMES))
    out = asyncio.run(run_tool("capture_customer", {"name": "Moses"}, ctx))
    assert "not available" in out["error"]
    out = asyncio.run(run_tool("create_order", {}, ctx))
    assert "not available" in out["error"]

def test_final_reply_holds_an_unverified_payment_recipient(monkeypatch):
    from unittest.mock import AsyncMock

    hold = AsyncMock(return_value=True)
    monkeypatch.setattr(runtime, "_flag_held_reply", hold)
    llm = FakeLLM([{"text": "Please pay by M-Pesa to 0785490805."}])
    db = _FakeDB([_Res(one=types.SimpleNamespace(name="Buyer")),
                  _Res(), _Res(), _Res(), _Res(), _Res()])

    reply = asyncio.run(runtime.run_turn(db, None, "254700000001", "How can I pay?", llm))

    assert "will confirm the payment details here" in reply
    assert "0785490805" not in reply
    hold.assert_awaited_once()

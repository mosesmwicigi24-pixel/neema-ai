"""ONE TOOL LIST FOR EVERY CALL (cost audit, 2026-12-06).

Tools render before the rules in a request, and a prompt cache matches from the
first token: each channel's own tool list gave it its own copy of the whole
rules block — five lists, five entries — and the look-only list (follow-ups,
drafts, unclaimed answers) was found cold on nine calls in twelve. Every call
is now shown the same list. What a channel or a mode may RUN is enforced at
the call, and the model is told which tools are off."""
import asyncio
import types

import pytest

import app.main  # noqa: F401
import app.agent.runtime as runtime
from app.agent import prompt as P
from app.agent.tools import ToolContext, run_tool
from app.core.config import settings


class _Res:
    def __init__(self, one=None, many=None):
        self._one, self._many = one, many or []

    def scalar_one_or_none(self):
        return self._one

    def scalars(self):
        return types.SimpleNamespace(all=lambda: self._many, first=lambda: None)

    def first(self):
        return None

    def all(self):
        return []


class _DB:
    bind = None

    async def execute(self, *a, **k):
        return _Res()

    async def get(self, *a, **k):
        return None

    def add(self, *a, **k):
        pass

    async def flush(self):
        pass

    async def commit(self):
        pass


class _Rec:
    """Records each request; may first ask for a tool, then answers in words."""
    last_model = "x"

    def __init__(self, try_tool: str | None = None):
        self.calls: list[dict] = []
        self._try = try_tool

    async def complete(self, *, system, messages, tools, **kw):
        import copy
        self.calls.append({"system": list(system), "messages": copy.deepcopy(messages),
                           "tools": [t["name"] for t in tools]})
        if self._try and len(self.calls) == 1:
            call = types.SimpleNamespace(id="t1", name=self._try, input={})
            return types.SimpleNamespace(
                text="", tool_calls=[call], usage={}, stop_reason="tool_use",
                assistant_content=[{"type": "tool_use", "id": "t1", "name": self._try, "input": {}}])
        return types.SimpleNamespace(text="Karibu!", tool_calls=[], assistant_content=[], usage={},
                                     stop_reason="end_turn")


@pytest.fixture
def no_hub(monkeypatch):
    async def none(*a, **k):
        return []
    monkeypatch.setattr("app.core.hub_client.fetch_hub_catalog", none)


def _turn(llm, **kw):
    async def go():
        try:
            await runtime.run_turn(_DB(), None, kw.pop("key", "254700000001"),
                                   kw.pop("text", "Can you help me choose the right cassock?"), llm, **kw)
        except Exception:
            pass                                   # only the requests it built matter here
    asyncio.run(go())
    return llm.calls


SHOWN = [t["name"] for t in runtime.TOOLS if settings.tier2_memory or t["name"] != "remember"]

CALLS = {
    "whatsapp": {},
    "messenger": dict(key="psid-1", channel="messenger", external_id="psid-1"),
    "public comment": dict(key="psid-2", channel="facebook", external_id="psid-2", public_comment=True),
    "web": dict(key="web-1", channel="web", external_id="web-1"),
    "draft (look-only)": dict(read_only=True),
    "scribe": dict(scribe_only=True),
    "look-up": dict(lookup_only=True),
}


def test_every_channel_and_mode_is_shown_the_same_tools_and_the_same_first_block(no_hub):
    firsts, lists = set(), set()
    for name, kw in CALLS.items():
        calls = _turn(_Rec(), **dict(kw))
        assert calls, name
        firsts.add(calls[0]["system"][0])
        lists.add(tuple(calls[0]["tools"]))
    assert lists == {tuple(SHOWN)}                     # one tool list…
    assert firsts == {P.shared_rules()}                # …and one rules block: one cache entry


def test_only_eligible_price_questions_use_a_narrow_shared_tool_menu(no_hub, monkeypatch):
    monkeypatch.setattr(settings, "tier2_intent_lanes", True)
    from app.agent import cart
    from app.services import promotions
    from unittest.mock import AsyncMock
    monkeypatch.setattr(cart, "get_cart", AsyncMock(return_value={"items": []}))
    monkeypatch.setattr(promotions, "campaign_now", AsyncMock(return_value=None))
    narrow = {"search_catalog", "check_availability", "send_product_cards", "handoff_to_human"}
    for kw in ({}, CALLS["messenger"], dict(key="web_fictional", channel="whatsapp")):
        calls = _turn(_Rec(try_tool="create_order"), text="How much?", **kw)
        assert set(calls[0]["tools"]) == narrow and calls[0]["system"][0] == P.shared_rules()
        result = next(block for block in calls[1]["messages"][-1]["content"] if block.get("type") == "tool_result")
        assert "create_order is not available on this turn" in str(result["content"])
    for kw in (CALLS["public comment"], CALLS["draft (look-only)"], CALLS["scribe"], CALLS["look-up"]):
        assert _turn(_Rec(), text="How much?", **kw)[0]["tools"] == SHOWN


def test_the_channel_is_told_which_tools_are_off_and_a_call_to_one_is_refused(no_hub):
    for name, kw, off, on in (
            ("whatsapp", {}, {"whatsapp_checkout_link"}, {"create_order", "send_product_cards"}),
            ("public comment", CALLS["public comment"], {"share_catalog", "whatsapp_checkout_link",
                                                         "send_product_cards"}, {"search_catalog"}),
            ("messenger", CALLS["messenger"], set(SHOWN) - runtime._META_TOOL_NAMES, {"search_catalog"})):
        calls = _turn(_Rec(), **dict(kw))
        market = calls[0]["system"][1]
        if off:
            assert "TOOLS THAT DO NOT RUN ON THIS CHANNEL" in market, name
            said = market.split("TOOLS THAT DO NOT RUN ON THIS CHANNEL")[1]
            for t in off:
                assert t in said, (name, t)
            for t in on:
                assert t not in said.split("Do not call them")[0], (name, t)
    # a tool that is off is refused at the call, with nothing done
    llm = _Rec(try_tool="whatsapp_checkout_link")
    calls = _turn(llm)
    assert len(calls) >= 2
    last = calls[1]["messages"][-1]["content"]
    result = next(b for b in last if isinstance(b, dict) and b.get("type") == "tool_result")
    assert "whatsapp_checkout_link is not available on this turn" in str(result.get("content"))


def test_a_draft_is_shown_the_order_tools_and_cannot_run_one(no_hub):
    llm = _Rec(try_tool="create_order")
    calls = _turn(llm, read_only=True)
    assert "create_order" in calls[0]["tools"]
    note = str(calls[0]["messages"][-1]["content"])
    assert "Look-only turn: of your tools only" in note and "search_catalog" in note
    result = next(b for b in calls[1]["messages"][-1]["content"]
                  if isinstance(b, dict) and b.get("type") == "tool_result")
    assert "create_order is not available on this turn" in str(result.get("content"))
    # and at the gate itself, for each mode's allow-list
    for allowed, tool in ((runtime._READONLY_TOOL_NAMES, "update_cart"),
                          (runtime._SCRIBE_TOOL_NAMES, "create_order"),
                          (runtime._READONLY_TOOL_NAMES, "send_product_cards")):
        ctx = ToolContext(db=None, redis=None, wa_id="254700000001", allowed_tools=frozenset(allowed))
        out = asyncio.run(run_tool(tool, {}, ctx))
        assert "is not available on this turn" in out["error"]


def test_the_note_is_the_same_for_every_customer_on_a_channel():
    a = runtime.tools_off_note(["share_catalog", "whatsapp_checkout_link"])
    assert a == runtime.tools_off_note(["share_catalog", "whatsapp_checkout_link"])
    assert "share_catalog, whatsapp_checkout_link" in a and "refused" in a

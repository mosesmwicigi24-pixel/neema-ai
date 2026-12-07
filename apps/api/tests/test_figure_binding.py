"""A figure belongs to ITS item, in ITS currency.

Reproduced on main at d14fd432 with these synthetic rows (the outside audit's
finding, 2026-12-07): the deterministic rules accepted a golden tray at the
silver tray's price, and "KES 220" because 220 is a USD price; and a correct
draft could be replaced by a rewrite carrying the wrong price.

The expected answers come from the fixture rows below, not from the reviewer's
own helpers, so a mistake shared with the reviewer cannot make a test pass.
"""
import asyncio
import types

import pytest

import app.main  # noqa: F401
from app.agent import review as rv
from app.agent import runtime

SILVER = {"name": "Silver Communion Tray", "sku": "S1", "price": 18000, "price_usd": 180,
          "prices": {"KES": 18000, "USD": 180}}
GOLD = {"name": "Golden Communion Tray", "sku": "G1", "price": 22000, "price_usd": 220,
        "prices": {"KES": 22000, "USD": 220}}
# two variants of one row at the same price, and a row priced in rands as well
SHIRT = {"name": "Clergy Shirt", "sku": "CS", "price": 2500, "price_usd": 25,
         "prices": {"KES": 2500, "USD": 25, "ZAR": 385},
         "variants": [{"name": "Black", "price_kes": 2500, "price_usd": 25},
                      {"name": "White", "price_kes": 2500, "price_usd": 25}]}
ROWS = [SILVER, GOLD, SHIRT]
ASK = "How much is the golden communion tray?"


def _kinds(answer, comment=ASK, currency="USD", rows=ROWS, **kw):
    return [(f["kind"], f["hard"]) for f in
            rv.rule_findings(comment, answer, rows, set(), currency=currency, mode="dm", **kw)]


# ── the reproduced failures ──────────────────────────────────────────────────

def test_the_gold_tray_at_the_silver_trays_price_is_caught():
    assert _kinds("The Golden Communion Tray is $180.") == [("binding", True)]
    assert _kinds("The Golden Communion Tray is KES 18,000.", currency="KES") == [("binding", True)]
    f = rv.rule_findings(ASK, "The Golden Communion Tray is $180.", ROWS, set(), currency="USD")[0]
    assert "Silver Communion Tray" in f["text"] and "Golden Communion Tray" in f["text"]


def test_a_dollar_price_with_a_shilling_mark_is_caught():
    assert _kinds("The Golden Communion Tray is KES 220.", currency="KES") == [("binding", True)]
    assert _kinds("The Golden Communion Tray is KES 220.", currency="USD") == [("binding", True)]
    assert _kinds("The Golden Communion Tray is $22,000.") == [("binding", True)]


def test_two_items_with_their_prices_swapped_are_caught():
    swapped = "The Golden Communion Tray is $180 and the Silver Communion Tray is $220."
    assert ("binding", True) in _kinds(swapped)


# ── what must keep passing ───────────────────────────────────────────────────

@pytest.mark.parametrize("answer, currency", [
    ("The Golden Communion Tray is $220.", "USD"),
    ("The Golden Communion Tray is KES 22,000.", "KES"),
    ("The Golden Communion Tray is $220, or the Silver at $180 if you prefer.", "USD"),
    ("The Golden Communion Tray is $220 and the Silver Communion Tray is $180.", "USD"),
    ("The Silver Communion Tray is $180; the Golden Communion Tray is $220.", "USD"),
    ("Two of the Golden Communion Tray come to $440.", "USD"),
    ("The Golden Communion Tray is $220; a deposit of $110 starts it.", "USD"),
    ("The Golden Communion Tray and the Silver Communion Tray together are $400.", "USD"),
    ("The Clergy Shirt is $25 in black or white.", "USD"),               # same-price variants
    ("Karibu! Which finish would you like, gold or silver?", "USD"),     # no figure at all
])
def test_a_right_reply_is_not_caught(answer, currency):
    assert _kinds(answer, currency=currency) == [], answer


def test_the_customers_own_budget_is_not_a_price():
    """ "My budget is $180" does not make $180 the gold tray's price — but a
    reply may repeat their figure back as THEIR budget."""
    ask = "My budget is $180. How much is the golden communion tray?"
    assert _kinds("The Golden Communion Tray is $220, a little above your $180.", comment=ask) == []


def test_a_figure_a_tool_returned_is_left_to_the_tool():
    """An order total or a recorded offer comes from a tool, not from a row."""
    offer = [{"tool": "apply_offer", "input": {}, "out": {"offer_price": 180, "granted": True}}]
    said = "Your Golden Communion Tray comes to $180 with the offer applied."
    assert _kinds(said, tool_results=offer) == []
    # the same words with no recorded offer behind them are caught
    assert _kinds(said) == [("binding", True)]
    # and the catalogue search, which returns every row's price, explains nothing
    search = [{"tool": "search_catalog", "input": {}, "out": {"results": [
        {"name": "Silver Communion Tray", "price": 180}, {"name": "Golden Communion Tray", "price": 220}]}}]
    assert _kinds("The Golden Communion Tray is $180.", tool_results=search) == [("binding", True)]


def test_a_price_said_earlier_for_another_item_explains_nothing():
    chat = [{"role": "user", "content": "and the silver one?"},
            {"role": "assistant", "content": "The Silver Communion Tray is $180."}]
    assert _kinds("The Golden Communion Tray is $180.", transcript=chat) == [("binding", True)]
    assert _kinds("The Golden Communion Tray is $220.", transcript=chat) == []


def test_the_customers_budget_does_not_become_the_price():
    ask = "My budget is $180. How much is the golden communion tray?"
    assert _kinds("The Golden Communion Tray is $180.", comment=ask) == [("binding", True)]


def test_a_figure_from_nowhere_is_still_the_older_finding():
    assert _kinds("The Golden Communion Tray is $199.") == [("figure", True)]


# ── a correct draft is never replaced by a rewrite with the wrong price ──────

def test_a_bad_rewrite_does_not_replace_a_correct_draft(monkeypatch):
    """The reviewer model objects to a correct draft (a soft finding); the
    rewrite comes back with the silver tray's price on the gold tray. The
    rules now hold the rewrite, and the correct original is what is sent."""
    async def reviewer(*a, **kw):
        return {"ok": False, "issues": ['3: "..." — did not say where we are']}

    async def facts(*a, **kw):
        return []

    class _LLM:
        async def complete(self, *, system, messages, tools, **kw):
            return types.SimpleNamespace(text="The Golden Communion Tray is $180.", usage={})
    monkeypatch.setattr(rv, "reviewer_verdict", reviewer)
    monkeypatch.setattr(runtime, "_facts_for_ask", facts)
    ctx = types.SimpleNamespace(seen_products=[SILVER, GOLD])
    original = "The Golden Communion Tray is $220."
    reply, held, outcome = asyncio.run(runtime._gate_turn_reply(
        original, user_text=ASK, transcript=[{"role": "user", "content": ASK}], tool_log=[],
        ctx=ctx, currency="USD", channel="whatsapp", public_comment=False, llm=_LLM(),
        sys_blocks=["RULES", "MARKET", "CUSTOMER"], redis=None, db=None, key="k"))
    assert reply == original and outcome == "soft" and held == []

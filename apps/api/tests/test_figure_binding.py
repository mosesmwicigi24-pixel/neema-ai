"""An amount is checked against what the reply SAYS it is.

Reproduced on main at d14fd432 (outside audit, 2026-12-07): the deterministic
rules accepted a golden tray at the silver tray's price, "KES 220" because 220
is a USD price, "USD 180 for the Golden Communion Tray" and "USD 440 each" for
two trays; and a correct draft could be replaced by a rewrite carrying the
wrong price.

The rows are the hub's own (tests/fixtures/catalog_snapshot_2026_10_05.json)
and every expected figure below is read from that file — never through the
reviewer's helpers — so a mistake shared with the reviewer cannot make a test
pass.
"""
import asyncio
import json
import pathlib
import types

import pytest

import app.main  # noqa: F401
from app.agent import review as rv
from app.agent import runtime

_HUB = {r["name"]: r for r in json.loads(
    (pathlib.Path(__file__).parent / "fixtures" / "catalog_snapshot_2026_10_05.json").read_text())}
GOLD, SILVER = _HUB["Golden Communion Tray"], _HUB["Silver Communion Tray"]
STACK, PENDANT, STOLE2 = _HUB["Double Stacked Silver Tray Set"], _HUB["Pendant"], _HUB["Double sided stole"]
ROWS = [SILVER, GOLD, STACK, PENDANT, STOLE2]
ASK = "How much is the golden communion tray?"


def test_the_expected_prices_are_the_hubs_own():
    """What the cases below rest on, read straight from the hub's file."""
    assert (GOLD["prices"]["USD"], GOLD["prices"]["KES"]) == (220.0, 22000.0)
    assert (SILVER["prices"]["USD"], SILVER["prices"]["KES"]) == (180.0, 18000.0)
    assert STACK["prices"]["USD"] == 360.0 and PENDANT["prices"]["USD"] == 30.0 and STOLE2["prices"]["USD"] == 40.0
    # each row's dollar price agrees with its shilling price at the house rate (KES 100 = $1),
    # so the dollar figure is the one Neema is shown (owner, 2 Oct: the KES price is the truth)
    for r in (GOLD, SILVER, STACK, PENDANT, STOLE2):
        assert r["prices"]["USD"] * 100 == r["prices"]["KES"], r["name"]
    # the coincidences the valid-total cases rely on
    assert 6 * PENDANT["prices"]["USD"] == SILVER["prices"]["USD"]             # six pendants = the silver tray
    assert SILVER["prices"]["USD"] + STOLE2["prices"]["USD"] == GOLD["prices"]["USD"]   # silver + stole = gold
    assert STACK["prices"]["USD"] / 2 == SILVER["prices"]["USD"]               # half the set = the silver tray


def _kinds(answer, comment=ASK, currency="USD", rows=ROWS, **kw):
    return [(f["kind"], f["hard"]) for f in
            rv.rule_findings(comment, answer, rows, set(), currency=currency, mode="dm", **kw)]


CAUGHT = [("binding", True)]


# ── the reproduced failures ──────────────────────────────────────────────────

def test_the_gold_tray_at_the_silver_trays_price_is_caught():
    assert _kinds("The Golden Communion Tray is $180.") == CAUGHT
    assert _kinds("The Golden Communion Tray is KES 18,000.", currency="KES") == CAUGHT
    f = rv.rule_findings(ASK, "The Golden Communion Tray is $180.", ROWS, set(), currency="USD")[0]
    assert "Silver Communion Tray" in f["text"] and "Golden Communion Tray" in f["text"]


def test_a_dollar_price_with_a_shilling_mark_is_caught():
    assert _kinds("The Golden Communion Tray is KES 220.", currency="KES") == CAUGHT
    assert _kinds("The Golden Communion Tray is KES 220.", currency="USD") == CAUGHT
    assert _kinds("The Golden Communion Tray is $22,000.") == CAUGHT


def test_two_items_with_their_prices_swapped_are_caught():
    assert CAUGHT[0] in _kinds("The Golden Communion Tray is $180 and the Silver Communion Tray is $220.")


def test_the_amount_written_before_the_items_name_is_caught():
    """Passed before this change: the amount comes first."""
    assert _kinds("USD 180 for the Golden Communion Tray.") == CAUGHT
    assert _kinds("It's $180 for the Golden Communion Tray, ready this week.") == CAUGHT
    assert _kinds("USD 220 for the Golden Communion Tray.") == []


def test_a_total_called_a_price_each_is_caught():
    """Passed before this change: 440 is two trays, never one."""
    two = "How much for two golden communion trays?"
    assert _kinds("The Golden Communion Tray is USD 440 each.", comment=two) == CAUGHT
    assert _kinds("They are USD 440 each.", comment=two) == CAUGHT
    assert _kinds("The Golden Communion Tray is USD 220 each, USD 440 for the two.", comment=two) == []
    assert _kinds("Two of the Golden Communion Tray come to USD 440.", comment=two) == []


# ── what must keep passing ───────────────────────────────────────────────────

@pytest.mark.parametrize("answer, currency", [
    ("The Golden Communion Tray is $220.", "USD"),
    ("The Golden Communion Tray is KES 22,000.", "KES"),
    ("The Golden Communion Tray is $220, or the Silver at $180 if you prefer.", "USD"),
    ("The Golden Communion Tray is $220 and the Silver Communion Tray is $180.", "USD"),
    ("The Silver Communion Tray is $180; the Golden Communion Tray is $220.", "USD"),
    ("The Golden Communion Tray and the Silver Communion Tray together are $400.", "USD"),
    ("The Pendant is $30 on its own.", "USD"),
    ("Karibu! Which finish would you like, gold or silver?", "USD"),     # no figure at all
])
def test_a_right_reply_is_not_caught(answer, currency):
    assert _kinds(answer, currency=currency) == [], answer


# ── 1. a valid total is never blocked by a coincidental catalogue number ─────

@pytest.mark.parametrize("answer, comment", [
    # six pendants at $30 = $180, which happens to be the silver tray's price
    ("Six of the Pendant come to $180.", "price for six pendants?"),
    ("For 6 of the Pendant the total is $180.", "price for 6 pendants?"),
    # silver tray + double sided stole = $220, which happens to be the gold tray's price
    ("The Silver Communion Tray and a Double sided stole together are $220.", "tray and a stole?"),
    ("The Silver Communion Tray with a Double sided stole is $220.", "tray and a stole?"),
    ("Your total is $220.", "tray and a stole?"),
    # half of the $360 set = $180, the silver tray's price
    ("The Double Stacked Silver Tray Set is $360; a deposit of $180 starts it.", "the double stacked set?"),
    ("The Double Stacked Silver Tray Set is $360. You can begin with half, $180.", "the double stacked set?"),
])
def test_a_valid_total_or_deposit_is_not_blocked_by_another_rows_price(answer, comment):
    assert _kinds(answer, comment=comment) == [], answer


# ── 2. a tool's amount supports only the matching claim, item and currency ───

def _cart(*lines, total, currency="USD"):
    return [{"tool": "get_cart", "input": {}, "out": {
        "items": [{"name": n, "qty": q, "unit_price": u} for n, q, u in lines],
        "total": total, "currency": currency}}]


def test_a_cart_line_supports_only_its_own_item():
    silver_in_cart = _cart(("Silver Communion Tray", 1, 180.0), total=180.0)
    assert _kinds("The Golden Communion Tray is $180.", tool_results=silver_in_cart) == CAUGHT
    both = _cart(("Silver Communion Tray", 1, 180.0), ("Golden Communion Tray", 1, 220.0), total=400.0)
    assert _kinds("The Golden Communion Tray is $180.", tool_results=both) == CAUGHT
    assert _kinds("The Golden Communion Tray is $220 and the Silver Communion Tray is $180.",
                  tool_results=both) == []


def test_an_order_total_supports_a_total_never_an_items_price():
    both = _cart(("Silver Communion Tray", 1, 180.0), ("Golden Communion Tray", 1, 220.0), total=400.0)
    assert _kinds("Your order total is $400.", tool_results=both) == []
    assert _kinds("The Golden Communion Tray is $400.", tool_results=both) == CAUGHT


def test_a_total_supports_only_its_own_currency():
    both = _cart(("Silver Communion Tray", 1, 180.0), ("Golden Communion Tray", 1, 220.0), total=400.0)
    assert _kinds("Your order total is KES 400.", tool_results=both, currency="KES") == CAUGHT
    kes = _cart(("Silver Communion Tray", 1, 18000.0), ("Golden Communion Tray", 1, 22000.0),
                total=40000.0, currency="KES")
    assert _kinds("Your order total is KES 40,000.", tool_results=kes, currency="KES") == []


def test_a_recorded_offer_supports_only_its_own_item():
    said = "The Golden Communion Tray is now $198 with the offer."
    gold_offer = [{"tool": "apply_offer", "input": {}, "out": {
        "product": "Golden Communion Tray", "list_price": 220.0, "offer_price": 198.0,
        "currency": "USD", "granted": True}}]
    assert _kinds(said, tool_results=gold_offer) == []
    # the same words with no offer recorded, or one that was not granted
    assert _kinds(said) != []
    not_granted = [{"tool": "apply_offer", "input": {}, "out": {
        "product": "Golden Communion Tray", "list_price": 220.0, "currency": "USD", "granted": False}}]
    assert _kinds(said, tool_results=not_granted) != []
    # an offer recorded for ANOTHER item does not carry over
    silver_offer = [{"tool": "apply_offer", "input": {}, "out": {
        "product": "Silver Communion Tray", "list_price": 180.0, "offer_price": 162.0,
        "currency": "USD", "granted": True}}]
    assert _kinds("The Golden Communion Tray is now $162 with the offer.", tool_results=silver_offer) != []
    # and the catalogue search, which returns every row's price, supports nothing
    search = [{"tool": "search_catalog", "input": {}, "out": {"results": [
        {"name": "Silver Communion Tray", "price": 180}, {"name": "Golden Communion Tray", "price": 220}]}}]
    assert _kinds("The Golden Communion Tray is $180.", tool_results=search) == CAUGHT


def test_a_price_said_earlier_supports_the_same_item_only():
    silver_said = [{"role": "user", "content": "and the silver one?"},
                   {"role": "assistant", "content": "The Silver Communion Tray is $180."}]
    assert _kinds("The Golden Communion Tray is $180.", transcript=silver_said) == CAUGHT
    assert _kinds("The Golden Communion Tray is $220.", transcript=silver_said) == []
    # a price a HUMAN colleague gave for this item is honoured (the history marks their lines)
    colleague = [{"role": "assistant", "content":
                  "[TEAM — a human colleague sent this]: For your parish the Golden Communion Tray is $200."}]
    assert _kinds("As agreed, the Golden Communion Tray is $200.", transcript=colleague) == []


# ── second review (7 Dec): the four failures reproduced on 57fc3d0e ─────────

TWO_GOLD = [{"tool": "get_cart", "input": {}, "out": {
    "items": [{"name": "Golden Communion Tray", "qty": 2, "unit_price": 220.0}],
    "total": 440.0, "currency": "USD"}}]
ONE_GOLD = [{"tool": "get_cart", "input": {}, "out": {
    "items": [{"name": "Golden Communion Tray", "qty": 1, "unit_price": 220.0}],
    "total": 220.0, "currency": "USD"}}]
ONE_SILVER = [{"tool": "get_cart", "input": {}, "out": {
    "items": [{"name": "Silver Communion Tray", "qty": 1, "unit_price": 180.0}],
    "total": 180.0, "currency": "USD"}}]
BOTH = [{"tool": "get_cart", "input": {}, "out": {
    "items": [{"name": "Silver Communion Tray", "qty": 1, "unit_price": 180.0},
              {"name": "Golden Communion Tray", "qty": 1, "unit_price": 220.0}],
    "total": 400.0, "currency": "USD"}}]
TWO = "How much for two golden communion trays?"


def test_each_is_the_carts_unit_price_and_the_total_is_its_total():
    """A cart of two trays at USD 220 each used to allow "USD 440 each"."""
    assert _kinds("The Golden Communion Tray is USD 440 each.", comment=TWO, tool_results=TWO_GOLD) == CAUGHT
    assert _kinds("They are USD 440 each.", comment=TWO, tool_results=TWO_GOLD) == CAUGHT
    assert _kinds("The Golden Communion Tray is USD 220 each, USD 440 in total.",
                  comment=TWO, tool_results=TWO_GOLD) == []
    assert _kinds("The Golden Communion Tray is USD 220 each.", comment=TWO, tool_results=TWO_GOLD) == []
    assert _kinds("Your total is USD 440.", comment=TWO, tool_results=TWO_GOLD) == []
    # swapped: neither half stands
    swapped = rv.rule_findings(TWO, "The Golden Communion Tray is USD 440 each, USD 220 in total.",
                               ROWS, set(), currency="USD", tool_results=TWO_GOLD)
    texts = " | ".join(f["text"] for f in swapped)
    assert "440 each" in texts and "given as the total" in texts


RANDS = "How much is the golden communion tray in rands?"
RATE = {"ZAR": 16.43}                       # the verified rate the turn carries (services/fx)


def test_a_correct_conversion_passes_with_or_without_the_name_repeated():
    """USD 220 at 16.43 is R3,614.60. Repeating the item's name beside the
    rand figure used to hold a reply that main accepted."""
    assert round(GOLD["prices"]["USD"] * RATE["ZAR"], 2) == 3614.60
    assert "ZAR" not in GOLD["prices"]              # the hub snapshot does not price it in rands
    plain = "The Golden Communion Tray is $220, which is R3,614.60."
    named = "The Golden Communion Tray is $220. In rands the Golden Communion Tray is R3,614.60."
    assert _kinds(plain, comment=RANDS, fx=RATE) == []
    assert _kinds(named, comment=RANDS, fx=RATE) == []
    assert _kinds("In rands the Golden Communion Tray is R3,615.", comment=RANDS, fx=RATE) == []   # whole rand
    # an incorrect conversion is held either way
    assert _kinds("The Golden Communion Tray is $220, which is R3,000.", comment=RANDS, fx=RATE) != []
    wrong = _kinds("The Golden Communion Tray is $220. In rands the Golden Communion Tray is R3,000.",
                   comment=RANDS, fx=RATE)
    assert wrong and all(hard for _k, hard in wrong)
    # the silver tray's conversion on the gold tray
    assert _kinds("In rands the Golden Communion Tray is R2,957.40.", comment=RANDS, fx=RATE) == CAUGHT


def test_an_earlier_mistake_of_neemas_does_not_approve_itself():
    """History is continuity, not evidence."""
    old_mistake = [{"role": "user", "content": "how much is the golden tray?"},
                   {"role": "assistant", "content": "The Golden Communion Tray is USD 180."},
                   {"role": "user", "content": "What is the current price of the golden communion tray?"}]
    assert _kinds("The Golden Communion Tray is USD 180.", transcript=old_mistake) == CAUGHT
    assert _kinds("The Golden Communion Tray is USD 220.", transcript=old_mistake) == []


def test_a_recorded_offer_is_still_honoured_on_a_later_turn():
    """The grant is on record (promotions.granted_promise): 10% on the gold
    tray is USD 198, with no tool called this turn."""
    promise = {"name": "Advent offer", "percent": 10, "at": "2026-12-01", "product": "Golden Communion Tray"}
    earlier = [{"role": "assistant", "content": "With the Advent offer the Golden Communion Tray is USD 198."},
               {"role": "user", "content": "ok, is that still the price?"}]
    said = "Yes, the Golden Communion Tray is still USD 198 for you."
    assert round(GOLD["prices"]["USD"] * 0.9, 2) == 198.0
    assert _kinds(said, transcript=earlier, promise=promise) == []
    assert _kinds(said, transcript=earlier) != []                     # said before, never granted
    # the grant is 10%: any other figure is not it
    assert _kinds("Yes, the Golden Communion Tray is still USD 180 for you.",
                  transcript=earlier, promise=promise) == CAUGHT
    # a grant scoped to other goods does not cover the tray
    scoped = dict(promise, scope="products", covers=["SOME-OTHER-SKU"])
    assert _kinds(said, transcript=earlier, promise=scoped) != []


def test_a_total_said_of_an_item_is_that_items_in_the_cart():
    said = "Your total for the Golden Communion Tray is USD 180."
    assert _kinds(said, tool_results=ONE_SILVER) == CAUGHT            # the silver tray's cart total
    assert _kinds(said, tool_results=ONE_GOLD) == CAUGHT              # the cart says 220
    assert _kinds("Your total for the Golden Communion Tray is USD 220.", tool_results=ONE_GOLD) == []
    assert _kinds("Your total for the Golden Communion Tray is USD 440.", comment=TWO,
                  tool_results=TWO_GOLD) == []
    assert _kinds("Your total for the Golden Communion Tray is USD 220.", comment=TWO,
                  tool_results=TWO_GOLD) == CAUGHT                    # two are in the cart
    both = "Your total for the Silver Communion Tray and the Golden Communion Tray is USD 400."
    assert _kinds(both, tool_results=BOTH) == []
    assert _kinds("Your total for the Golden Communion Tray is USD 400.", tool_results=BOTH) == CAUGHT
    assert _kinds("Your total is USD 400.", tool_results=BOTH) == []
    # one line passed off as the whole
    assert _kinds("Your total is USD 180.", comment="what is my total?", tool_results=BOTH) == CAUGHT


# ── 3. the customer's budget is theirs, never the price ──────────────────────

def test_the_customers_budget_is_not_a_price_and_may_be_said_back():
    ask = "My budget is $180. How much is the golden communion tray?"
    assert _kinds("The Golden Communion Tray is $180.", comment=ask) == CAUGHT
    assert _kinds("The Golden Communion Tray is $220, a little above your $180.", comment=ask) == []
    open_ask = "My budget is $180. Which communion tray can I get?"
    assert _kinds("Within your $180 budget, the Silver Communion Tray is $180.", comment=open_ask) == []


def test_a_figure_from_nowhere_is_still_the_older_finding():
    assert _kinds("The Golden Communion Tray is $199.") == [("figure", True)]


# ── at the reply gate ────────────────────────────────────────────────────────

def _gate(monkeypatch, draft, rewrite, comment=ASK, tool_log=None, reviewer_ok=False,
          transcript=None, fx=None):
    async def reviewer(*a, **kw):
        return {"ok": True, "issues": []} if reviewer_ok else \
            {"ok": False, "issues": ['3: "..." — did not say where we are']}

    async def facts(*a, **kw):
        return []

    class _LLM:
        async def complete(self, *, system, messages, tools, **kw):
            return types.SimpleNamespace(text=rewrite, usage={})
    monkeypatch.setattr(rv, "reviewer_verdict", reviewer)
    monkeypatch.setattr(runtime, "_facts_for_ask", facts)
    ctx = types.SimpleNamespace(seen_products=list(ROWS))
    return asyncio.run(runtime._gate_turn_reply(
        draft, user_text=comment, transcript=transcript or [{"role": "user", "content": comment}],
        tool_log=list(tool_log or []), ctx=ctx, currency="USD", channel="whatsapp",
        public_comment=False, llm=_LLM(), sys_blocks=["RULES", "MARKET", "CUSTOMER"],
        redis=None, db=None, key="k", fx=fx))


def test_a_bad_rewrite_does_not_replace_a_correct_draft(monkeypatch):
    """The reviewer model objects to a correct draft (a soft finding); the
    rewrite comes back with the silver tray's price on the gold tray. The
    rules hold the rewrite, and the correct original is what is sent."""
    original = "The Golden Communion Tray is $220."
    reply, held, outcome = _gate(monkeypatch, original, "The Golden Communion Tray is $180.")
    assert reply == original and outcome == "soft" and held == []


@pytest.mark.parametrize("draft, comment", [
    ("USD 180 for the Golden Communion Tray.", ASK),
    ("The Golden Communion Tray is USD 440 each.", "How much for two golden communion trays?"),
    ("The Golden Communion Tray is KES 220.", ASK),
])
def test_a_wrong_draft_is_rewritten_and_the_right_rewrite_is_sent(monkeypatch, draft, comment):
    right = "The Golden Communion Tray is $220."
    reply, held, outcome = _gate(monkeypatch, draft, right, comment=comment, reviewer_ok=True)
    assert reply == right and outcome == "rewritten" and held == []


def test_a_wrong_draft_and_a_wrong_rewrite_are_both_held(monkeypatch):
    async def flag(*a, **kw):
        return None
    monkeypatch.setattr(runtime, "_flag_held_reply", flag)
    reply, held, outcome = _gate(monkeypatch, "USD 180 for the Golden Communion Tray.",
                                 "The Golden Communion Tray is USD 440 each.", reviewer_ok=True)
    assert outcome == "held" and "180" not in reply and "440" not in reply
    assert any("Golden Communion Tray" in h for h in held)


@pytest.mark.parametrize("draft, comment, tools", [
    ("Six of the Pendant come to $180.", "price for six pendants?", None),
    ("The Double Stacked Silver Tray Set is $360; a deposit of $180 starts it.", "the double stacked set?", None),
    ("The Golden Communion Tray is $220, a little above your $180.",
     "My budget is $180. How much is the golden communion tray?", None),
    ("Your order total is $400.", "what is my total?",
     [{"tool": "get_cart", "input": {}, "out": {"items": [
         {"name": "Silver Communion Tray", "qty": 1, "unit_price": 180.0},
         {"name": "Golden Communion Tray", "qty": 1, "unit_price": 220.0}],
         "total": 400.0, "currency": "USD"}}]),
])
def test_the_valid_total_deposit_and_budget_replies_pass_the_gate_untouched(monkeypatch, draft, comment, tools):
    reply, held, outcome = _gate(monkeypatch, draft, "SHOULD NOT BE USED", comment=comment,
                                 tool_log=tools, reviewer_ok=True)
    assert (reply, outcome, held) == (draft, "pass", [])


@pytest.mark.parametrize("draft, comment, tools, kw", [
    ("The Golden Communion Tray is USD 440 each.", TWO, TWO_GOLD, {}),
    ("Your total for the Golden Communion Tray is USD 180.", ASK, ONE_SILVER, {}),
    ("The Golden Communion Tray is USD 180.", "What is the current price of the golden communion tray?", None,
     {"transcript": [{"role": "user", "content": "how much is the golden tray?"},
                     {"role": "assistant", "content": "The Golden Communion Tray is USD 180."},
                     {"role": "user", "content": "What is the current price of the golden communion tray?"}]}),
])
def test_at_the_gate_the_second_reviews_failures_are_rewritten(monkeypatch, draft, comment, tools, kw):
    right = "The Golden Communion Tray is $220."
    reply, held, outcome = _gate(monkeypatch, draft, right, comment=comment, tool_log=tools,
                                 reviewer_ok=True, **kw)
    assert (reply, outcome, held) == (right, "rewritten", [])


@pytest.mark.parametrize("draft, comment, tools, fx", [
    ("The Golden Communion Tray is USD 220 each, USD 440 in total.", TWO, TWO_GOLD, None),
    ("The Golden Communion Tray is $220. In rands the Golden Communion Tray is R3,614.60.", RANDS, None, RATE),
    ("Your total for the Silver Communion Tray and the Golden Communion Tray is USD 400.", "my total?", BOTH, None),
])
def test_at_the_gate_the_right_replies_of_the_second_review_pass_untouched(monkeypatch, draft, comment, tools, fx):
    reply, held, outcome = _gate(monkeypatch, draft, "SHOULD NOT BE USED", comment=comment,
                                 tool_log=tools, reviewer_ok=True, fx=fx)
    assert (reply, outcome, held) == (draft, "pass", [])


@pytest.mark.parametrize("include_previous_quote", [True, False])
def test_at_the_gate_a_recorded_offer_is_read_from_the_record(monkeypatch, include_previous_quote):
    async def promise(redis, channel, key):
        return {"name": "Advent offer", "percent": 10, "at": "2026-12-01",
                "scope": "products", "covers": [GOLD["sku"]]}

    from app.services import promotions
    monkeypatch.setattr(promotions, "granted_promise", promise)
    said = "Yes, the Golden Communion Tray is still USD 198 for you."
    chat = [{"role": "user", "content": "ok, is that still the price?"}]
    if include_previous_quote:
        chat[:0] = [
            {"role": "user", "content": "any offer on the golden communion tray?"},
            {"role": "assistant", "content": "With the Advent offer the Golden Communion Tray is USD 198."},
        ]
    reply, held, outcome = _gate(monkeypatch, said, "SHOULD NOT BE USED", reviewer_ok=True,
                                 comment="ok, is that still the price?", transcript=chat)
    assert (reply, outcome, held) == (said, "pass", [])

    async def nothing(redis, channel, key):
        return None

    monkeypatch.setattr(promotions, "granted_promise", nothing)
    list_price = "The Golden Communion Tray is $220."
    reply, held, outcome = _gate(monkeypatch, said, list_price, reviewer_ok=True,
                                 comment="ok, is that still the price?", transcript=chat)
    assert (reply, outcome, held) == (list_price, "rewritten", [])


@pytest.mark.parametrize("draft", [
    "The Golden Communion Tray is KES 198.",
    "The Golden Communion Tray is USD 198. The Silver Communion Tray is also USD 198.",
])
def test_at_the_gate_a_recorded_offer_cannot_explain_another_amount_claim(monkeypatch, draft):
    async def promise(redis, channel, key):
        return {"name": "Advent offer", "percent": 10, "at": "2026-12-01",
                "scope": "products", "covers": [GOLD["sku"]]}

    from app.services import promotions
    monkeypatch.setattr(promotions, "granted_promise", promise)
    right = "The Golden Communion Tray is USD 198 for you."
    reply, held, outcome = _gate(monkeypatch, draft, right, reviewer_ok=True)
    assert (reply, outcome, held) == (right, "rewritten", [])


def test_at_the_gate_a_grant_for_another_item_does_not_support_a_quote(monkeypatch):
    async def promise(redis, channel, key):
        return {"name": "Advent offer", "percent": 10, "at": "2026-12-01",
                "scope": "products", "covers": [SILVER["sku"]]}

    from app.services import promotions
    monkeypatch.setattr(promotions, "granted_promise", promise)
    right = "The Golden Communion Tray is USD 220."
    reply, held, outcome = _gate(monkeypatch, "The Golden Communion Tray is USD 198.", right,
                                 reviewer_ok=True)
    assert (reply, outcome, held) == (right, "rewritten", [])


def test_at_the_gate_a_cart_line_for_another_item_does_not_carry_a_wrong_price(monkeypatch):
    silver_in_cart = [{"tool": "get_cart", "input": {}, "out": {
        "items": [{"name": "Silver Communion Tray", "qty": 1, "unit_price": 180.0}],
        "total": 180.0, "currency": "USD"}}]
    right = "The Golden Communion Tray is $220."
    reply, held, outcome = _gate(monkeypatch, "The Golden Communion Tray is $180.", right,
                                 tool_log=silver_in_cart, reviewer_ok=True)
    assert (reply, outcome, held) == (right, "rewritten", [])

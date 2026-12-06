"""ONE SHARED RULES BLOCK FOR EVERYONE (cost audit, 2026-12-06).

A prompt cache matches from the first token. The rules used to differ per
market from about their 700th token, and the channel's rules were appended to
them, so every channel-and-market pair needed its own ~30,000-token cache
entry — re-written from cold, at twice the input price, each time it had sat
for an hour. The rules are now two blocks: one that is byte-identical for
every call, and a short one for what differs."""
import asyncio
import itertools
import re

import app.main  # noqa: F401
from app.agent import llm as llm_mod
from app.agent import prompt as P
from app.agent import prompt_prices
from app.core.config import settings

CURRENCIES = ("KES", "USD", "ZMW")
COUNTRIES = ("", "KE", "UG", "ZM", "ZA", "US", "GB")
DIRECTIVES = ("", "Push copes this week.")
VOICES = ("", '- They asked: "How much?" — the team answered: "KES 2,500."')
OFFERS = ("", "Harvest Offer — 10% off until Friday")


def test_the_shared_rules_are_byte_identical_whatever_the_conversation():
    base = P.shared_rules()
    assert len(base) > 80_000 and "SELL LIKE A CONSULTANT" in base
    n = 0
    for ccy, iso, d, hv, offer in itertools.product(CURRENCIES, COUNTRIES, DIRECTIVES, VOICES, OFFERS):
        shared, market = P._render(country_iso=iso, currency=ccy, directives=d, house_voice=hv, offer=offer)
        assert shared == base, (ccy, iso, bool(d), bool(hv), bool(offer))
        assert market.startswith(P.MARKET_HEADER)
        n += 1
    assert n == 168
    # …and after the hub's example prices are filled in, which the agent does
    assert prompt_prices.fill(base, settings.usd_kes_rate) == prompt_prices.fill(P.shared_rules(), settings.usd_kes_rate)


def test_nothing_that_varies_is_left_in_the_shared_rules():
    base = P.shared_rules()
    for gone in ("FULFILMENT (Kenya)", "FULFILMENT (international)", "OUR NAIROBI SHOP",
                 "ONE HOME, WORLDWIDE REACH", "THE HOUSE VOICE — REAL ANSWERS", "STANDING ORDERS FROM THE TEAM",
                 "THE OFFER YOU ARE HOLDING —", "THE CHURCH YEAR", "OUR OFFICIAL PAYMENT CHANNELS",
                 "You ALREADY know their country", "You do NOT know where this customer is",
                 "Replying under a Facebook/Instagram comment"):
        assert gone not in base, gone
    assert not re.search(r"\{[a-z_]+\}", base)            # no placeholder left unfilled
    # each of them is pointed at, by the heading the market block uses
    for heading in ("WHERE\n  THEY ARE", "WHAT TO ASK ABOUT THEIR PLACE", "THEIR\n  MONEY", "under PAYMENT in",
                    "under FULFILMENT in", "under OUR LOCATION\nin", "THE THIRD RUNG"):
        assert heading in base, heading


def test_every_rule_that_moved_is_in_the_market_block_word_for_word():
    ke = P.market_block(country_iso="KE", currency="KES")
    for words in ("You ALREADY know their country from their phone number",
                  "their city/town only — never their country, the phone prefix already tells you",
                  "send the secure M-Pesa payment link it returns",
                  "THEY MAY PAY LITTLE BY LITTLE (owner's standing offer)",
                  "FULFILMENT (Kenya)", "mostly KES 350 within Kenya",
                  "Sonalux Building, 7th Floor, Room 18, along Moi Avenue",
                  "No offer is running today: there is no discount to give",
                  "OUR OFFICIAL PAYMENT CHANNELS"):
        assert words in ke, words
    assert "The one exception: if the customer explicitly asks" not in ke          # USD only, as before
    usd = P.market_block(country_iso="", currency="USD", offer=OFFERS[1], directives=DIRECTIVES[1],
                         house_voice=VOICES[1])
    for words in ("You do NOT know where this customer is", "ONE CURRENCY, NEVER TWO (owner rule, 2026-09-05)",
                  "asked ONCE, and only when the order is being settled",
                  "The one exception: if the customer explicitly asks for prices in",
                  "PAYMENT IS COMPLETED BEFORE DELIVERY — always",
                  "Western Union, MoneyGram or Mukuru", "FULFILMENT (international)",
                  "OUR LOCATION — ONE HOME, WORLDWIDE REACH",
                  "THE OFFER YOU ARE HOLDING (below), when it covers the item",
                  "THE OFFER YOU ARE HOLDING — Harvest Offer — 10% off until Friday",
                  "STANDING ORDERS FROM THE TEAM", "Push copes this week.",
                  "THE HOUSE VOICE — REAL ANSWERS FROM OUR TEAM", "THE CHURCH YEAR"):
        assert words in usd, words
    assert "Western Union or MoneyGram\n" in P.market_block(country_iso="US", currency="USD")
    # the one-text form other callers read is the two, in order
    assert P.build_system_prompt(country_iso="KE", currency="KES") == P.shared_rules() + "\n\n" + ke


def test_three_system_blocks_carry_two_long_lived_breakpoints_and_two_carry_one():
    three = llm_mod._cached_system(["RULES", "MARKET", "CUSTOMER"])
    assert [b.get("cache_control") for b in three] == [llm_mod._EPHEMERAL_1H, llm_mod._EPHEMERAL_1H, None]
    two = llm_mod._cached_system(["RULES", "CUSTOMER"])
    assert [b.get("cache_control") for b in two] == [llm_mod._EPHEMERAL_1H, None]
    # with the conversation's own two, never more than the four a request may hold
    msgs = llm_mod._cache_last_message([{"role": "user", "content": [
        {"type": "text", "text": "How much?"},
        {"type": "text", "text": llm_mod.TURN_NOTE_HEADER + " a note"}]}])
    marks = sum(1 for b in three if b.get("cache_control")) + sum(
        1 for m in msgs for b in m["content"] if isinstance(b, dict) and b.get("cache_control"))
    assert marks == 4


def test_the_agent_sends_the_same_first_block_on_every_channel_and_market(monkeypatch):
    """Through run_turn itself: WhatsApp from Kenya, Messenger from nowhere
    known, a public comment — one first block, three different second ones."""
    import types
    import app.agent.runtime as runtime
    seen: list = []

    class _Rec:
        last_model = "x"

        async def complete(self, *, system, messages, tools, **kw):
            seen.append(system)
            return types.SimpleNamespace(text="Karibu!", tool_calls=[], assistant_content=[], usage={},
                                         stop_reason="end_turn")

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

    # No hub in this test: the hub's example prices are filled into the rules
    # once a catalogue is in hand (agent/prompt_prices) — the same figures for
    # every customer, changing only when the hub changes one of them — and a
    # catalogue that arrived between two of these calls is what made the first
    # blocks differ on CI (the run reached the real hub and was rate-limited).
    async def no_hub(*a, **k):
        return []
    monkeypatch.setattr("app.core.hub_client.fetch_hub_catalog", no_hub)

    async def go(**kw):
        try:
            await runtime.run_turn(_DB(), None, kw.pop("key"), "How much?", _Rec(), **kw)
        except Exception:
            pass                                    # only the request it built matters here
    asyncio.run(go(key="254700000001"))
    asyncio.run(go(key="psid-1", channel="messenger", external_id="psid-1"))
    asyncio.run(go(key="psid-2", channel="facebook", external_id="psid-2", public_comment=True))
    assert len(seen) >= 3, len(seen)
    firsts = {s[0] for s in seen}
    assert len(firsts) == 1 and next(iter(firsts)) == P.shared_rules()
    seconds = [s[1] for s in seen]
    assert all(x.startswith(P.MARKET_HEADER) for x in seconds)
    assert any("FULFILMENT (Kenya)" in x for x in seconds) and any("FULFILMENT (international)" in x for x in seconds)
    assert any("Replying under a Facebook/Instagram comment" in x for x in seconds)

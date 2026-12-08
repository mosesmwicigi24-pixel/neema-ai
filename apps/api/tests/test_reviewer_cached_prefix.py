"""Cost, 2026-12-08 (owner: "Go ahead"). Since the reviewer was given the
market's standing facts it reads about four times as much on every reply, at
full price. The check list and those facts are the same words for every reply
in a market, so they go first as one block the API may keep and read back at
the cached price; what belongs to one reply follows.

Nothing the reviewer is told is removed, and no customer-facing word changes.
"""
import asyncio
import types

import app.main  # noqa: F401
from app.agent import review as rv
from app.agent.llm import AnthropicLLM
from app.core.config import settings

ROWS = [{"name": "Golden Communion Tray", "sku": "GOLD", "price": 22000, "description": "40 cups"}]
MARKET = ("FULFILMENT (international)\n- We ship worldwide from Nairobi with DHL; parcels "
          "typically arrive in 3-7 days.\nMAKING TIMES (made-to-order items): cassocks about 5 days")
NOTES_A = "1 USD = 129 KES today"
NOTES_B = "the link they shared shows a white cassock"


def _ask(monkeypatch, *, blocks=True, comment="how much is the tray?",
         answer="It is KES 22,000.", facts=MARKET, notes="", mode="dm", **kw):
    seen = {}

    class _LLM:
        accepts_cache_blocks = blocks

        async def complete(self, system, messages, tools=()):
            seen["system"], seen["content"] = system, messages[0]["content"]
            return types.SimpleNamespace(text="verdict=pass | issues=-")
    monkeypatch.setattr("app.agent.runtime.build_llm", lambda **k: _LLM())
    house = facts + (rv.TURN_NOTES_MARK + notes if notes else "")
    out = asyncio.run(rv.reviewer_verdict(comment, answer, ROWS, mode=mode,
                                          house_facts=house, **kw))
    return seen["content"], out


def _text(content):
    return content if isinstance(content, str) else "".join(b["text"] for b in content)


def test_the_standing_part_is_one_marked_block_and_the_reply_s_part_follows(monkeypatch):
    c, out = _ask(monkeypatch, notes=NOTES_A)
    assert out["ok"] is True
    assert isinstance(c, list) and len(c) == 2
    head, tail = c
    assert head["cache_control"] == {"type": "ephemeral", "ttl": "1h"}
    assert "cache_control" not in tail
    # the check list and the market's facts are in the kept block …
    for words in ("1. WRONG ITEM", "2. WRONG FIGURE", "11. PROMISE ONLY",
                  "WHAT THE COLLEAGUE WAS TOLD", "arrive in 3-7 days", "cassocks about 5 days"):
        assert words in head["text"]
    # … and nothing of this reply is
    for words in (NOTES_A, "Golden Communion Tray", "how much is the tray?", "KES 22,000"):
        assert words not in head["text"] and words in tail["text"]
    assert tail["text"].rstrip().endswith("Answer with the one line only.")


def test_two_replies_in_one_market_share_the_kept_block_byte_for_byte(monkeypatch):
    a, _ = _ask(monkeypatch, notes=NOTES_A)
    b, _ = _ask(monkeypatch, notes=NOTES_B, comment="do you deliver to Lusaka?",
                answer="Yes, we ship with DHL in 3-7 days.",
                transcript=[{"role": "user", "content": "hello"}])
    assert a[0] == b[0]
    assert a[1] != b[1]
    # no notes at all is the same market still
    c, _ = _ask(monkeypatch)
    assert c[0] == a[0]


def test_another_market_or_another_channel_is_another_block(monkeypatch):
    a, _ = _ask(monkeypatch)
    b, _ = _ask(monkeypatch, facts=MARKET.replace("DHL", "G4S"))
    c, _ = _ask(monkeypatch, mode="comment", post_product="Golden Communion Tray")
    assert a[0]["text"] != b[0]["text"] and a[0]["text"] != c[0]["text"]
    # a public comment keeps its shorter list and its post line, outside the block
    assert "4. CONTRADICTS" not in c[0]["text"]
    assert "The post is about: Golden Communion Tray" in c[1]["text"]


def test_the_reviewer_is_told_everything_it_was_told_before(monkeypatch):
    """Same words, another order: every line of the old prompt is in the new one."""
    kw = dict(notes=NOTES_A, transcript=[{"role": "user", "content": "I asked for gold"}],
              tool_results=[{"name": "view_cart", "result": {"total": 22000}}])
    new, _ = _ask(monkeypatch, **kw)
    monkeypatch.setattr(settings, "review_cache_prefix", False)
    old, _ = _ask(monkeypatch, **kw)
    assert isinstance(old, str)
    new = _text(new)
    for line in old.splitlines():
        line = line.strip()
        if line.startswith("THIS TURN'S NOTES:"):
            line = line.split(":", 1)[1].strip()
        assert line in new, line


def test_the_switch_off_sends_one_plain_prompt_in_the_old_order(monkeypatch):
    monkeypatch.setattr(settings, "review_cache_prefix", False)
    p, _ = _ask(monkeypatch, notes=NOTES_A, mode="comment", post_product="Golden Communion Tray")
    assert isinstance(p, str)
    assert (p.index("The post is about") < p.index("WHAT THE COLLEAGUE WAS TOLD")
            < p.index("THIS TURN'S NOTES: " + NOTES_A) < p.index("Hub rows the colleague looked up"))


def test_without_market_facts_there_is_nothing_to_keep(monkeypatch):
    p, _ = _ask(monkeypatch, facts="")
    assert isinstance(p, str) and "WHAT THE COLLEAGUE WAS TOLD" not in p
    monkeypatch.setattr(settings, "review_house_facts", False)
    p, _ = _ask(monkeypatch)
    assert isinstance(p, str) and "WHAT THE COLLEAGUE WAS TOLD" not in p


def test_a_client_that_takes_plain_text_gets_plain_text(monkeypatch):
    p, _ = _ask(monkeypatch, blocks=False, notes=NOTES_A)
    assert isinstance(p, str) and NOTES_A in p and "arrive in 3-7 days" in p


def test_the_real_client_says_it_takes_marked_blocks_and_passes_them_through(monkeypatch):
    assert AnthropicLLM.accepts_cache_blocks is True
    sent = {}

    class _Messages:
        async def create(self, **kw):
            sent.update(kw)
            usage = types.SimpleNamespace(input_tokens=10, output_tokens=5,
                                          cache_read_input_tokens=3000,
                                          cache_creation_input_tokens=0, cache_creation=None)
            return types.SimpleNamespace(content=[types.SimpleNamespace(type="text", text="verdict=pass | issues=-")],
                                         usage=usage, stop_reason="end_turn", model=kw["model"])
    llm = AnthropicLLM(api_key="x", model=settings.review_model_main, cache=False, purpose="reviewer")
    llm._client = types.SimpleNamespace(messages=_Messages())
    blocks = [{"type": "text", "text": "standing", "cache_control": {"type": "ephemeral", "ttl": "1h"}},
              {"type": "text", "text": "this reply"}]
    r = asyncio.run(llm.complete(system="s", messages=[{"role": "user", "content": blocks}], tools=[]))
    assert sent["messages"][0]["content"] == blocks      # untouched: one marker, ours
    assert sent["system"] == "s"
    assert "verdict=pass" in r.text

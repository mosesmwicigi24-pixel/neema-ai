"""Owner, 2026-12-07: "Let's think wide and far on reviewers part. Let's have
better solutions" → "build ideas 1, 2 and 5".

1. The reviewer is given what the writer was told (this market's facts and the
   turn's notes), so a true statement from them is not failed as invented.
2. The reviewer names the check by its number and quotes the words at fault.
5. The one rewrite is read by the rules only, not by the reviewer model again.
"""
import asyncio
import types

import app.main  # noqa: F401
from app.agent import review as rv
from app.agent import runtime
from app.core.config import settings

ROWS = [{"name": "Cassock Set", "sku": "CS-1", "price": 19500,
         "description": "A full set. " + "x" * 150 + " Comes with the cincture and the cape."}]


def _ask(monkeypatch, says="verdict=pass | issues=-", **kw):
    captured = {}

    class _LLM:
        async def complete(self, system, messages, tools=()):
            captured["prompt"] = messages[0]["content"]
            return types.SimpleNamespace(text=says)
    monkeypatch.setattr("app.agent.runtime.build_llm", lambda **k: _LLM())
    out = asyncio.run(rv.reviewer_verdict("how long does delivery take?",
                                          "We ship with DHL; parcels arrive in 3-7 days.",
                                          ROWS, mode="dm", **kw))
    return captured["prompt"], out


# ── 1. the same facts as the writer ──────────────────────────────────────────

def test_the_reviewer_is_shown_what_the_writer_was_told(monkeypatch):
    facts = ("FULFILMENT (international)\n- We ship worldwide from Nairobi with DHL; parcels "
             "typically arrive in 3-7 days.\nMAKING TIMES (made-to-order items): cassocks about 5 days")
    p, _ = _ask(monkeypatch, house_facts=facts)
    assert "WHAT THE COLLEAGUE WAS TOLD" in p and "arrive in 3-7 days" in p
    assert "cassocks about 5 days" in p
    assert "never fail it as invented, unsupported or a wrong figure" in p
    assert "not rules for you to enforce" in p
    # before the rows, so the rows and the draft still close the prompt
    assert p.index("WHAT THE COLLEAGUE WAS TOLD") < p.index("Hub rows the colleague looked up")


def test_without_facts_or_with_the_switch_off_the_prompt_is_as_it_was(monkeypatch):
    p, _ = _ask(monkeypatch)
    assert "WHAT THE COLLEAGUE WAS TOLD" not in p
    monkeypatch.setattr(settings, "review_house_facts", False)
    p, _ = _ask(monkeypatch, house_facts="We ship with DHL.")
    assert "WHAT THE COLLEAGUE WAS TOLD" not in p


def test_the_facts_are_bounded_and_a_set_s_contents_are_no_longer_cut_off(monkeypatch):
    p, _ = _ask(monkeypatch, house_facts="F" * 50000)
    assert p.count("F" * 100) and "F" * (rv.HOUSE_FACTS_CHARS + 1) not in p
    assert "Comes with the cincture and the cape" in rv.rows_text(ROWS, "KES")


def test_the_gate_hands_over_the_market_block_the_making_times_and_the_turn_s_notes(monkeypatch):
    seen = {}

    async def _review(*a, **kw):
        seen.update(kw)
        return {"ok": True, "issues": [], "hard": [], "soft": [], "by": "reviewer", "kinds": []}
    monkeypatch.setattr(rv, "review_reply", _review)
    monkeypatch.setattr(settings, "production_lead_time", "cassocks about 5 days")
    ctx = types.SimpleNamespace(seen_products=[])
    asyncio.run(runtime._gate_turn_reply(
        "We ship with DHL.", user_text="do you deliver?", transcript=[], tool_log=[], ctx=ctx,
        currency="USD", channel="whatsapp", public_comment=False, llm=object(),
        sys_blocks=["THE 27,000-TOKEN RULES", "THIS MARKET: we ship worldwide with DHL", "THIS CUSTOMER"],
        redis=None, db=None, key="k", extra_known="(OUR RATE: KES 6.5 = 1 ZAR)"))
    hf = seen["house_facts"]
    assert "THIS MARKET: we ship worldwide with DHL" in hf
    assert "MAKING TIMES (made-to-order items): cassocks about 5 days" in hf
    assert "KES 6.5 = 1 ZAR" in hf
    assert "27,000-TOKEN RULES" not in hf and "THIS CUSTOMER" not in hf      # not the whole rules
    # a caller with one plain block of rules has no market block to hand over
    seen.clear()
    asyncio.run(runtime._gate_turn_reply(
        "Karibu.", user_text="habari", transcript=[], tool_log=[], ctx=ctx, currency="KES",
        channel="whatsapp", public_comment=False, llm=object(), sys_blocks="RULES",
        redis=None, db=None, key="k"))
    assert seen["house_facts"] == ""


# ── 2. the check by its number, the words at fault quoted ────────────────────

def test_the_reviewer_is_asked_for_the_number_and_the_words_at_fault(monkeypatch):
    p, out = _ask(monkeypatch, says='verdict=fail | issues=5: "it was shipped yesterday" — no tool '
                                      'result says so; 2: "KES 900" — not the hub price')
    assert "the NUMBER of the check it fails" in p and "exact words of the draft" in p
    assert out["ok"] is False and len(out["issues"]) == 2
    assert rv.reviewer_reasons(out["issues"]) == ["invented", "invented_status", "wrong_figure"]


def test_the_number_decides_the_reason_and_words_are_the_fallback():
    # the words alone would have said "invented" ("not supported"); the number says custom
    assert rv.reviewer_reasons(['9: "Pentecostals wear red" — not supported by any row']) == ["unsupported_custom"]
    assert rv.reviewer_reasons(["3. where we are was not answered"]) == ["unanswered"]
    assert rv.reviewer_reasons(["#11 — promises to check a price already in the rows"]) == ["promise_only"]
    assert rv.reviewer_reasons(["check 1: gives silver, they asked gold"]) == ["wrong_item"]
    # no number, or one that is not a check: read from the words as before
    assert rv.reviewer_reasons(["WRONG ITEM — they asked gold, it gives silver"]) == ["wrong_item"]
    assert rv.reviewer_reasons(['12: "x" — something else']) == ["other"]
    assert rv.reviewer_reasons(["2 cassocks were priced wrongly: wrong figure"]) == ["wrong_figure"]


# ── 5. the rewrite is read by the rules, not by the reviewer model again ─────

def _gate(monkeypatch, second_pass: bool):
    monkeypatch.setattr(settings, "review_second_pass", second_pass)
    model_flags = []

    async def _review(*a, **kw):
        model_flags.append(kw["model_review"])
        first = len(model_flags) == 1
        return {"ok": not first, "issues": ["x"] if first else [], "hard": [],
                "soft": ["x"] if first else [], "by": "reviewer", "kinds": []}

    async def _facts(*a, **kw):
        return []

    class _LLM:
        async def complete(self, *, system, messages, tools, **kw):
            return types.SimpleNamespace(text="The cassock is $120.", usage={})
    monkeypatch.setattr(rv, "review_reply", _review)
    monkeypatch.setattr(runtime, "_facts_for_ask", _facts)
    ctx = types.SimpleNamespace(seen_products=[{"name": "Cassock", "price": 120}])
    out = asyncio.run(runtime._gate_turn_reply(
        "The cassock is 120.", user_text="how much is the cassock?", transcript=[], tool_log=[],
        ctx=ctx, currency="USD", channel="whatsapp", public_comment=False, llm=_LLM(),
        sys_blocks=["RULES", "MARKET", "CUSTOMER"], redis=None, db=None, key="k"))
    return out, model_flags


def test_the_rewrite_is_read_by_the_rules_only(monkeypatch):
    (reply, held, outcome), flags = _gate(monkeypatch, second_pass=False)
    assert outcome == "rewritten" and reply == "The cassock is $120." and held == []
    assert flags == [True, False]            # the draft: rules + reviewer; the rewrite: rules


def test_the_second_reading_can_be_switched_back_on(monkeypatch):
    _, flags = _gate(monkeypatch, second_pass=True)
    assert flags == [True, True]


def test_a_hard_finding_in_the_rewrite_is_still_caught_by_the_rules():
    """Dropping the model's second reading drops no safety: what can HOLD a
    reply is the rules' hard findings, and the rewrite still gets those."""
    import inspect
    src = inspect.getsource(runtime._gate_turn_reply)
    assert "v2 = await _verdict(second, model=bool(settings.review_second_pass))" in src
    assert 'if second and v2 is not None and not v2["hard"]' in src
    # in review_reply the rules run whatever model_review says
    body = inspect.getsource(rv.review_reply)
    assert body.index("findings = rule_findings(") < body.index("if model_review:")

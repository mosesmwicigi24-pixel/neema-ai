"""THE FIGURES BEHIND A COST DECISION, MEASURED (2026-12-06). The meter keeps
tokens by model and the 1-hour cache writes apart; the cache-gap tally says
what each cold rules block wrote and how many different rules blocks a day
used; fallback retries and photo-bearing calls are counted; and the read-only
route returns three days of it — counts and sums only."""
import asyncio
import types
from datetime import datetime, timedelta, timezone

import app.main  # noqa: F401
from app.agent import llm as llm_mod
from app.routers import ops_read
from app.services import ai_budget, cache_gaps


class _R:
    def __init__(self):
        self.kv, self.h, self.s = {}, {}, {}

    async def get(self, k):
        return self.kv.get(k)

    async def set(self, k, v, ex=None, nx=None):
        self.kv[k] = v
        return True

    async def incrbyfloat(self, k, v):
        self.kv[k] = float(self.kv.get(k, 0)) + float(v)
        return self.kv[k]

    async def expire(self, k, ttl):
        return True

    async def hincrbyfloat(self, k, f, v):
        self.h.setdefault(k, {})[f] = float(self.h.get(k, {}).get(f, 0)) + float(v)

    async def hincrby(self, k, f, n):
        self.h.setdefault(k, {})[f] = int(self.h.get(k, {}).get(f, 0)) + int(n)

    async def hgetall(self, k):
        return dict(self.h.get(k, {}))

    async def sadd(self, k, *v):
        self.s.setdefault(k, set()).update(v)

    async def smembers(self, k):
        return set(self.s.get(k, set()))


def _run(coro):
    return asyncio.run(coro)


USAGE = {"input_tokens": 100, "cache_read_tokens": 30000, "cache_write_tokens": 33000,
         "cache_write_1h_tokens": 32000, "output_tokens": 200}


def test_the_meter_keeps_tokens_by_model_and_the_one_hour_writes_apart():
    r = _R()
    _run(ai_budget.meter("claude-sonnet-5-5", USAGE, "whatsapp", redis=r))
    _run(ai_budget.meter("claude-haiku-5-5", {"input_tokens": 50, "output_tokens": 5}, "state", redis=r))
    b = _run(ai_budget.read_breakdown(r))
    wa = b["by_purpose"]["whatsapp"]
    assert (wa["calls"], wa["in"], wa["cached"], wa["written"], wa["written_1h"], wa["out"]) == \
        (1, 100, 30000, 33000, 32000, 200)
    m = b["by_model"]["claude-sonnet-5-5"]
    assert (m["calls"], m["cached"], m["written"], m["written_1h"], m["out"]) == (1, 30000, 33000, 32000, 200)
    assert b["by_model"]["claude-haiku-5-5"]["in"] == 50 and b["by_model"]["claude-haiku-5-5"]["written_1h"] == 0
    assert b["by_purpose"]["state"]["calls"] == 1
    # the dollars are unchanged by the extra fields: 100 fresh + 30,000 read +
    # 1,000 written at 5 minutes + 32,000 at one hour + 200 out, at the table's rates
    from app.core.ai_pricing import estimate_cost_usd
    assert abs(wa["usd"] - round(estimate_cost_usd(
        "claude-sonnet-5-5", 63100, 200, cached_tokens=30000, cache_write_tokens=33000,
        cache_write_1h_tokens=32000), 4)) < 1e-4


def test_another_day_is_read_by_its_date():
    r = _R()
    _run(ai_budget.meter("claude-sonnet-5-5", USAGE, "whatsapp", redis=r))
    yesterday = datetime.now(timezone.utc) - timedelta(days=1)
    assert _run(ai_budget.read_breakdown(r, yesterday))["by_purpose"] == {}
    assert _run(ai_budget.read_breakdown(r, datetime.now(timezone.utc)))["by_purpose"]["whatsapp"]["calls"] == 1
    assert _run(ai_budget.spent_today(r, yesterday)) == 0.0 and _run(ai_budget.spent_today(r)) > 0


def test_events_are_counted_by_purpose():
    r = _R()
    _run(ai_budget.count("fallback", "whatsapp", redis=r))
    _run(ai_budget.count("photos_sent", "messenger", 3, redis=r))
    _run(ai_budget.count("photos_sent", "messenger", 0, redis=r))          # nothing to count
    assert _run(ai_budget.read_events(r)) == {"fallback": {"whatsapp": 1}, "photos_sent": {"messenger": 3}}
    assert _run(ai_budget.read_events(None)) == {}


def test_a_request_s_pictures_are_counted_wherever_they_sit():
    msgs = [{"role": "user", "content": "hello"},
            {"role": "user", "content": [{"type": "image", "source": {}}, {"type": "text", "text": "this"}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t",
                                          "content": [{"type": "image", "source": {}},
                                                      {"type": "text", "text": "x"}]}]}]
    assert llm_mod._image_blocks(msgs) == 2 and llm_mod._image_blocks([]) == 0


def test_a_cold_rules_block_records_what_it_wrote_and_each_variant_is_counted():
    r = _R()
    tools = [{"name": "t"}]
    msgs = [{"role": "user", "content": "How much?"}]
    t0 = 1_800_000_000.0

    def call(purpose, rules, at, w1h=0):
        _run(cache_gaps.record(purpose, [rules, "tail"], msgs, tools,
                               {"cache_write_tokens": w1h, "cache_write_1h_tokens": w1h},
                               redis=r, now=at))
    call("whatsapp", "RULES KES", t0, 32000)            # new: written cold
    call("whatsapp", "RULES KES", t0 + 60)              # read
    call("whatsapp", "RULES USD", t0 + 90, 32500)       # another variant: written cold
    call("comment", "RULES USD + COMMENTS", t0 + 120, 37000)
    call("whatsapp", "RULES KES", t0 + 2 * 3600, 32000)  # over an hour later: written again
    gaps = _run(cache_gaps.read_gaps(r, now=t0))
    wa = gaps["rules"]["whatsapp"]
    assert wa["new"] == {"calls": 2, "w1h": 64500} and wa["over_1h"] == {"calls": 1, "w1h": 32000}
    assert wa["under_5m"] == {"calls": 1, "w1h": 0}
    assert _run(cache_gaps.read_variants(r, now=t0)) == {
        "distinct": 3, "by_purpose": {"comment": 1, "whatsapp": 2}}
    # the conversation clock is still sampled after the extra figures
    assert sum(b["calls"] for b in gaps["conversation"]["whatsapp"].values()) == 4


def test_a_store_without_sets_still_takes_the_gap_sample():
    class Old(_R):
        sadd = None
    r = Old()
    _run(cache_gaps.record("whatsapp", ["RULES", "tail"], [{"role": "user", "content": "hi"}], [],
                           {"cache_write_1h_tokens": 10}, redis=r, now=1_800_000_000.0))
    g = _run(cache_gaps.read_gaps(r, now=1_800_000_000.0))
    assert g["rules"]["whatsapp"]["new"]["calls"] == 1 and g["conversation"]["whatsapp"]["new"]["calls"] == 1


def test_the_read_only_route_returns_three_days_of_counts_and_nothing_else():
    r = _R()
    for _ in range(2):
        _run(ai_budget.meter("claude-sonnet-5-5", USAGE, "whatsapp", redis=r))
    _run(ai_budget.meter("claude-sonnet-5", {"input_tokens": 1500, "output_tokens": 100}, "reviewer", redis=r))
    _run(ai_budget.meter("claude-sonnet-5-5", {"cache_read_tokens": 50000, "output_tokens": 300}, "rewrite", redis=r))
    _run(ai_budget.count("fallback", "whatsapp", redis=r))
    import time
    _run(cache_gaps.record("whatsapp", ["RULES", "tail"], [{"role": "user", "content": "hi"}], [],
                           {"cache_write_tokens": 32000, "cache_write_1h_tokens": 32000}, redis=r, now=time.time()))
    from app.agent import review
    _run(review.record_verdict(r, "rewritten", "whatsapp", kinds=["figure"], model="claude-sonnet-5-5"))
    req = types.SimpleNamespace(app=types.SimpleNamespace(state=types.SimpleNamespace(redis=r)))
    got = _run(ops_read.spend(req, days=3, _=None))
    assert [d["complete"] for d in got["days"]] == [False, True, True]
    today, yesterday = got["days"][0], got["days"][1]
    assert yesterday["usd"] == 0.0 and yesterday["by_purpose"] == {} and yesterday["reviewed_replies"] == 0
    assert today["by_purpose"]["whatsapp"]["calls"] == 2 and today["by_purpose"]["whatsapp"]["usd_per_call"] > 0
    assert today["by_model"]["claude-sonnet-5"]["in"] == 1500
    assert today["cold_rules_writes"] == {"calls": 1, "tokens_written_1h": 32000,
                                          "by_purpose": {"whatsapp": {"calls": 1, "tokens_written_1h": 32000}}}
    assert today["rules_variants"]["distinct"] == 1
    assert today["events"] == {"fallback": {"whatsapp": 1}}
    assert today["reviewed_replies"] == 1 and today["review"]["findings"] == {"figure": 1}
    assert today["review_by_channel"] == {"rewritten:whatsapp": 1}
    assert today["model_calls_per_reviewed_reply"] == {"agent": 2.0, "reviewer": 1.0, "rewrite": 1.0}
    # aggregates only: no field that could carry a person or their words
    import json
    blob = json.dumps(got)
    assert not any(w in blob for w in ("wa_id", "contact", "text", "name\"", "phone"))


def test_a_rejection_is_tallied_by_the_check_the_reviewer_named():
    """Three first drafts in four were rewritten and the tally said only
    "reviewer": which of its checks is it?"""
    from app.agent import review
    assert review.reviewer_reasons(["WRONG ITEM — they asked gold, it gives silver"]) == ["wrong_item"]
    assert review.reviewer_reasons(["wrong figure: $45 is not the hub price", "unanswered: where we are"]) == \
        ["wrong_figure", "unanswered"]
    assert review.reviewer_reasons(["It re-asks the colour they already gave"]) == ["contradicts"]
    assert review.reviewer_reasons(["the reply is in English but they wrote in Swahili"]) == ["wrong_language"]
    assert review.reviewer_reasons(["promise only — the price is already in the rows"]) == ["promise_only"]
    assert review.reviewer_reasons(["mentions our hub and a lookup"]) == ["internal_talk"]
    assert review.reviewer_reasons(["something the reviewer put in its own words"]) == ["other"]
    assert review.reviewer_reasons([]) == [] and review.reviewer_reasons(None) == []
    # it reaches the day's tally beside the plain "reviewer" count
    r = _R()
    _run(review.record_verdict(r, "rewritten", "whatsapp",
                               kinds=["reviewer", "reviewer-wrong_figure"], model="claude-sonnet-5-5"))
    assert review.verdict_view(_run(review.read_verdicts(r)))["findings"] == {
        "reviewer": 1, "reviewer-wrong_figure": 1}


def test_an_invented_finding_also_says_what_was_called_invented():
    """Owner, 2026-12-07: "check why invented is the top reviewer reason" —
    the one word could not say which kind."""
    from app.agent import review
    cases = {
        "INVENTED — says it has shipped, no tool result supports it": "invented_status",
        "invented availability: nothing says it is in stock": "invented_stock",
        "unsupported claim: delivery in 3 days is not in any row": "invented_delivery",
        "not supported: M-Pesa till number appears in no tool result": "invented_payment",
        "invented exchange rate for rands": "invented_rate",
        "unsupported claim that the set comes with a stole": "invented_contents",
        "invented fabric — no row names the material": "invented_attribute",
        "unsupported claim about a branch in Lusaka": "invented_place",
        "fabricated: claims to see the photo": "invented_photo",
        "invented — a colleague will call them today": "invented_person",
        "invented": "invented_unnamed",
    }
    for issue, sub in cases.items():
        assert review.reviewer_reasons([issue]) == ["invented", sub], issue
    # the plain count is unchanged, and other checks gain nothing
    assert review.reviewer_reasons(["wrong figure: $45 is not the hub price"]) == ["wrong_figure"]
    assert review.reviewer_reasons(["invented stock", "invented stock again"]) == ["invented", "invented_stock"]

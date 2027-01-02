"""The checker after the audit of 2026-11-05 (Mama Beth's chat): the three
things that passed and should not have, and the rewrite that made replies
longer.

  "shall I search for the price in our hub to confirm it for you?"  → INTERNAL TALK
  "Let me confirm the Bible with our team and get back to you."     → PROMISE ONLY
  "For Pentecost, the lady Reverend wears violet (purple)."         → UNSUPPORTED CUSTOM (model rule)
  the rewrite's "keep … the closing question"                        → gone
"""
import app.main  # noqa: F401 — registers models
from app.agent import review as rv

ROWS = [{"name": "Incense Burner / Thurible", "price": 15000, "price_usd": 150, "currency": "KES"}]


def test_naming_the_hub_or_a_hold_is_internal_talk():
    for line in ("Which colour would you like — and shall I search for the price in our hub to confirm it for you?",
                 "Shall I hold the Bishop's set while you decide on the lady Reverend's colour?",
                 "Let me check our system for that.",
                 "I'll reserve it for you until Friday."):
        assert rv.internal_talk(line), line
    for line in ("The incense burner is KES 15,000. How many do you need?",
                 "Yes, the rod is included in the KES 60,500.",
                 "Our shop is at Sonalux Building, Moi Avenue."):
        assert rv.internal_talk(line) is None, line


def test_a_promise_in_place_of_an_answer_in_hand_is_flagged():
    assert rv.promise_only("Let me confirm the Bible with our team and get back to you right away.", ROWS)
    assert rv.promise_only("Ngoja nihakikishe na timu.", ROWS)
    # the answer given → not a promise-only reply
    assert rv.promise_only("The thurible is KES 15,000 — let me confirm the delivery day with the team.", ROWS) is None
    # nothing priced in hand → not this finding (the item rule / reviewer reads it)
    assert rv.promise_only("Let me confirm that with our team.", []) is None
    assert rv.promise_only("Let me confirm that with our team.", [{"name": "x", "price": 0}]) is None


def test_the_rules_carry_the_two_new_kinds():
    out = rv.rule_findings("How much is the incense burner?",
                           "Let me check our hub and get back to you.", ROWS,
                           tool_results=[{"tool": "search_catalog", "out": {"results": ROWS}}])
    kinds = {f["kind"] for f in out}
    assert {"internal", "promise"} <= kinds
    assert all(not f["hard"] for f in out if f["kind"] in ("internal", "promise"))
    clean = rv.rule_findings("How much is the incense burner?",
                             "The Incense Burner is KES 15,000. How many do you need?", ROWS,
                             tool_results=[{"tool": "search_catalog", "out": {"results": ROWS}}])
    assert not [f for f in clean if f["kind"] in ("internal", "promise")]


def test_the_reviewer_reads_sixteen_turns_of_four_hundred():
    t = [{"role": "user", "content": f"turn {i} " + "x" * 500} for i in range(30)]
    text = rv.conversation_text(t)
    assert text.count("\n") + 1 == rv.REVIEW_TURNS == 16
    assert all(len(line) <= len("Customer: ") + rv.REVIEW_TURN_CHARS for line in text.splitlines())
    assert "turn 14" in text and "turn 13" not in text


def test_the_reviewer_is_asked_the_three_new_questions(monkeypatch):
    import asyncio
    captured = {}

    class _LLM:
        async def complete(self, system, messages, tools=()):
            captured["prompt"] = messages[0]["content"]
            import types
            return types.SimpleNamespace(text="verdict=pass | issues=-")
    monkeypatch.setattr("app.agent.runtime.build_llm", lambda **k: _LLM())
    asyncio.run(rv.reviewer_verdict("Plz assist for pentacost churches",
                                    "For Pentecost, the lady Reverend wears violet.", ROWS, mode="dm"))
    p = captured["prompt"]
    assert "9. UNSUPPORTED CUSTOM" in p and "'wears'" in p
    assert "10. INTERNAL TALK" in p and "11. PROMISE ONLY" in p
    assert "Never fail for tone, warmth, length or emoji" in p


def test_the_rewrite_no_longer_demands_a_closing_question():
    block = rv.rewrite_block(["x"], "A long draft.", ROWS, "KES", [], mode="dm")
    assert "closing question" not in block
    assert "NO LONGER than the held draft" in block
    assert "each fact said ONCE" in block
    assert "never name our hub" in block
    assert "end with a question only if it moves the order" in block


def test_pending_item_acknowledgement_respects_language_and_uncertainty():
    ask = "Good morning do you have wooden commomion set double with cup na po. Magkano"
    ack = rv.pending_check_acknowledgement(ask)
    assert ack.startswith("Salamat po.") and "presyo" in ack
    assert "kapag nakumpirma na" in ack
    assert rv.pending_check_acknowledgement(ask, "fil-PH") == ack
    # The explicit Tagalog price question supersedes an older saved language.
    for saved in ("en-GB", "sw", "pt", "fr", "ar"):
        assert rv.pending_check_acknowledgement(ask, saved) == ack
    # When current words are neutral, retain the established preference.
    assert rv.pending_check_acknowledgement("?", "en-GB").startswith("Thank you.")
    assert rv.pending_check_acknowledgement("?", "sw").startswith("Asante.")
    assert rv.pending_check_acknowledgement("?", "pt").startswith("Obrigado.")
    assert rv.pending_check_acknowledgement("?", "fr").startswith("Merci.")
    assert rv.pending_check_acknowledgement("¿Cuánto cuesta?", None).startswith("Gracias.")
    assert rv.pending_check_acknowledgement("?", "ar") is None
    assert rv.pending_check_acknowledgement("???") is None


def test_pending_item_acknowledgement_passes_rule_gate_without_admitting_wrong_product():
    ask = "Good morning do you have wooden commomion set double with cup na po. Magkano"
    subject = {"name": "wooden communion set double with cups", "kinds": ["set", "cup"]}
    tool_log = [
        {"tool": "search_catalog", "out": {"results": [], "confirmation_required": True,
                                              "subject": subject["name"]}},
        {"tool": "check_availability", "out": {"ok": True, "item": subject["name"],
                                                  "team_check_recorded": True, "team_check_open": True}},
    ]
    ack = rv.pending_check_acknowledgement(ask)
    findings = rv.rule_findings(ask, ack, [], tool_results=tool_log, active_subject=subject)
    assert not findings, findings
    wrong_rows = [{"name": "Wooden tray", "price": 5000, "price_usd": 50},
                  {"name": "Small Wooden Communion Tray", "price": 3000, "price_usd": 30}]
    draft = "The Wooden tray is $30."
    wrong_findings = rv.rule_findings(ask, draft, wrong_rows, tool_results=tool_log,
                                      active_subject=subject)
    assert any(f["hard"] and f["kind"] == "binding" for f in wrong_findings), wrong_findings
    assert any(f["hard"] and f["kind"] == "context" for f in wrong_findings), wrong_findings


def test_unconfirmed_bounded_item_cannot_use_an_example_price_or_claim_stock():
    question = "Do you have the wooden double communion set with cups? How much?"
    pending = [{"tool": "search_catalog", "out": {"confirmation_required": True, "results": []}}]
    findings = rv.rule_findings(question, "The set is $30.", [], {30.0}, tool_results=pending)
    assert any(f["hard"] and f["kind"] == "pending_product_price" for f in findings), findings
    for answer in ("Yes, we have it.", "Yes, we sell wooden sets.", "We have wooden communion sets.",
                   "The item is available.", "We don't have that."):
        findings = rv.rule_findings(question, answer, [], tool_results=pending)
        assert any(f["hard"] and f["kind"] == "pending_product_stock" for f in findings), (answer, findings)
    for answer in ("Thank you. I've asked our team to check the exact item and its price.",
                   "Yes, we have asked our team to confirm whether it is available.",
                   "We have a team checking the item and price."):
        findings = rv.rule_findings(question, answer, [], tool_results=pending)
        assert not any(f["hard"] for f in findings), (answer, findings)
    # Ordinary product requests and a later genuine exact row retain their usual gates.
    exact = [{"name": "Wooden Double Communion Set", "price_usd": 30}]
    later = pending + [{"tool": "search_catalog", "out": {"results": exact}}]
    for log, seen in (([], []), (later, exact)):
        findings = rv.rule_findings(question, "The set is $30.", seen, {30.0}, tool_results=log)
        assert not any(f["kind"].startswith("pending_product_") for f in findings), findings


def test_pending_repair_carries_exact_recorded_evidence_without_full_writer_context():
    ask = "Good morning do you have wooden communion set double with cup na po. Magkano"
    check = {"ok": True, "team_check_open": True, "team_check_recorded": True,
             "item": "Wooden communion set, double, with cups"}
    log = [{"tool": "search_catalog", "out": {"results": []}},
           {"tool": "check_availability", "out": check},
           {"tool": "send_product_cards", "out": {"ok": False}}]
    alternatives = [{"name": "Wooden Communion Tray", "price": 5000, "price_usd": 50},
                    {"name": "Small Wooden Communion Tray", "price": 3000, "price_usd": 30}]
    context = rv.compact_pending_repair(ask, "The Wooden Communion Tray is $30.",
                                        ["Wrong item and figure"], alternatives, "USD", log)
    assert context is not None
    system, messages = context
    assert "recorded team check" in system and "never facts about the pending item" in system
    assert "Do not call tools" in system and "no unverified" in system
    assert len(messages) == 1 and len(system + messages[0]["content"]) < 2500
    import json
    facts = json.loads(messages[0]["content"])
    assert facts["recorded_check_item"] == check["item"]
    assert facts["customer_message"] == ask
    assert "Wooden Communion Tray — USD 50" in facts["verified_catalogue_rows"]
    assert "Small Wooden Communion Tray — USD 30" in facts["verified_catalogue_rows"]
    # An old success-shaped record, failed check, transaction or competing check
    # needs the ordinary full writer context.
    for changed in ({"team_check_recorded": False}, {"team_check_recorded": None},
                    {"error": "db failed"}, {"availability": "available"}, {"rows": alternatives}):
        altered = [{"tool": "check_availability", "out": dict(check, **changed)}]
        assert rv.compact_pending_repair(ask, "draft", [], alternatives, "USD", altered) is None
    for extra in ({"tool": "create_order", "out": {"ok": True}}, log[1],
                  {"tool": "search_catalog", "truncated": True}):
        assert rv.compact_pending_repair(ask, "draft", [], alternatives, "USD", log + [extra]) is None


def test_pending_rewrite_wording_does_not_instruct_an_unverified_stock_or_price_claim():
    block = rv.rewrite_block(["Wrong product"], "draft", ROWS, "KES", [], mode="dm")
    assert "open team check is confirming the exact item" in block
    assert "neither that the exact item is available nor that it is unavailable" in block
    assert "infer its availability, contents or price from another row" in block
    assert "only acknowledge a team check for a missing figure if it was actually recorded" in block

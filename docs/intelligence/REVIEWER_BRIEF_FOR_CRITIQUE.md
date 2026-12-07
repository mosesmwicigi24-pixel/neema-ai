# The reply reviewer after PR #427: a brief for outside critique

Written 7 December 2026 for an outside reviewer (ChatGPT) who has access to this repository
(`mosesmwicigi24-pixel/neema-ai`) and to the Hub. The owner wants a critique of what PR #427 did
and better ways to do it. All figures are production aggregates from one day; no customer text was
read. Paths are relative to `apps/api/`.

## 1. What we want from you

1. Is the diagnosis in section 5 right? What does it miss?
2. Is PR #427 the right shape of fix, or does it treat a symptom?
3. What is a better design for the whole "write, check, correct" loop, given the constraints in
   section 8?
4. How should a change to this loop be evaluated before it goes live? Nothing was evaluated before
   #427 shipped (section 7).

Please separate what you verified in the code from what you infer.

**Decided by the owner on 7 December, after this brief was first written:** the reviewer stays. Keep
the reviewer model and every existing factual, authorization and payment gate. Proposals may change
what the reviewer is given, what it returns, when the stronger model is used and what a rewrite is
checked against; they may not remove it.

## 2. The system in one paragraph

Neema is a sales assistant for Bethany House (clergy wear, communion ware, church supplies). She
answers customers on WhatsApp, Messenger, Instagram and public Facebook comments. The Hub is the
catalogue, the price list and the record of orders. Each reply is produced by a writer model with
tools, then passed through a gate before it is sent. The gate exists because a wrong price, a wrong
item or a false "your order has shipped" costs a sale or the customer's trust.

## 3. How a reply is produced and checked today

### 3.1 The writer
- `app/agent/runtime.py` `run_turn`. Model `claude-sonnet-5-5` (`tier2_model`); simple turns go to
  `claude-haiku-5-5`.
- System prompt in three blocks: shared rules (about 27,000 tokens, identical for every customer),
  a market block (6,600–8,000 characters: payment, delivery, location, currency), and a per-customer
  tail. Built in `app/agent/prompt.py` (`shared_rules`, `market_block`). The first two are cached
  for one hour (`app/agent/llm.py` `_cached_system`).
- Per-turn notes ride on the user message: an exchange rate, what a shared link shows, a pacing or
  intent note.
- Tools return Hub rows (`search_catalog`), order status, carts and so on.

### 3.2 The gate
`app/agent/runtime.py` `_gate_turn_reply` (line 1523) calls `app/agent/review.py` `review_reply`
(line 1975). Two readers:

- **Rules** (`rule_findings`, line 1479): deterministic checks. They receive the writer's whole
  prompt text as `known_text` and the known price figures. A rule finding can be **hard** (may stop
  a reply: a figure or item from nowhere, a link no tool gave, an order status with no source) or
  soft.
- **Reviewer model** (`reviewer_verdict`, line 1842): one model call that answers
  `verdict=pass|fail | issues=…` against eleven numbered checks (wrong item, wrong figure,
  unanswered, contradicts, invented, wrong language, not our goods, context mixing, unsupported
  custom, internal talk, promise only). Its findings are **always soft**.
  - Model: `claude-sonnet-5` when the customer's message or the draft matches a money/order regex
    (`_MONEY_TURN_RE`, line 1672: order, pay, deliver, ship, total…), else `claude-haiku-5-5`.
  - Called with `cache=False`: nothing in its prompt is cached.
  - Skipped for plain greetings and thank-yous (`plain_draft`, line 1962).
  - Public comments get a shorter check list (no checks 4–6) and no conversation history.

### 3.3 What happens on a finding
1. Draft passes both readers: sent ("pass").
2. Otherwise one **rewrite** by the writer model, with the reasons and the facts
   (`rewrite_block`, line 2042), on the writer's cached prompt with tools disabled.
3. The rewrite is checked again. If clean: sent ("rewritten").
4. If not clean but no hard finding: the best draft is sent anyway ("soft").
5. If both drafts carry a hard finding: nothing is sent, a colleague is flagged ("held").

Outcomes and reasons are counted in Redis (`record_verdict`, line 2115) and exposed at
`GET /api/ops/read/spend`.

## 4. The problem that led to #427

First hour after an outage on 7 December (173 reviewed replies, largely a catch-up burst):

- 37% of drafts passed first time; 34% were rewritten and sent; 29% were sent "soft".
- The reviewer model ran 1.58 times per reply; the rewrite 0.63 times per reply.
- Reviewing plus rewriting was about 30% of all model spend.
- A keyword classifier over the reviewer's free-text reasons put 76 of 107 rejections under
  "invented".

## 5. The diagnosis

A reading of the code, not a measurement:

1. **The reviewer knew less than the writer.** It was given Hub rows (name, price, first 140
   characters of the description), other tool results and, for private chats, the last 16 turns.
   It was not given the market block, the making times, the exchange rate or the turn's notes. So a
   true statement the writer made from its instructions (a delivery route, a payment method, a rand
   conversion, what a set contains) had nothing to be checked against.
2. **The reason labels were unreliable.** They came from keyword matching on free text.
3. **The second reviewer call on a rewrite bought little.** Reviewer findings never hold a reply;
   the second call only chose between two drafts.

## 6. What PR #427 changed

Merged as `d14fd432`, live 07:34 UTC on 7 December. Files: `app/agent/review.py`,
`app/agent/runtime.py`, `app/core/config.py`, `tests/test_reviewer_informed.py`.

1. **House facts for the reviewer.** `_gate_turn_reply` builds `house_facts` = the market block
   (system block 1) + making times (`settings.production_lead_time`) + the turn's notes (up to
   2,400 characters), capped at 11,000 characters. `reviewer_verdict` inserts them under "WHAT THE
   COLLEAGUE WAS TOLD", with the instruction that a statement agreeing with them is supported and
   that they are facts to check against, not rules to enforce. Row descriptions shown to the
   reviewer went from 140 to 320 characters. Switch: `REVIEW_HOUSE_FACTS`.
2. **Structured reasons.** The reviewer is asked to write each problem as
   `5: "words of the draft" — why`. `reviewer_reasons` (line 1749) reads the leading number and
   falls back to keywords. PR #426 had already split "invented" into sub-kinds by keyword.
3. **One reading of a rewrite.** The rewrite is checked by the rules only. Switch:
   `REVIEW_SECOND_PASS`.

## 7. What happened after it went live

Same day, cumulative counters differenced. "Before" is up to 07:55 UTC (214 replies), "after" is
07:55–12:09 UTC (146 replies). The two periods differ in traffic mix, so treat differences as
indicative.

| | Before | After |
|---|---|---|
| Drafts passed first time | 40% | 44% |
| Drafts that needed a rewrite | 60% | 56% |
| Replies held for a colleague | 0 | 3 |
| Reviewer calls per reply | 1.52 | 1.00 |
| Reviewer cost per call | $0.0029 | $0.0087 |
| Reviewer input per call | about 1,650 tokens | about 6,400 tokens |
| Reviewer output per call | about 400 tokens | about 500 tokens |
| Share of spend on reviewer + rewrite | 30% | 37% |
| Total cost per reviewed reply | 3.3 cents | 3.8 cents |

Reasons for the 74 reviewer rejections in the "after" period, now mostly read from the check number:

| Check | Count |
|---|---|
| 2 Wrong figure | 44 |
| 5 Invented | 20 |
| 9 Unsupported custom | 12 |
| 8 Other / unclassified | 8 |
| 1 Wrong item | 6 |
| 3 Unanswered, 10 internal talk, 8 context mixing | 5 each |
| 11 Promise only | 4 |

By channel in the "after" period, share of drafts needing a rewrite: public Facebook comments 70%
(33 of 47), Messenger 54% (20 of 37), WhatsApp 47% (29 of 62).

What this shows:

- **The pass rate moved a little; the cost went the wrong way.** The house facts roughly quadrupled
  the reviewer's input, and the reviewer is uncached. I had estimated +2,000 tokens; it was
  about +4,800.
- **"Invented" was partly a mislabel.** With numbered reasons the largest group is "wrong figure",
  which covers a price that is not the Hub price, a total no tool returned, and an invented pack
  size, capacity, colour, material or delivery time. We do not yet know which of those dominates.
- **The reviewer writes 400–500 output tokens for a one-line verdict.** On `claude-sonnet-5` at
  $10 per million output tokens that is a large part of its cost and was not examined.
- **Nearly all reviewer cost is the `claude-sonnet-5` path**: 201 of 471 calls, $2.05 of $2.20.
  The money/order regex that selects it is broad.
- **Three replies were held** where there had been none. Too few to conclude; the rewrite now goes
  out on the rules' verdict alone, and holds come from hard rule findings on both drafts.
- **Public comments are the worst pocket** and have the thinnest reviewer context.

Not known: whether the reviewer's rejections are correct. Nobody has graded a sample, and the
reviewer's wording is not stored. No offline evaluation was run before #427 went live.

## 8. Constraints any proposal must respect

- The Hub names it and the Hub prices it. No price, total, stock claim or order status may be stated
  without a Hub row or tool result behind it.
- Replies must keep their warmth and must not get longer.
- The owner's standing limit for paid model runs is $4, and no evaluation is run without his word.
- Customer messages are not read for analysis; only counts and aggregates.
- Production changes ship only on the owner's word with CI green; each should have an off-switch.
- Prompt caching facts in use: up to four breakpoints, order tools → system → messages, five-minute
  writes cost 1.25×, one-hour writes 2×, reads 0.1× (0.05× on Sonnet 5.5).
- Prices per million tokens (input, cache read, output): Sonnet 5.5 $2.00 / $0.10 / $10.00;
  Sonnet 5 $2.00 / $0.20 / $10.00; Haiku 5.5 $0.10 / $0.01 / $0.50
  (`app/core/ai_pricing.py`).

## 9. Options already on the table (not decided)

1. Cache the reviewer's static prefix (check list + market facts) so the added input is read at a
   tenth of the price.
2. Give the reviewer a short purpose-built fact sheet per market, generated from the same settings,
   in place of the whole market block, which is written as instructions for the writer.
3. Cap or restructure the reviewer's output (a strict short form, or structured output).
4. Narrow when the stronger reviewer model is used; move more turns to the light model.
5. (Withdrawn: the owner's decision is to keep the reviewer on the turns it reads today.)
6. Fix only the sentence at fault with the light model, in place of regenerating the whole reply
   on the writer model.
7. Prevent the error at the source: change the writer's instructions or tool outputs for the top
   reasons (now "wrong figure"), so first drafts pass.
8. Treat public comments separately: richer reviewer context or a different check list.
9. Build a graded sample of drafts and verdicts to measure the reviewer's false-alarm rate, and use
   it as the fixed test set for every later change.

## 9a. Since this brief: the first fix

The outside audit reproduced that the deterministic rules accepted a price on the wrong item and a
price under the wrong currency mark. Draft PR #428 changes the rules to check each amount against
what the reply says it is: an item's price, a price each, a combined total, a deposit or the
customer's budget, with a cart line, order total or recorded offer supporting only the matching
claim, item and currency. See `tests/test_figure_binding.py`. The follow-up's own reading of a quote
and Hub checkout comparison are covered by regression tests in the follow-up draft
(`tests/test_quote_binding.py` and `tests/test_checkout_retry_db.py`).

## 10. Questions we would most like answered

1. The reviewer stays (owner's decision). Within that: which checks belong to the deterministic
   rules and which to the reviewer model, so that neither repeats the other and the model is asked
   only what a rule cannot decide?
2. Is "give the reviewer the writer's instructions" sound, or does it invite the reviewer to enforce
   the writer's style rules and to accept anything the instructions merely mention?
3. What is the cheapest reliable way to verify a figure in a draft against Hub rows without a model?
   The rules already do some of this (`rule_findings`); where are their gaps?
4. Why might public comment replies fail so much more often, from what the code shows?
5. What evaluation design fits a $4 budget and a ban on reading customer messages?

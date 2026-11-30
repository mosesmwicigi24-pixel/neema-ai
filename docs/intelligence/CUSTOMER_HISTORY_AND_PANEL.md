# Customer history and the panel

Hub–Neema change 3 of 3 (2026-11-30). Code: `apps/api/app/services/purchase_history.py`,
`app/services/profile_guard.py`, `app/services/lead_signals.py`, `app/services/insights.py`,
`app/routers/crm.py`, `app/agent/memory.py`, `app/agent/tools.py`,
`app/jobs/payment_followup.py`, `apps/web/src/components/ui/CustomerSidebar.tsx`.
Tests: `apps/api/tests/test_purchase_history_db.py`,
`apps/api/tests/test_hub_neema_end_to_end_db.py`.

## The failures

| What happened | Before |
|---|---|
| The hub could not be read (no permission, rate limit, timeout) | the panel fell back to Neema's own orders with no sign that it had; Neema's context did the same and greeted on it |
| The hub answered "no orders" | indistinguishable from the above |
| Neema's "returning customer" line | counted any order on file, paid or not — an unpaid chat order made someone a returning customer |
| A customer with KES and USD orders | "paid spent" added shillings and dollars into one figure |
| A cancelled order | counted as unpaid; could be the "open order" the panel said to follow up |
| The payment reminder | did not check whether the order had been cancelled |
| Neema's context on Messenger / Instagram | never asked the hub (WhatsApp only), so a till buyer who wrote on Messenger looked new |
| Staff corrected a role, ministry or location | the next capture by Neema overwrote it |
| A location given on Messenger | shown on the panel, worth 0 in the score |
| Stage | advanced on WhatsApp only |
| A country tag staff removed | came back on the next turn |

## What it does now

1. **One read of the shop's record** (`purchase_history.read`) for the panel and
   for Neema's context: the hub's `orders/by-phone`, over every number held for
   the person. Three answers — `ok`, `none` (the hub answered for every number
   and there are no orders), `unavailable` (it could not be asked or did not
   answer). One number that could not be asked never makes a confirmed zero.
2. **The panel** returns `purchase_history` with the status, and money as
   `collected` and `open`, each a list per currency. Cancelled orders are counted
   separately and are in neither. The single-figure fields (`paid_spent`,
   `unpaid_spent`) carry the KES amount (or the one currency there is) — never a
   sum across currencies. When the history is unavailable the panel says so and
   lists only the orders Neema herself placed (`source: neema_only`).
3. **Neema's context**: "RETURNING CUSTOMER" only on PAID purchases, listed as the
   only basis for a repeat-buy suggestion; unpaid orders are named as not yet
   paid; cancelled orders are not mentioned; a confirmed zero and an unreadable
   history are told apart, and on the latter she is told not to call the customer
   new or returning. Works on Messenger / Instagram once a phone is on record.
4. **Follow-up**: the panel's open order and the payment reminder both skip
   cancelled orders.
5. **Staff-confirmed details**: a role, ministry or location saved in the panel is
   marked; Neema's capture tools leave it alone and tell the writer it was kept.
   Clearing the field in the panel clears the mark.
6. **Location**: one reading (`insights.location_of`) for the panel tile and the
   score, on every channel; the leads list uses the same.
7. **Stage**: the forward-only advance runs on Messenger / Instagram / TikTok too
   (`refresh_lead_signals_for`), kept on the person until the customer has a row
   of their own. A stage set by hand is never moved.
8. **Tags**: a tag staff removed stays removed until staff add it back.
9. **Web panel**: Collected and Open balance per currency, cancelled count, and a
   notice when the history could not be read or is a confirmed zero.

## Not verified from this repository

| Assumption | If it is wrong |
|---|---|
| `orders/by-phone` returns the shape reported on 2026-11-24 (`orders[]` with `status`, `payment_status`, `total_amount`, `currency_code`, `channel`, `items`; `stats`) | orders would not be read; the status would be `none` or the figures empty |
| A paid order has `payment_status` "paid" (also accepted: completed, settled); a cancelled one has `status` cancelled / voided / refunded | a paid order under another word reads as open |
| Part payments: the hub may give `amount_paid` / `balance_due` (names assumed) | without them a part-paid order shows its full total as open, marked "part paid" |
| Neema's hub account holds the "Customer History Reader" role | every read is `unavailable` (403) — said on the panel, not hidden |

## Not built / found and left

- Android and iOS panels still show the old paid / unpaid rows; they ignore the
  new fields. No APK was built: nothing in `apps/android` changed.
- The leads list and the panel can still differ on "Phone verified" for a
  Messenger customer whose phone was captured (the panel counts it, the list does
  not). Found while testing; not part of this change.
- "Won" is still not a pipeline stage on the customer; it is on the deal.
- Purchase history is cached for 5 minutes (45 seconds when unavailable).

## Second review (2026-11-30)

- **Balance.** The hub's by-phone order row has no paid amount or balance
  (checked on a real hub). A part-paid order is shown as "balance unknown" with
  its order total, not as the whole total owing.
- **Whose history.** History is used in Neema's replies only for a number that
  is verified as the customer's: their own WhatsApp number, or a number tied to
  them deterministically (for example a matched payment). A number they only
  typed is not used in replies; staff see it in the panel marked unverified.
- Tests: a deposit using the hub's actual row, a shared phone, a returning
  customer verified across channels (`tests/test_purchase_history_db.py`,
  `tests/test_real_hub_contract.py`).


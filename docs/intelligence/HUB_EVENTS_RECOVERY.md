# Payment confirmation and dispatch that survive an outage

Hub–Neema change 2 of 3 (2026-11-30). Code: `apps/api/app/services/hub_inbox.py`,
`app/services/hub_events.py`, `app/routers/hub_events.py`, `app/models/hub_event.py`,
`app/services/deals.py` (`deal_for_order`), `app/services/messaging.py`
(`_adopt_unknown_send`). Tests: `apps/api/tests/test_hub_inbox_db.py`.

## The failures

| What happened | Before |
|---|---|
| The webhook answered "ok", then handled the event in an in-memory task | a restart or a database error after the answer lost the event; the hub believed it delivered |
| "Seen" was a Redis key set before the work | a failure after it made the hub's retry a "duplicate" — the event was never handled |
| An `order.paid` arrived for a chat | whichever deal was open in that chat was marked **Won** — not the order's deal; a second order's deal could be closed by the first one's payment |
| A partial amount reported as `order.paid` | Won |
| An older event arrived after a newer one | it overwrote the newer state ("delivered" back to "shipped") and told the customer old news |
| The thank-you could not be written or sent | over: nothing recorded that the customer was not told |
| WhatsApp never answered a send | the message was stored as "unknown" and never looked at again |
| Night-time events | waited in a Redis list |
| Shipped | the tracking text only if the event had it; no order link; the template outside 24 h carried neither |
| The receipt link | a Redis-backed short link that expires |

## What it does now

1. **On disk before the answer.** `POST /api/hub/events` commits the event to
   `hub_event_inbox` and only then answers 200. If it cannot be recorded the
   answer is 503 and the hub retries. A redelivery of the same id is
   acknowledged and does nothing twice.
2. **The work is done from the row.** Three things are tracked apart:
   `state` (received / done / failed), `effect` (what it did to the order and
   its deal — once) and `notify` (what the customer was told — retried on its
   own). A loop in every worker takes rows that still have work; a lease on
   the row stops two workers doing it at once. Nothing needs Redis.
3. **Paid means: this order, then its deal.** The event is matched to one hub
   order (id and number must agree). The deal is the one the order was placed
   under (`order_events.state.deal_id`, written at checkout — a second order
   in the same chat gets a deal of its own). Won is set only for a payment in
   full. A part payment, an amount below the order total with no status, an
   order Neema has no record of, or a deal that cannot be told apart → the
   deal stays open and staff get a flag on the thread saying why.
4. **Older events do not reverse newer state.** Payment, fulfilment and order
   status each keep their own "last reported" time. The hub's `occurred_at`
   decides when both events have one; otherwise the lifecycle order does
   (delivered is never followed by shipped; paid is never followed by
   partial). A stale event changes nothing and tells nobody.
5. **The customer message has its own record.** Sent → done. A known failure
   (the writer is down, Graph refused) → retried after 1, 5, 15, 60 minutes…;
   when the tries run out a person is told the customer was not told. Quiet
   hours → the row waits until 08:00 Nairobi.
6. **An uncertain send is reconciled before anything is resent.** The row is
   stored with delivery "unknown". If Meta then reports an unknown message id
   as *sent* to that number within moments of our send, that id is adopted and
   the delivery is on record → done, nothing resent. If Meta reports it
   failed → sent again. If nothing confirms it within 30 minutes → a person is
   asked to check; it is not sent again.
7. **Tracking is what the hub gave, plus the order's durable link.** A shipped
   message carries the carrier / number / link from the event and the
   customer's own order link (`/api/r/<ref>`). With no tracking in the event the
   writer is told to state none. Outside the 24-hour window the approved
   WhatsApp template carries the same tracking and link in its status slot.
8. **The receipt link is the order's own short link** — nothing to expire.
9. Direct M-Pesa payments reported by the reconciler go through the same inbox,
   so the hub's report and M-Pesa's produce one thank-you.

## Not verified from this repository (the hub's code could not be read)

| Assumption | If it is wrong |
|---|---|
| The hub retries an event when the webhook answers 503 | an event that could not be recorded is lost — as it was before |
| Events carry `hub_order_id` and/or `order_number` | without either, no order is matched: state is not mirrored, nothing is closed, staff are flagged |
| `occurred_at` (or `event_at` / `timestamp`) is when it happened at the hub | with no time the lifecycle order is used |
| Tracking arrives as `tracking` (a string, or an object with `number` / `carrier` / `url`), or `tracking_number` / `carrier` / `tracking_url` | the message says shipped, gives the order link, states no tracking |
| A full payment is `order.paid` with `payment_status` "paid" (or no status and an amount not below the order total) | a real full payment labelled otherwise leaves the deal open and flags staff |
| The hub's order page (the durable link) shows the shipment's progress | the link still opens the customer's order |

## Not built

- The dashboard does not show the inbox; `hub_inbox.counts()` exists for it.
- Messenger / Instagram: an uncertain send cannot be reconciled (Meta's read
  receipts are a watermark, not a per-message record) — it goes to a person.
- Events with no id (catalogue pings) are handled as before, best-effort.
- The legacy Redis night list is still drained by the old loop, for entries
  queued before this change.

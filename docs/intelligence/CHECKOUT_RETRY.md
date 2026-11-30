# Checkout that is safe to retry

Hub–Neema change 1 of 3 (2026-11-30). Code: `apps/api/app/services/checkout.py`,
`app/models/checkout_attempt.py`, `app/agent/tools.py` (`_create_order`),
`app/core/hub_client.py`. Tests: `apps/api/tests/test_checkout_retry_db.py`.

## The failure

`create_order` sent the cart to the hub with nothing that named the attempt.

| What happened | What it did before |
|---|---|
| The hub saved the order and its answer was lost (timeout, dropped line, 5xx) | The cart stayed; the next try made a **second order** and reserved the stock again |
| Two submissions at once (overlapping turns) | Both called the hub: two orders |
| The process restarted after the hub answered, before Neema wrote it down | No record at all; the next try made a second order |
| The customer bought the same items again within 6 hours | The Redis key (cart contents only) handed back the **old** order — no new purchase |
| The hub's total or currency was not what the customer accepted | The link went out anyway |
| The parcel went to someone else | Only free text in the notes; nothing kept the recipient apart from the buyer |

The one guard was a Redis key written after success.

## What it does now

1. **One row per confirmed checkout** (`checkout_attempts`), committed before the
   hub is called, holding the `client_request_id` (a UUID). A unique index allows
   one open attempt per customer thread.
2. **The same checkout again sends the same id** — after a timeout, a 5xx, a
   restart, or a second submission. One immediate retry with the same id is made
   when the answer may have been lost.
3. **Two at once**: the second waits for the first's answer (a lease on the row)
   and returns the same order and the same link. It does not call the hub.
4. **Asked again after it was answered**, with nothing new from the customer:
   the recorded answer, no call.
5. **A new purchase**: the customer has written since the last order was placed
   and confirms the same things → a new attempt and a new id.
6. **A refusal (4xx)** closes the attempt — nothing exists in the hub; the next
   try is a new id. 408/409/425/429 are treated as "no answer", not a refusal.
7. **Changed cart after an unanswered attempt**: the old attempt is closed as
   superseded, staff get a note naming its request id and cart ("look for it in
   the hub and cancel it"), and the changed order goes with a new id.
8. **Total and currency are checked before any link**: same currency → the totals
   must agree (rounding only; a promised discount is taken into account). The hub
   in KES while the customer was quoted another currency → the hub's KES total is
   checked against the same cart in KES. If the amount differs the link is
   withheld, the customer is told both figures and the difference and asked to
   confirm; the link is released by `create_order` on their yes. `check_order_status`
   and the payment reminder do not hand the link out meanwhile. Staff get a note.
9. **Delivery details are structured** (`delivery` on the tool: method, recipient
   name and phone, address, town, country). The hub's customer is always the
   buyer; the recipient is written on the order notes as the recipient, and kept
   with the buyer on Neema's order record (`order_events.state.checkout`).

## What the hub must confirm (not verified from this repository)

The hub's code could not be read from this session. These are assumptions:

| Assumption | Where it matters | If it is wrong |
|---|---|---|
| `POST /api/v1/admin/pos/pending-order` accepts `client_request_id` and, for an id it has seen, returns the **same** order with the same response shape (`order_id`, `order_number`, `total_amount`, `currency_code`, `public_url`, `public_token`) | everything above | a retry would error or duplicate — the tests here simulate this behaviour, they do not prove the hub has it |
| A UUID string is an acceptable `client_request_id` | every order | orders refused with 422 |
| The hub tolerates two requests with the same id arriving close together | the one same-id retry | a 409 is treated as "no answer"; the attempt stays open |
| The hub's field name for the **currency** of a pending order | `HUB_CHECKOUT_CURRENCY_FIELD` (empty = not sent) | nothing is sent until the name is set; the like-for-like KES check runs meanwhile |
| The hub's field name and shape for **delivery details** | `HUB_CHECKOUT_DELIVERY_FIELD` (empty = not sent) | the recipient still rides the order notes |
| Unknown extra fields in the request are ignored, not rejected | `client_request_id` on a hub that predates it | every order would be refused — the failure alarm would fire on the first one |

## Not built

- No background job re-asks the hub about an attempt nobody retries. An
  unanswered attempt is resolved when the same cart is placed again (by Neema on
  the customer's next message, or by a colleague); staff are told it may exist.
- A customer who declines a revised total is handed to a colleague; Neema does
  not cancel hub orders.
- The dashboard does not show checkout attempts.

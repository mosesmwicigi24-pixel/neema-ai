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
   confirm; the link is released by `create_order` only on their yes to the
   revised figure, after it was shown to them. `check_order_status`
   and the payment reminder do not hand the link out meanwhile. Staff get a note.
9. **Delivery details are structured** (`delivery` on the tool: method, recipient
   name and phone, address, town, country). The hub's customer is always the
   buyer; the recipient is written on the order notes as the recipient, and kept
   with the buyer on Neema's order record (`order_events.state.checkout`).

## The hub's contract, as read from its code (bethany-house `51b91b5`)

Second review, 2026-11-30. `PosController::createPendingOrder`, `SellableCurrency`.

| Fact in the hub's code | What Neema does with it |
|---|---|
| `client_request_id`: optional string, max 64. The same id returns the same order (`replay: true`), with `public_url` and `public_token` | a UUID is sent with every checkout |
| A request that loses a race to its twin (unique-index branch) gets the winner's order **without** `public_url` / `public_token` | Neema asks once more with the same id — the ordinary replay path returns the link. (The hub should return it on both branches; a patch is proposed, not applied.) |
| Currency comes from `customer_country_code`: Kenya or no country → KES; abroad → the country's own currency if sellable, else USD | Neema sends the country the **buyer is in** (a residence staff confirmed, else what they told us, else the number's country) — not the number's country alone |
| `currency_code` is accepted only for a customer abroad; for Kenya it is refused (422). KES abroad needs `currency_reason` | sent only for a buyer abroad agreeing a non-KES currency. A dollar quote for a buyer recorded in Kenya creates nothing — Neema is told to settle where they live or requote in KES. KES for a buyer abroad goes to a colleague; Neema does not write the reason herself |
| For chat orders the hub prices the lines itself in the order's currency | so the hub's total can differ from Neema's quote — which is why the total is checked before any link |
| `notes` and `production_notes`: max 1,000 characters (422 for the whole order otherwise) | the delivery line leads the notes and the rest is cut to fit |
| There is no recipient, address or delivery field on a pending order (only `shipping_amount`, `shipping_method_id`, `notes`) | recipient and address ride `notes`; structured on Neema's own order record |

Any currency other than the accepted one holds the link — there is no
"equivalent amount" exception. A changed amount is released only by the
customer's yes **after** a message of ours has shown them the revised figure;
a question ("why did it change?") or a refusal releases nothing, and a yes
given to the original price does not count.

## Not built

- No background job re-asks the hub about an attempt nobody retries. An
  unanswered attempt is resolved when the same cart is placed again (by Neema on
  the customer's next message, or by a colleague); staff are told it may exist.
- A customer who declines a revised total is handed to a colleague; Neema does
  not cancel hub orders.
- The dashboard does not show checkout attempts.

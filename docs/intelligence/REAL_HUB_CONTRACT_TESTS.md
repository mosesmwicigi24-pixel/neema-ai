# Contract tests against a real Bethany Hub

2026-11-30, second review. Tests: `apps/api/tests/test_real_hub_contract.py`
(skipped unless `HUB_CONTRACT_*` is set; it refuses a URL containing
`bethanyhouse.co.ke`). The hub under test was the hub's own code at
`bethany-house` commit `51b91b5a170d38cff89bb01394261c16fb5af9b9`, run locally.

## How the test hub is built

1. PHP 8.3, `composer install` in `backend/` (one package's pinned commit was
   gone upstream; `composer update nette/utils` locally, not committed).
2. An empty Postgres database; `.env` from the example, `php artisan key:generate`,
   `php artisan migrate:fresh --force`.
3. Seed: countries KE/UG/US, one outlet, a staff user with an API token, two
   products with KES and USD prices and stock.
4. `php artisan serve` with `NEEMA_API_URL` pointed at the test's own listener
   and `NEEMA_EVENTS_SECRET` set. **The hub's default `NEEMA_API_URL` is
   production — it must be overridden.**
5. Run: `HUB_CONTRACT_URL, HUB_CONTRACT_TOKEN, HUB_CONTRACT_OUTLET,
   HUB_CONTRACT_SECRET, HUB_CONTRACT_LISTEN` in the environment, then
   `pytest tests/test_real_hub_contract.py`.

Neema's code runs unmodified against it: `hub_client`, `create_order`, the
signed webhook route, the inbox, the poll. Meta's send and the model's wording
are stubbed; no model is called.

## Result: 7 passed

| Test | What the real hub did |
|---|---|
| catalogue | read and priced in KES and USD |
| same request id | same order, same link, stock reserved once |
| currency rule | Kenya + `currency_code` → 422; Uganda + USD → a USD order; Neema refuses before posting what the hub would refuse |
| notes limit | 1,001 characters → 422; Neema's fitted notes are accepted with the delivery line first |
| history row | no paid amount or balance on the row; a deposit reads as "balance unknown" in Neema |
| Messenger to dispatch | below |
| event sent into a 503 | below |

## What the real hub does that Neema's first build assumed otherwise

| Observed | Consequence | Neema now |
|---|---|---|
| A full payment recorded by staff (`POST /admin/orders/{id}/payments`) sends **no `order.paid`**. It sends `order.production_started` with `payment_status: paid` | the deal stayed open and nobody was thanked | the first event that shows an order paid is recorded as `hub:{id}:order.paid` and handled as the payment (deal closed, one thank-you). The hub's own `order.paid`, if it comes, is a duplicate |
| That event is posted **four times** with one id | — | one inbox row; the repeats are answered "duplicate" |
| `customer_phone` is **null** on every event for a chat order | the thread was looked up by phone: "no conversation", a person was asked | the thread is the one the order was placed on (order → its deal → conversation); the phone is the fallback |
| `order.shipped` carries `tracking: null` though `tracking_number` was given with the status change | — | no tracking is stated; the message carries the order link only |
| Into a 503 the hub posts and never tries again (4 posts of the same event, then nothing) | the event is lost | the 10-minute poll reads the order and recovers the payment; the customer is thanked once |
| The order-by-id answer has no `public_token` | — | Neema keeps the `public_url` from the checkout answer |

## Hub-side changes proposed (not made — this work has no write access to the hub)

1. Return `public_url` / `public_token` on the unique-index replay branch of `createPendingOrder`.
2. Emit `order.paid` when an order becomes fully paid by a recorded payment, and an event for a part payment.
3. Emit each event once; queue it with retries instead of one 4-second post.
4. Fill `customer_phone` and `tracking` on events.
5. Put `amount_paid` and `balance_due` on by-phone order rows.

## Not verified

- The hub user was a super admin, not the role Neema's production token has.
- Card/M-Pesa payments made by the customer on the hub's page (only a staff-recorded payment was exercised).
- The production hub's configuration and data. Nothing here touched production.

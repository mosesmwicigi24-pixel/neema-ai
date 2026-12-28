"""What a customer has bought, from the hub's record — and how sure we are.

The hub is the one record of purchases across the till, the website and chat
(`GET /api/v1/admin/orders/by-phone`, read-only; shape reported by the hub's
own maintainers on 2026-11-24). This is the ONE read of it, for the staff
panel and for Neema's sales context alike, so they cannot disagree.

Three answers, never two (review, 2026-11-30):

    ok           the hub answered and there are orders
    none         the hub answered for every number we hold and there are NO
                 orders — a confirmed zero
    unavailable  the hub could not be asked or did not answer (no number, not
                 configured, 403/429/5xx, timeout). This is NOT "no purchases":
                 nobody is called a new customer on it.

Money is kept per currency and never added across currencies. Collected
(paid) and open (unpaid or part-paid, not cancelled) are separate. Cancelled
and voided orders are neither, and nothing follows them up.
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone

from app.core.phone import is_plausible_phone, to_e164

_log = logging.getLogger("neema.history")

OK, NONE, UNAVAILABLE = "ok", "none", "unavailable"
UNVERIFIED = "unverified"       # there is a number, but not one proven to be this customer's
TTL_S = 300
UNAVAILABLE_TTL_S = 45          # a failure is re-asked soon, not remembered
WAIT_S = 6.0

PAID = {"paid", "completed", "settled"}
PART = {"partial", "partially_paid", "deposit"}      # the hub's own words: partially_paid, deposit
DEAD = {"cancelled", "canceled", "voided", "void", "refunded", "failed"}


def _f(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def kind_of(order: dict) -> str:
    """"paid" | "open" | "cancelled" for one hub order. Cancelled wins: a
    cancelled order that was never paid is not an open balance."""
    st = str(order.get("status") or "").strip().lower()
    ps = str(order.get("payment_status") or "").strip().lower()
    if st in DEAD or ps in DEAD:
        return "cancelled"
    if ps in PAID:
        return "paid"
    return "open"


def _map(o: dict) -> dict:
    from app.core import hub_client
    m = hub_client._map_hub_order(o)
    m["channel"] = o.get("channel")
    m["invoice_number"] = o.get("invoice_number")
    m["kind"] = kind_of(o)
    # what was paid toward it and what is left, only where the hub says
    for src, dst in (("amount_paid", "amount_paid"), ("paid_amount", "amount_paid"),
                     ("balance_due", "balance_due"), ("balance", "balance_due")):
        if o.get(src) is not None and dst not in m:
            m[dst] = _f(o.get(src))
    return m


def money(orders: list[dict]) -> dict:
    """Collected and open, per currency.

    The hub's history rows carry the order's TOTAL and its payment status, not
    what was paid or what is left (bethany-house `CustomerOrderHistory::row`,
    read at 51b91b5). So for a part-paid order (`partially_paid`, `deposit`)
    the balance is NOT KNOWN: it is counted as `balance_unknown` beside its
    order total, never added to the open amount as if nothing had been paid
    (second review, 2026-11-30: a KES 1,000 order with a deposit read as
    KES 1,000 owed). Where the hub does state `amount_paid` / `balance_due`,
    those are used."""
    collected: dict[str, dict] = {}
    opened: dict[str, dict] = {}
    cancelled = 0

    def _open(ccy: str) -> dict:
        return opened.setdefault(ccy, {"currency": ccy, "amount": 0.0, "orders": 0,
                                       "balance_unknown_orders": 0, "balance_unknown_order_total": 0.0})
    for o in orders or []:
        ccy = str(o.get("currency_code") or "").upper() or "?"
        total = _f(o.get("total"))
        kind = o.get("kind") or kind_of(o)
        if kind == "cancelled":
            cancelled += 1
            continue
        if kind == "paid":
            c = collected.setdefault(ccy, {"currency": ccy, "amount": 0.0, "orders": 0})
            c["amount"] += total
            c["orders"] += 1
            continue
        paid_part = o.get("amount_paid")
        balance = o.get("balance_due")
        part_paid = str(o.get("payment_status") or "").lower() in PART
        b = _open(ccy)
        if balance is None and paid_part is not None:
            balance = total - _f(paid_part)
        if balance is None and part_paid:
            b["balance_unknown_orders"] += 1          # something was paid; the hub does not say how much
            b["balance_unknown_order_total"] += total
            continue
        b["amount"] += max(_f(balance if balance is not None else total), 0.0)
        b["orders"] += 1
        if paid_part:
            c = collected.setdefault(ccy, {"currency": ccy, "amount": 0.0, "orders": 0})
            c["amount"] += _f(paid_part)
    for d in list(collected.values()) + list(opened.values()):
        d["amount"] = round(d["amount"], 2)
        if "balance_unknown_order_total" in d:
            d["balance_unknown_order_total"] = round(d["balance_unknown_order_total"], 2)
    return {"collected": sorted(collected.values(), key=lambda d: d["currency"]),
            "open": sorted(opened.values(), key=lambda d: d["currency"]),
            "cancelled_orders": cancelled}


def phone_key(phone: str | None, *, proven: bool = False) -> str:
    """Country-qualified digits for history deduplication and cache keys."""
    number = to_e164(phone, proven=proven) if is_plausible_phone(phone) else None
    return number[1:] if number else ""


async def _ask(phone: str) -> tuple[str, dict | None, str]:
    """(status, body, why) for one number."""
    import httpx
    from app.core import hub_client
    from app.core.config import settings
    number = phone_key(phone, proven=True)
    if not number:
        return UNAVAILABLE, None, "no usable phone number"
    base = settings.hub_api_url.rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=WAIT_S) as client:
            resp = await client.get(f"{base}/api/v1/admin/orders/by-phone",
                                    headers=hub_client._api_headers(),
                                    params={"phone": "+" + number})
    except Exception as exc:
        return UNAVAILABLE, None, type(exc).__name__
    if resp.status_code != 200:
        return UNAVAILABLE, None, f"hub {resp.status_code}"
    try:
        body = resp.json() or {}
    except ValueError:
        return UNAVAILABLE, None, "unreadable reply"
    if not isinstance(body, dict):
        return UNAVAILABLE, None, "unreadable reply"
    return OK, body, ""


def contact_customer_match(matches: dict, verified: set[str]) -> tuple[str, int | None]:
    """Describe the match without guessing when a verified lookup is incomplete."""
    if not verified:
        return "verification_required", None
    if not verified <= matches.keys():
        return "lookup_incomplete", None
    customer_ids = {customer_id for number in verified for customer_id in matches[number]}
    if len(customer_ids) > 1:
        return "multiple_matches", None
    if not customer_ids:
        return "no_match", None
    return "matched", next(iter(customer_ids))


async def read(redis, phones: list[str], *, min_read_at=None) -> dict:
    """The purchase history for a person, over every number we hold for them.

    {"status", "why", "orders" (newest first, mapped), "collected", "open",
     "cancelled_orders", "stats", "truncated", "customer"}.

    `none` needs EVERY number to have answered with no orders; one number that
    could not be asked makes the whole answer `unavailable` unless another
    number returned orders (then it is `ok`, and `partial` says a number is
    missing from it)."""
    from app.core.config import settings
    # The existing history callers also supply real WhatsApp legacy handles.
    nums = list(dict.fromkeys(number for raw in phones or []
                              if (number := phone_key(raw, proven=True))))
    if not nums:
        return _empty(UNAVAILABLE, "no phone number on record")
    if not (settings.hub_api_token and settings.hub_api_url):
        return _empty(UNAVAILABLE, "hub not configured")
    key = "hub:purchase_history:v2:" + ",".join(sorted(nums))
    if redis is not None:
        try:
            hit = await redis.get(key)
            if hit:
                got = json.loads(hit if isinstance(hit, str) else hit.decode())
                if isinstance(got, dict) and got.get("status"):
                    if min_read_at is None:
                        return got
                    checked = datetime.fromisoformat(got.get("read_at") or "")
                    if checked >= min_read_at:
                        return got
        except Exception:
            pass
    answers = await asyncio.gather(*[_ask(n) for n in nums])
    orders: dict[str, dict] = {}
    failed, stats, truncated, customer = [], None, False, None
    customer_matches = {}
    for number, (status, body, why) in zip(nums, answers):
        if status != OK:
            failed.append(why)
            continue
        for o in (body.get("orders") or []):
            if isinstance(o, dict) and o.get("id") is not None:
                orders.setdefault(str(o["id"]), _map(o))
        truncated = truncated or bool(body.get("orders_truncated"))
        s = body.get("stats")
        if isinstance(s, dict) and (stats is None or _f(s.get("total_orders")) > _f(stats.get("total_orders"))):
            stats = s
        customers = body.get("customers")
        if isinstance(customers, list) and all(
            isinstance(c, dict) and type(c.get("id")) is int and c["id"] > 0
            for c in customers
        ):
            customer_matches[number] = [c["id"] for c in customers]
        for c in customers if isinstance(customers, list) else []:
            if isinstance(c, dict) and customer is None:
                customer = {"id": c.get("id"), "name": c.get("name")}
    rows = sorted(orders.values(), key=lambda o: str(o.get("created_at") or ""), reverse=True)
    if rows:
        out = {"status": OK, "why": "", "partial": bool(failed)}
    elif failed:
        out = _empty(UNAVAILABLE, "; ".join(sorted(set(failed))))
    else:
        out = {"status": NONE, "why": "", "partial": False}
    out.update({"orders": rows, **money(rows), "stats": stats, "truncated": truncated,
                "customer": customer, "customer_matches": customer_matches, "numbers_asked": len(nums),
                "read_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    if redis is not None:
        try:
            await redis.set(key, json.dumps(out, default=str),
                            ex=(UNAVAILABLE_TTL_S if out["status"] == UNAVAILABLE else TTL_S))
        except Exception:
            pass
    return out


async def verified_phones(db, *, channel: str, handle: str, person_id) -> tuple[list[str], list[str]]:
    """(verified, unverified) phone numbers for this customer.

    VERIFIED — proven to be theirs: the WhatsApp number they are writing from
    (Meta delivered the message from it), and a number tied to their person
    deterministically (an M-Pesa payment matched it). UNVERIFIED — a number
    they typed in chat, or one a colleague entered: enough to place an order
    under, not enough to read someone's purchase history aloud to whoever
    typed it (second review, 2026-11-30)."""
    from sqlalchemy import select
    from app.models.person import Identifier
    ok: list[str] = []
    weak: list[str] = []
    if channel == "whatsapp" and (number := phone_key(handle, proven=True)):
        ok.append(number)
    if person_id is not None:
        rows = (await db.execute(select(Identifier.value, Identifier.confidence).where(
            Identifier.person_id == person_id, Identifier.type == "phone"))).all()
        for value, confidence in rows:
            proven = str(confidence or "").lower() == "deterministic"
            if (number := phone_key(value, proven=proven)):
                (ok if proven else weak).append(number)
    ok = list(dict.fromkeys(ok))
    return ok, [w for w in dict.fromkeys(weak) if w not in ok]


def _empty(status: str, why: str) -> dict:
    return {"status": status, "why": why, "partial": False, "orders": [], "collected": [], "open": [],
            "cancelled_orders": 0, "stats": None, "truncated": False, "customer": None}


def verified_purchases(history: dict, limit: int = 6) -> list[dict]:
    """Orders the hub records as PAID, newest first — what a repeat-buy
    suggestion may rest on. Unpaid and cancelled orders are not purchases."""
    return [o for o in (history.get("orders") or []) if o.get("kind") == "paid"][:limit]


def as_hub_summary(history: dict) -> dict | None:
    """The shape the panel builder has always taken from the hub (`hub=`), or
    None when the history is not `ok`/`none`."""
    if history.get("status") not in (OK, NONE):
        return None
    stats = history.get("stats") or {}
    live = [o for o in history.get("orders") or [] if o.get("kind") != "cancelled"]
    cust = history.get("customer") or {}
    return {
        "customer_id": cust.get("id"), "customer_name": cust.get("name"),
        "total_orders": int(stats.get("total_orders") or len(live)),
        # the hub's own figure: recognised sales in KES at its reporting rate
        "total_spent": _f(stats.get("total_spent")),
        "avg_order_value": _f(stats.get("average_order_value")),
        "last_order_date": stats.get("last_order_date"),
        "orders": history.get("orders") or [],
    }


# ── for Neema's sales context ────────────────────────────────────────────────

def _line(o: dict) -> str:
    names = []
    for it in (o.get("items") or [])[:4]:
        n = " ".join(str(it.get("name") or "").split())
        if not n:
            continue
        q = it.get("qty") or it.get("quantity")
        names.append(n + (f" ×{q}" if q and q not in (1, "1") else ""))
    day = str(o.get("created_at") or "")[:10]
    where = {"till": "at the shop", "web": "on the website", "chat": "in chat",
             "quoted": "by invoice"}.get(str(o.get("channel") or ""), "")
    head = f"{o.get('order_number') or o.get('id')}" + (f" ({day}{', ' + where if where else ''})" if day else "")
    return (f"{head} — {o.get('currency_code') or ''} {o.get('total')}".rstrip()
            + (f" — {'; '.join(names)}" if names else ""))


def context_lines(history: dict, limit: int = 3, *, include_refunds: bool = False) -> list[str]:
    """What the writer is told about this customer's purchases — the facts,
    and how far they may be used."""
    status = history.get("status")
    if status == UNVERIFIED:
        return ["PURCHASE HISTORY: not looked up. The only phone number on record is one they TYPED in "
                "this chat; it has not been proven to be theirs (a shared or mistyped number would be "
                "someone else's purchases). Do NOT speak of what they bought before, and do not call "
                "them a new or a returning customer."]
    if status == UNAVAILABLE:
        return ["PURCHASE HISTORY: could not be read just now. Do NOT call them a new customer or a "
                "returning one, and do not suggest anything from past purchases — you do not know them."]
    if status == NONE:
        return ["PURCHASE HISTORY: the shop's record has NO orders under their number (till, website "
                "or chat). Treat them as someone who has not bought from us before."]
    bought = verified_purchases(history, limit)
    out = []
    if bought:
        out.append("PURCHASES ON THE SHOP'S RECORD (paid — the only basis for a repeat-buy or "
                   "replenishment suggestion):")
        out += ["- " + _line(o) for o in bought]
    opened = [o for o in history.get("orders") or [] if o.get("kind") == "open"][:2]
    if opened:
        out.append("NOT YET PAID (an order, not a purchase — never build a 'you bought' suggestion on it):")
        out += ["- " + _line(o) for o in opened]
    refunded = [o for o in history.get("orders") or []
                if "refunded" in {str(o.get("payment_status") or "").lower(), str(o.get("status") or "").lower()}][:limit]
    if include_refunds and refunded:
        out.append("REFUNDED ORDERS ON THE HUB RECORD (the amounts below are order totals, not proof of the refund amount):")
        out += ["- " + _line(o) for o in refunded]
    if not bought and not opened:
        out.append("PURCHASE HISTORY: only closed orders on the shop's record — nothing bought, "
                   "nothing owed. Do not follow those orders up.")
    elif not bought:
        out.append("No PAID purchase on record yet: do not speak of what they 'bought before'.")
    if history.get("partial"):
        out.append("(One of their numbers could not be checked — there may be more.)")
    return out

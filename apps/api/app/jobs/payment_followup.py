"""Payment follow-up: the order is placed, the link was sent, nobody ever chases.

Stage 2 (audit, 2026-11-05): this sweep PLANS one `payment_reminder` per
customer (identity `payment:<hub order ids>`, draft composed here so the link
and figures never drift) and the dispatcher (services/actions.process_due)
sends it after re-reading the hub live — never a reminder for money that
has landed, never a guess when the hub cannot say.

An order that reaches a payment link is the closest thing to money in the system —
the customer already said yes. When the payment doesn't land, today nothing
happens at all. This sweep finds those orders and sends ONE gentle reminder with
the same payment link.

Manual by default; the daily timer (services/recovery_jobs.py) runs it only
when RECOVERY_PAYMENT_ENABLED is switched on — an outbound campaign is an
explicit owner decision. The CLI defaults to a dry run; pass --send to send:

    docker compose -f docker-compose.yml -f docker-compose.vps.yml \\
        exec -T api python -m app.jobs.payment_followup            # preview only
    docker compose -f docker-compose.yml -f docker-compose.vps.yml \\
        exec -T api python -m app.jobs.payment_followup --send     # SEND live

Guardrails, because chasing money is the easiest way to annoy a good customer:
  · NEVER NAG SOMEONE WHO PAID — the hub is re-checked LIVE for every order right
    before we write anything, and a payment that landed silently is reconciled
    into our local record instead of chased. If the hub can't confirm the status,
    we say nothing: uncertainty is not a reason to ask someone for money.
  · 24h WINDOW ONLY — free-form messaging window, so no template and no
    unsolicited marketing.
  · GRACE PERIOD — at least 2h since the order; nobody is chased minutes later.
  · QUIET HOURS — nothing outside 08:00-20:00 Nairobi.
  · AI MODE ONLY — if a human took the conversation over, it's theirs.
  · ONCE PER ORDER — a redis guard keyed by the hub order id.
  · ONE MESSAGE PER CUSTOMER PER RUN — a customer with two unpaid orders gets
    ONE reminder listing both (number, amount, its own link), never two
    messages back to back (preview, 2026-10-10: two reminders to one buyer).
    Each order's guard is still claimed on its own, so neither is re-chased
    early; an order already reminded simply drops out of the list.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, or_

from app.core import money
from app.core.config import settings
from app.database import AsyncSessionLocal
# Full model set so SQLAlchemy's mapper registry is complete in a standalone
# job. Every module, not a hand-picked list: the list missed app.models.message
# and the job raised InvalidRequestError ('Message') on its first query
# (found 2026-10-05, tests/test_backfill_cli_process_db.py).
import importlib as _importlib
import pkgutil as _pkgutil

import app.models as _models

from app.models.conversation import Conversation, ConvStatus, InterceptMode
from app.models.order_event import OrderEvent
from app.routers.order_link import customer_link

for _m in _pkgutil.iter_modules(_models.__path__):
    _importlib.import_module(f"{_models.__name__}.{_m.name}")

_log = logging.getLogger("neema.payment_followup")

WINDOW_HOURS = 24        # never message outside the free-form window
GRACE_HOURS = 2          # give them room to pay before we say anything
QUIET_START, QUIET_END = 8, 20
_GUARD_TTL = 14 * 24 * 3600      # one reminder per order

# Hub payment states that mean MONEY HAS LANDED — never chase these.
PAID_STATES = {"paid", "completed", "settled", "success", "successful", "complete"}


def _nairobi_hour(now: datetime | None = None) -> int:
    return ((now or datetime.now(timezone.utc)) + timedelta(hours=3)).hour


def within_quiet_hours(now: datetime | None = None) -> bool:
    return QUIET_START <= _nairobi_hour(now) < QUIET_END


def is_paid(status: str | None) -> bool:
    """True when the hub says this order is settled. Deliberately strict: only an
    explicit paid-like state counts, so 'unpaid'/'partial'/None never reads as paid."""
    s = (status or "").strip().lower()
    return s in PAID_STATES


_REMINDER_STOP = {"delivered", "completed", "collected", "fulfilled", "cancelled", "canceled",
                  "refunded", "void", "partial", "partially_paid", "deposit"}
_REMINDER_OPEN = {"pending", "unpaid"}


def reminder_state(live: dict | None) -> str:
    if not live:
        return "unknown"
    payment = str(live.get("payment_status") or "").strip().lower()
    states = {str(live.get(key) or "").strip().lower()
              for key in ("status", "fulfillment_status", "payment_status")}
    if states & _REMINDER_STOP or is_paid(payment):
        return "closed"
    return "open" if payment in _REMINDER_OPEN else "unknown"


async def _make_redis():
    import redis.asyncio as aioredis
    try:
        r = aioredis.from_url(settings.redis_url, decode_responses=True,
                              socket_connect_timeout=5, socket_timeout=5)
        await r.ping()
        return r
    except Exception:
        _log.warning("redis unavailable — running without the once-per-order guard")
        return None


async def _conversation_for(db, order: OrderEvent) -> tuple[Conversation | None, str | None]:
    """(conversation, recipient) for an order.

    OrderEvent.wa_id is always the PHONE (orders are keyed on it so a Messenger
    buyer's order is found again on WhatsApp) — but a Meta conversation's handle
    is the PSID/IGSID. Comparing phone to PSID never matched, so every
    Meta-channel unpaid order was silently skipped. Resolve Meta conversations
    through the PERSON instead, and return the right recipient for the channel."""
    ch = order.channel or "whatsapp"
    if ch == "whatsapp":
        conv = (await db.execute(
            select(Conversation).where(Conversation.channel == ch,
                                       Conversation.wa_id == order.wa_id)
        )).scalars().first()
        return conv, (conv.wa_id if conv else None)
    if order.person_id is not None:
        conv = (await db.execute(
            select(Conversation).where(Conversation.channel == ch,
                                       Conversation.person_id == order.person_id)
        )).scalars().first()
        if conv is not None:
            return conv, (conv.external_id or conv.wa_id)
    # Fallback: the buyer's phone may ALSO have a WhatsApp thread — remind there.
    conv = (await db.execute(
        select(Conversation).where(Conversation.channel == "whatsapp",
                                   Conversation.wa_id == order.wa_id)
    )).scalars().first()
    return conv, (conv.wa_id if conv else None)


async def find_unpaid(db, redis=None) -> list[dict]:
    """Orders with a payment link, placed inside the window, still unpaid — with
    the hub re-checked live so a customer who already paid is NEVER chased."""
    from app.core import hub_client

    now = datetime.now(timezone.utc)
    fresh = now - timedelta(hours=WINDOW_HOURS)
    grace = now - timedelta(hours=GRACE_HOURS)
    orders = (await db.execute(
        select(OrderEvent).where(
            or_(OrderEvent.hub_payment_url.isnot(None),
                OrderEvent.hub_public_url.isnot(None)),
            OrderEvent.hub_order_id.isnot(None),
            OrderEvent.created_at >= fresh,
            OrderEvent.created_at <= grace,
        ).order_by(OrderEvent.created_at.desc()))).scalars().all()

    out: list[dict] = []
    for o in orders:
        if is_paid(o.payment_status):
            continue                                   # already settled locally
        if isinstance(o.state, dict) and o.state.get("link_held"):
            continue      # its total is not what they accepted — no link goes out (agent/tools)
        # LIVE re-check — the local mirror can be stale, and chasing someone who
        # has paid is worse than not chasing at all.
        live = None
        try:
            live = await hub_client.fetch_order_status(o.hub_order_id, redis)
        except Exception:
            live = None
        if live is None:
            continue                                   # can't confirm → say nothing
        if o.hub_status in _REMINDER_STOP or o.hub_fulfillment_status in _REMINDER_STOP:
            continue
        if live.get("order_number") and live["order_number"] != o.hub_order_number:
            continue
        if is_paid(live.get("payment_status")):
            # Reconcile quietly: they paid, our mirror just hadn't caught up.
            o.payment_status = "paid"
            await db.commit()
        if reminder_state(live) != "open":
            continue
        conv, recipient = await _conversation_for(db, o)
        if conv is None or recipient is None \
                or conv.intercept_mode != InterceptMode.ai \
                or conv.status != ConvStatus.open:
            continue                                   # human-handled / closed
        out.append({"order": o, "conv": conv, "to": recipient})
    return out


def compose(order: OrderEvent, name: str | None = None) -> str:
    """The reminder. Short, warm, no pressure — and the SAME link we already gave
    them, never a new one."""
    who = f" {name.split()[0]}" if name else ""
    num = f" {order.hub_order_number}" if order.hub_order_number else ""
    amount = _amount(order)
    return (
        f"Hi{who} 🙏 Just checking in on your order{num}"
        + (f" ({amount})" if amount else "") + ".\n\n"
        "Whenever you're ready, you can complete payment here:\n"
        f"{customer_link(order)}\n\n"
        "Any trouble with the link — or anything you'd like to change — just tell me."
    )


def _amount(order: OrderEvent) -> str:
    cur = order.hub_currency or order.currency or "KES"
    total = order.hub_total if order.hub_total is not None else order.subtotal
    _n = money.num(total)
    return f"{cur} {_n}" if _n else ""


def compose_many(orders: list[OrderEvent], name: str | None = None) -> str:
    """ONE reminder for all of a customer's unpaid orders. A single order reads
    exactly as compose(); two or more are listed one line each — number,
    amount, and that order's OWN link (the hub has no combined payment link,
    so each order keeps the link we already gave them)."""
    orders = [o for o in orders if o is not None]
    if len(orders) <= 1:
        return compose(orders[0], name) if orders else ""
    who = f" {name.split()[0]}" if name else ""
    lines = []
    for o in orders:
        num = o.hub_order_number or "your order"
        amount = _amount(o)
        lines.append(f"• {num}" + (f" ({amount})" if amount else "") + f": {customer_link(o)}")
    return (
        f"Hi{who} 🙏 Just checking in on your {len(orders)} orders.\n\n"
        "Whenever you're ready, you can complete payment here:\n"
        + "\n".join(lines) + "\n\n"
        "Any trouble with a link — or anything you'd like to change — just tell me."
    )


def guard_key(row: dict) -> str:
    return f"payfollow:{row['order'].hub_order_id}"


def _customer_key(row: dict) -> tuple:
    """Who this reminder reaches. The PERSON when known — one buyer on
    WhatsApp and Messenger is one customer — else the thread's recipient."""
    conv = row["conv"]
    pid = getattr(conv, "person_id", None)
    if pid is not None:
        return ("person", str(pid))
    return ("to", conv.channel or "whatsapp", str(row["to"]))


def group_by_customer(rows: list[dict]) -> list[dict]:
    """[{conv, to, orders}] — one entry per customer, in the order the first
    (newest) of their orders appears; the reminder goes to that order's
    thread."""
    groups: dict[tuple, dict] = {}
    for row in rows:
        g = groups.setdefault(_customer_key(row),
                              {"conv": row["conv"], "to": row["to"], "orders": []})
        if all(o.hub_order_id != row["order"].hub_order_id for o in g["orders"]):
            g["orders"].append(row["order"])
    return list(groups.values())


async def _handle(redis, group: dict, *, send: bool, write: bool = True) -> dict:
    """One customer: ONE message covering every order of theirs still due a
    reminder. The guard stays PER ORDER — a live send claims each order's
    key, a dry run only reads it — and an order already reminded drops out."""
    from app.models.user import User

    conv, to = group["conv"], group["to"]
    due: list[OrderEvent] = []
    for order in group["orders"]:
        if redis is not None:
            try:
                key = guard_key({"order": order})
                ok = (await redis.set(key, "1", nx=True, ex=_GUARD_TTL) if send
                      else not await redis.get(key))
                if not ok:
                    continue                       # this order was already reminded
            except Exception as exc:
                _log.warning("payment follow-up: guard unavailable for order %s (%s) — "
                             "including it", order.hub_order_id, exc)
        due.append(order)
    res = {"channel": conv.channel, "to": to,
           "order": ", ".join(str(o.hub_order_number or o.hub_order_id) for o in due),
           "amount": ", ".join(str(o.hub_total or o.subtotal or "") for o in due),
           "orders": len(due), "text": "", "sent": False, "skipped": None, "error": None}
    if not due:
        res["skipped"] = "already reminded"
        return res
    try:
        from app.services import intent as _intent
        async with AsyncSessionLocal() as _db:
            if await _intent.opted_out(_db, redis, conv, fail_closed=True):
                res["skipped"] = "customer asked not to be messaged"
                return res
    except Exception as exc:
        # Unreadable preference: no reminder on a guess (verification pass 5).
        res["skipped"] = f"opt-out preference could not be read ({exc})"
        return res
    if not write:
        return res

    name = None
    try:
        async with AsyncSessionLocal() as db:
            u = (await db.execute(select(User).where(User.wa_id == to))).scalar_one_or_none()
            name = u.name if u else None
    except Exception:
        pass

    text = compose_many(due, name)
    res["text"] = text[:300]
    if not send:
        return res

    # Plan, don't send: one row per set of orders; the dispatcher re-checks
    # the hub live and speaks.
    try:
        from app.services import actions
        from app.services.hub_events import is_quiet_hours, next_morning_utc
        ids = ",".join(str(o.hub_order_id) for o in due if o.hub_order_id)
        numbers = ", ".join(str(o.hub_order_number or o.hub_order_id) for o in due)
        async with AsyncSessionLocal() as db:
            now = datetime.now(timezone.utc)
            row, _created = await actions.plan(
                db, conversation_id=conv.id, kind="payment_reminder",
                due_at=(next_morning_utc(now) if is_quiet_hours(now) else now),
                reason=(f"Unpaid order{'s' if len(due) > 1 else ''} {numbers}: the payment "
                        "link was sent and nothing has landed — one gentle reminder with "
                        "the same link"),
                source="payment_followup", draft=text, reference=ids)
        res["sent"] = True                          # planned — the dispatcher sends
        res["planned"] = str(row.id)
    except Exception as e:
        res["error"] = f"plan failed: {str(e)[:160]}"
    return res


async def live_reminder(db, conv, action) -> tuple[str, str | None, str | None]:
    """Recheck every order before a reminder. Rebuild mixed messages from the
    remaining orders, preserving a vetted draft when every order is open."""
    key = action.dedupe_key or ""
    ids = key.removeprefix("payment:").split(",") if key.startswith("payment:") else []
    if not ids or not all(i.isascii() and i.isdigit() and 0 < len(i) <= 19 for i in ids):
        return "unknown", None, None
    from app.core import hub_client
    from app.models.user import User

    ids = list(dict.fromkeys(int(i) for i in ids))
    rows = (await db.scalars(select(OrderEvent).where(OrderEvent.hub_order_id.in_(ids)))).all()
    eligible = []
    for oid in ids:
        # Older records can mirror one checkout more than once. Prefer the
        # newest row that is still bound to the conversation being messaged.
        owned = [o for o in rows if o.hub_order_id == oid and (
            (o.person_id is not None and o.person_id == conv.person_id)
            or (o.person_id is None and conv.channel == "whatsapp" and o.wa_id == conv.wa_id))]
        if not owned:
            return "unknown", None, None
        order = max(owned, key=lambda o: o.created_at)
        if is_paid(order.payment_status) or order.hub_status in _REMINDER_STOP \
                or order.hub_fulfillment_status in _REMINDER_STOP:
            continue
        try:
            live = await hub_client.fetch_order_status(oid)  # bypass Redis for the send decision
        except Exception:
            return "unknown", None, None
        if live and live.get("order_number") and live["order_number"] != order.hub_order_number:
            return "unknown", None, None
        state = reminder_state(live)
        if state == "unknown":
            return "unknown", None, None
        if state == "open" and customer_link(order) and not (order.state or {}).get("link_held"):
            eligible.append(order)
    if not eligible:
        return "closed", None, None
    reference = ",".join(str(o.hub_order_id) for o in eligible)
    if len(eligible) == len(ids) and action.draft:
        return "open", action.draft, reference
    name = await db.scalar(select(User.name).where(User.wa_id == (conv.wa_id or conv.external_id)))
    return "open", compose_many(eligible, name), reference


async def run(send: bool, ignore_quiet_hours: bool = False, *, redis=None,
              max_drafts: int | None = None) -> dict:
    """One sweep. `redis` given → used and left open (the in-process timer);
    `max_drafts` caps how many dry-run reminders are composed (a preview)."""
    from app.services.recovery_jobs import anonymise, sample
    own_redis = redis is None
    if own_redis:
        redis = await _make_redis()
    async with AsyncSessionLocal() as db:
        rows = await find_unpaid(db, redis)
    groups = group_by_customer(rows)

    mode = "LIVE (plans the reminders; the dispatcher sends)" if send else "DRY RUN (no messages sent)"
    _log.info("── payment follow-up · %s ───────────────────────────", mode)
    _log.info("%d unpaid order(s) for %d customer(s) confirmed live with the hub "
              "(>%dh old, inside %dh, AI mode)", len(rows), len(groups), GRACE_HOURS, WINDOW_HOURS)

    if send and not ignore_quiet_hours and not within_quiet_hours():
        _log.warning("quiet hours (%02d:00-%02d:00 Nairobi) — nothing sent. "
                     "Use --ignore-quiet-hours to override.", QUIET_START, QUIET_END)
        send = False

    sent = failed = skipped = 0
    samples: list[dict] = []
    for group in groups:
        write = send or max_drafts is None or len(samples) < max_drafts
        r = await _handle(redis, group, send=send, write=write)
        if r["text"] and len(samples) < 3:
            samples.append(sample(r["channel"], r["to"], r["text"]))
        if r["skipped"]:
            skipped += 1
            tag = f"SKIP ({r['skipped']})"
        elif r["error"]:
            failed += 1
            tag = f"FAIL — {r['error']}"
        elif r["sent"]:
            sent += 1
            tag = "SENT"
        else:
            tag = "DRAFT" if r["text"] else "WOULD REMIND"
        _log.info("[%s] %-9s %s\n    order: %s (%s)\n    text : %s",
                  tag, r["channel"], anonymise(r["to"]), r["order"], r["amount"], r["text"])

    _log.info("── done: %d order(s) · %d customer(s) · %d reminded · %d skipped · %d failed ──",
              len(rows), len(groups), sent, skipped, failed)
    if own_redis and redis is not None:
        try:
            await redis.aclose()
        except Exception:
            pass
    # Candidates are CUSTOMERS (= messages), not orders: one reminder each.
    return {"candidates": len(groups), "orders": len(rows), "sent": sent, "skipped": skipped,
            "failed": failed, "would_send": 0 if send else len(groups) - skipped - failed,
            "samples": samples}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(
        description="Remind customers whose order has an unpaid payment link (<=24h).")
    ap.add_argument("--send", action="store_true",
                    help="actually send. Without this flag it only previews (dry run).")
    ap.add_argument("--ignore-quiet-hours", action="store_true",
                    help="send even outside 08:00-20:00 Nairobi time.")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    asyncio.run(run(send=args.send, ignore_quiet_hours=args.ignore_quiet_hours))

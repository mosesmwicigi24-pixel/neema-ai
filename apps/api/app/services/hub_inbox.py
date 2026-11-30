"""The hub's lifecycle events, kept until everything they call for is done.

The failures (review, 2026-11-30):

  * the webhook answered "ok" and then processed the event in an in-memory
    task — a restart, a crash or a database blip after the ack lost the event
    for good, and the hub had been told it was delivered;
  * "seen" lived in Redis and was burned BEFORE the work — a failure after it
    made the retry a "duplicate";
  * a night-time event waited in a Redis list;
  * whether the customer was told was never recorded, so a failed send was
    simply over.

So an event is a row (`models/hub_event`), committed before the webhook
answers. The worker below takes rows that still have work:

  1. EFFECT (once): the order's state, in the order things happened
     (`hub_events.apply_order_state`), and — for a payment — the exact order
     and ITS deal (`hub_events.settle_paid`). An ambiguous match is flagged
     for staff; nothing is closed on a guess.
  2. NOTIFY (until settled): the customer message, tracked apart from the
     order's state — sent / unknown / human / none. A known send failure is
     retried with back-off; an UNKNOWN outcome is reconciled against the
     delivery record before anything is sent again, and goes to a person if it
     cannot be confirmed; quiet hours wait for morning on the row itself.

Nothing here needs Redis to be correct.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

_log = logging.getLogger("neema.hubevents")

RECEIVED, DONE, FAILED = "received", "done", "failed"
LEASE_S = 300.0
BACKOFF_S = (60, 300, 900, 3600, 3600, 10800, 21600)     # then it is a person's
RECONCILE_EVERY_S = 300
RECONCILE_FOR_S = 1800          # how long an unknown send may wait for its delivery record
TICK_S = 30


def _now() -> datetime:
    return datetime.now(timezone.utc)


def event_id(event: dict) -> str:
    return str(event.get("id") or "").strip()[:160]


def _int(v):
    try:
        return int(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


async def record(db, event: dict) -> tuple[bool, bool]:
    """Put the event on disk. (recorded, new): `recorded` False means it is NOT
    safely kept and must not be acknowledged; `new` False means this id was
    already here (a redelivery)."""
    from sqlalchemy.dialects.postgresql import insert
    from app.models.hub_event import HubEventRecord
    from app.services.hub_events import occurred_at
    eid = event_id(event)
    if not eid:
        return False, False
    stmt = insert(HubEventRecord).values(
        id=eid, type=str(event.get("type") or "")[:60], payload=event,
        hub_order_id=_int(event.get("hub_order_id")),
        order_number=(str(event.get("order_number") or "").strip()[:40] or None),
        occurred_at=occurred_at(event), received_at=_now(), state=RECEIVED,
        notify="pending", attempts=0, updated_at=_now(),
    ).on_conflict_do_nothing(index_elements=["id"])
    res = await db.execute(stmt)
    await db.commit()
    return True, bool(res.rowcount)


async def _lease(db, eid: str) -> bool:
    from sqlalchemy import or_, update
    from app.models.hub_event import HubEventRecord as E
    t = _now()
    res = await db.execute(
        update(E).where(E.id == eid, E.state == RECEIVED,
                        or_(E.lease_until.is_(None), E.lease_until < t))
        .values(lease_until=t + timedelta(seconds=LEASE_S), updated_at=t))
    await db.commit()
    return bool(res.rowcount)


async def _save(db, eid: str, **fields) -> None:
    from sqlalchemy import update
    from app.models.hub_event import HubEventRecord as E
    await db.execute(update(E).where(E.id == eid).values(updated_at=_now(), **fields))
    await db.commit()


def _plain(v):
    import json
    return json.loads(json.dumps(v, default=str))


async def _already_thanked(db, row) -> bool:
    """Has another report of this same order's payment already told the
    customer (the hub and the M-Pesa reconciler both report it)?"""
    from sqlalchemy import or_, select
    from app.models.hub_event import HubEventRecord as E
    conds = []
    if row.hub_order_id:
        conds.append(E.hub_order_id == row.hub_order_id)
    if row.order_number:
        conds.append(E.order_number == row.order_number)
    if not conds:
        return False
    other = (await db.execute(select(E.id).where(
        E.id != row.id, E.type == "order.paid", or_(*conds),
        E.notify.in_(("sent", "unknown", "human"))).limit(1))).scalar_one_or_none()
    return other is not None


async def _delivery_of(db, eid: str) -> tuple[str | None, datetime | None]:
    """(delivery status, sent at) of the message this event's news went out in."""
    from sqlalchemy import select
    from app.models.message import Message
    m = (await db.execute(select(Message).where(
        Message.raw_meta["hub_event"].astext == eid)
        .order_by(Message.created_at.desc()).limit(1))).scalar_one_or_none()
    if m is None:
        return None, None
    at = m.created_at
    if at is not None and at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    d = (m.raw_meta or {}).get("delivery") if isinstance(m.raw_meta, dict) else None
    return (str((d or {}).get("status") or "") or None), at


def _retry_at(attempts: int) -> datetime | None:
    if attempts > len(BACKOFF_S):
        return None
    return _now() + timedelta(seconds=BACKOFF_S[attempts - 1])


async def process(db, redis, eid: str) -> dict:
    """Do what is left to do for one event. Safe to call any number of times,
    from any worker; never raises."""
    from app.models.hub_event import HubEventRecord as E
    from app.services import hub_events as he
    try:
        if not await _lease(db, eid):
            return {"id": eid, "skipped": "not due or held"}
        row = await db.get(E, eid)
        await db.refresh(row)
        event = dict(row.payload or {})
        etype = row.type or ""

        if etype in ("catalog.updated", "product.updated"):
            out = await he.handle_event(db, redis, event)
            await _save(db, eid, state=DONE, effect="none", notify="none", lease_until=None,
                        effect_detail=_plain(out))
            return {"id": eid, "state": DONE}

        # ── 1. the effect on the order and its deal: once ────────────────────
        effect, detail = row.effect, dict(row.effect_detail or {})
        if effect is None:
            applied = await he.apply_order_state(db, event)
            detail = {"mirrored": applied["mirrored"], "match": applied["match"]}
            if applied["stale"]:
                effect = "stale"
            else:
                effect = "applied" if applied["match"] == "exact" else (
                    "ambiguous" if applied["match"] == "ambiguous" else "no_order")
                if etype == "order.paid":
                    settled = await he.settle_paid(db, event, applied["match"], applied["order"])
                    detail["settled"] = {k: v for k, v in settled.items()}
                    if settled.get("staff"):
                        effect = "ambiguous" if settled.get("why") != "not_confirmed_full" else effect
            await _save(db, eid, effect=effect, effect_detail=_plain(detail))

        known = etype in he.CELEBRATE or etype in he.ESCALATE
        if effect == "stale" or not known:
            # older than the record, or a state-only event: nobody is told
            await _save(db, eid, state=DONE, notify="none", lease_until=None,
                        notify_detail={"why": "stale" if effect == "stale" else "state only"})
            return {"id": eid, "state": DONE, "effect": effect, "notify": "none"}

        conv = await he._conversation_for_phone(db, event.get("customer_phone") or "")

        # a payment a person must match is said once, on the thread when there is one
        staff = ((detail.get("settled") or {}).get("staff") or "")
        if staff and not detail.get("staff_told"):
            await he.staff_note(db, redis, conv, staff, title="💰 Payment needs matching")
            detail["staff_told"] = True
            await _save(db, eid, effect_detail=_plain(detail))

        # ── 2. what the customer is told: tracked apart, retried on its own ──
        notify, nd = row.notify, dict(row.notify_detail or {})
        if notify == "unknown":
            status, sent_at = await _delivery_of(db, eid)
            if status in ("sent", "delivered", "read"):
                await _save(db, eid, state=DONE, notify="sent", lease_until=None,
                            notify_detail=_plain({**nd, "reconciled": status}))
                return {"id": eid, "state": DONE, "notify": "sent", "reconciled": status}
            if status == "failed":
                notify = "pending"                 # Meta says it did not go: send it again
                nd["resend_after"] = "failed"
            elif sent_at is not None and (_now() - sent_at).total_seconds() < RECONCILE_FOR_S \
                    and conv is not None and conv.channel == "whatsapp":
                await _save(db, eid, lease_until=None,
                            next_attempt_at=_now() + timedelta(seconds=RECONCILE_EVERY_S))
                return {"id": eid, "state": RECEIVED, "notify": "unknown", "waiting": "delivery record"}
            else:
                await he._notify_agents(
                    redis, "❓ Order update — delivery not confirmed",
                    f"{row.order_number or ''} ({etype}): Neema's message may or may not have reached "
                    "the customer and it could not be confirmed. It has NOT been sent again — please "
                    "check the thread and tell them yourself if it is missing.", conv)
                await _save(db, eid, state=DONE, notify="human", lease_until=None,
                            notify_detail=_plain({**nd, "why": "delivery could not be confirmed"}))
                return {"id": eid, "state": DONE, "notify": "human"}

        if conv is None:
            await he._notify_agents(redis, "Hub event — no conversation",
                                    f"{etype} for {row.order_number or '?'} "
                                    f"({event.get('customer_phone') or 'no phone'}) — "
                                    "no matching customer thread.")
            await _save(db, eid, state=DONE, notify="human", lease_until=None,
                        notify_detail={"why": "no_conversation"})
            return {"id": eid, "state": DONE, "notify": "human", "why": "no_conversation"}

        if etype in he.ESCALATE:
            await he._escalate(db, redis, conv, event)
            await _save(db, eid, state=DONE, notify="human", lease_until=None,
                        notify_detail={"why": "escalated"})
            return {"id": eid, "state": DONE, "notify": "human"}

        if etype == "order.paid" and await _already_thanked(db, row):
            await _save(db, eid, state=DONE, notify="none", lease_until=None,
                        notify_detail={"why": "already thanked for this order"})
            return {"id": eid, "state": DONE, "notify": "none"}

        out = await he._celebrate(db, redis, conv, event, durable=True)
        if out.get("deferred"):
            await _save(db, eid, lease_until=None, next_attempt_at=he.next_morning_utc(),
                        notify_detail=_plain({**nd, "deferred": out["deferred"]}))
            return {"id": eid, "state": RECEIVED, "notify": "pending", "deferred": out["deferred"]}
        sent = out.get("sent")
        if sent in ("freeform", "template"):
            await _save(db, eid, state=DONE, notify="sent", lease_until=None,
                        notify_detail=_plain({**nd, "mode": sent}))
            return {"id": eid, "state": DONE, "notify": "sent", "mode": sent}
        if sent == "unknown":
            await _save(db, eid, notify="unknown", lease_until=None,
                        next_attempt_at=_now() + timedelta(seconds=RECONCILE_EVERY_S),
                        notify_detail=_plain({**nd, "mode": "unknown"}))
            return {"id": eid, "state": RECEIVED, "notify": "unknown"}
        if sent == "notified_human":
            await _save(db, eid, state=DONE, notify="human", lease_until=None,
                        notify_detail=_plain({**nd, "why": out.get("reason") or "a person was asked"}))
            return {"id": eid, "state": DONE, "notify": "human"}
        # nothing went and nobody was asked (the message could not be composed)
        raise RuntimeError(f"not sent: {out.get('reason') or out}")
    except Exception as exc:
        return await _failed(db, redis, eid, exc)


async def _failed(db, redis, eid: str, exc: Exception) -> dict:
    """A step failed in a way that may pass: try again later, with back-off;
    when the tries run out, a person is told exactly what is left."""
    from app.models.hub_event import HubEventRecord as E
    from app.services import hub_events as he
    _log.warning("hub event %s: %s — will retry", eid, exc)
    try:
        try:
            await db.rollback()
        except Exception:
            pass
        row = await db.get(E, eid)
        if row is None:
            return {"id": eid, "error": str(exc)[:200]}
        await db.refresh(row)
        attempts = (row.attempts or 0) + 1
        nxt = _retry_at(attempts)
        why = f"{type(exc).__name__}: {exc}"[:500]
        if nxt is not None:
            await _save(db, eid, attempts=attempts, next_attempt_at=nxt, lease_until=None, last_error=why)
            return {"id": eid, "state": RECEIVED, "retry_at": nxt.isoformat(), "error": why}
        left = ("the order's state was not updated" if row.effect is None
                else "the customer was not told")
        await he._notify_agents(
            redis, "⚠️ Hub event could not be completed",
            f"{row.type} for {row.order_number or '?'}: {left} after {attempts} tries ({why[:80]}). "
            "Please handle it by hand.")
        await _save(db, eid, state=FAILED, attempts=attempts, lease_until=None, last_error=why,
                    notify=("failed" if row.effect is not None else row.notify))
        return {"id": eid, "state": FAILED, "error": why}
    except Exception:
        _log.error("hub event %s: failure could not be recorded", eid, exc_info=True)
        return {"id": eid, "error": str(exc)[:200]}


async def due_ids(db, limit: int = 20) -> list[str]:
    from sqlalchemy import or_, select
    from app.models.hub_event import HubEventRecord as E
    t = _now()
    return list((await db.execute(
        select(E.id).where(E.state == RECEIVED,
                           or_(E.next_attempt_at.is_(None), E.next_attempt_at <= t),
                           or_(E.lease_until.is_(None), E.lease_until < t))
        .order_by(E.received_at.asc()).limit(limit))).scalars().all())


async def run_due(redis, limit: int = 20) -> int:
    """One pass over the events that still have work. Each in its own session."""
    from app.database import AsyncSessionLocal
    async with AsyncSessionLocal() as db:
        ids = await due_ids(db, limit)
    n = 0
    for eid in ids:
        try:
            async with AsyncSessionLocal() as db:
                await process(db, redis, eid)
            n += 1
        except Exception:
            _log.warning("hub event %s: pass failed", eid, exc_info=True)
    return n


async def loop(redis) -> None:
    """Runs for the life of the process. The lease on each row makes it safe
    for every worker to run it."""
    from app.core.config import settings
    while True:
        try:
            await asyncio.sleep(TICK_S)
            if not settings.hub_events_secret:
                continue
            await run_due(redis)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            _log.warning("hub inbox tick failed: %s", exc)


async def counts(db) -> dict:
    """How the inbox stands — counts only (for the health page and ops)."""
    from sqlalchemy import func, select
    from app.models.hub_event import HubEventRecord as E
    rows = (await db.execute(select(E.state, E.notify, func.count()).group_by(E.state, E.notify))).all()
    out = {"waiting": 0, "failed": 0, "done": 0, "notify": {}}
    for state, notify, n in rows:
        key = {RECEIVED: "waiting", FAILED: "failed", DONE: "done"}.get(state, "waiting")
        out[key] += n
        out["notify"][notify] = out["notify"].get(notify, 0) + n
    return out

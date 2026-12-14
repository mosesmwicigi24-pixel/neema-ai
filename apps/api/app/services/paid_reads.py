"""The one paid read of an unknown video, reserved before any provider is
called (owner, 2026-12-14).

    claim(sha)        → "go"     this caller does the paid read (budget reserved)
                        "wait"   another caller is reading this file now: share it
                        "done"   it has been read: answer from the library
                        "defer"  no verified budget (or the outcome of an earlier
                                 attempt is still unknown): pay for nothing now
    begin(sha, step)  a paid step is about to call its provider
    finish_step(…)    its result, kept on the job so a retry resumes after it
    settle(sha, ok)   reserved money becomes spent (or is released when no
                      provider was ever called)

The money is reserved in ONE conditional UPDATE on the day's row, so two
readers can never take the last of a budget twice. Nothing here fails open:
a database that cannot confirm the reservation defers the read.

A step that BEGAN and never finished has an unknown outcome — the provider
may have been paid. Its money is never released; once the job's lease has
run out the step is counted as spent, and the read may be tried again only
if a fresh reservation succeeds and the attempt count allows it.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert

from app.core.config import settings
from app.models.product_record import PaidReadBudget, PaidReadJob

_log = logging.getLogger("neema.paid_reads")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def day_of(now: datetime | None = None) -> str:
    return (now or _now()).strftime("%Y%m%d")


def cost() -> Decimal:
    return Decimal(str(settings.video_read_cost_usd or 0)).quantize(Decimal("0.0001"))


def cap() -> Decimal:
    if float(settings.video_read_budget_usd or 0) > 0:
        return Decimal(str(settings.video_read_budget_usd)).quantize(Decimal("0.0001"))
    return (cost() * int(settings.video_read_daily_cap or 0)).quantize(Decimal("0.0001"))


async def reserve(db, amount: Decimal, *, now: datetime | None = None) -> bool:
    """Take `amount` from today's budget, or refuse. Atomic."""
    if amount <= 0:
        return True
    day = day_of(now)
    limit = cap()
    if limit <= 0:
        return False
    await db.execute(insert(PaidReadBudget).values(day=day, cap_usd=limit, reserved_usd=0, spent_usd=0)
                     .on_conflict_do_nothing(index_elements=["day"]))
    # The cap is re-read from settings each time: lowering it takes effect now.
    res = await db.execute(
        update(PaidReadBudget)
        .where(PaidReadBudget.day == day,
               PaidReadBudget.reserved_usd + PaidReadBudget.spent_usd + amount <= limit)
        .values(reserved_usd=PaidReadBudget.reserved_usd + amount, cap_usd=limit, updated_at=_now()))
    return (res.rowcount or 0) == 1


async def _move(db, day: str, amount: Decimal, *, spent: bool) -> None:
    if amount <= 0 or not day:
        return
    vals = {"reserved_usd": PaidReadBudget.reserved_usd - amount, "updated_at": _now()}
    if spent:
        vals["spent_usd"] = PaidReadBudget.spent_usd + amount
    await db.execute(update(PaidReadBudget).where(PaidReadBudget.day == day).values(**vals))


async def claim(db, sha256: str, *, now: datetime | None = None) -> str:
    """Decide what this caller may do about the file `sha256`. Commits."""
    now = now or _now()
    lease = timedelta(seconds=int(settings.video_read_lease_seconds or 120))
    await db.execute(insert(PaidReadJob).values(
        sha256=sha256, status="new", steps={}, attempts=0, reserved_usd=0,
        created_at=now, updated_at=now).on_conflict_do_nothing(index_elements=["sha256"]))
    job = (await db.execute(select(PaidReadJob).where(PaidReadJob.sha256 == sha256)
                            .with_for_update().execution_options(populate_existing=True))).scalar_one()
    lease_until = job.lease_until if job.lease_until is None or job.lease_until.tzinfo else \
        job.lease_until.replace(tzinfo=timezone.utc)
    if job.status == "done":
        await db.commit()
        return "done"
    if job.status in ("running", "reserved") and lease_until and lease_until > now:
        await db.commit()
        return "wait"
    if job.status in ("running", "reserved"):
        # The lease ran out mid-read (a restart, a crash). Reconcile before
        # anything is paid again: a begun step's outcome is unknown, so its
        # money counts as spent, never released.
        steps = dict(job.steps or {})
        unknown = [k for k, v in steps.items() if isinstance(v, dict) and v.get("state") == "begun"]
        for k in unknown:
            steps[k] = {**steps[k], "state": "uncertain"}
        await _move(db, job.budget_day, Decimal(job.reserved_usd or 0), spent=True)
        job.reserved_usd = 0
        job.steps = steps
        job.status = "uncertain" if unknown else "failed"
        job.updated_at = now
    if job.attempts >= int(settings.video_read_max_attempts or 1):
        job.status = "deferred"
        job.error = "attempts exhausted"
        job.updated_at = now
        await db.commit()
        return "defer"
    try:
        ok = await reserve(db, cost(), now=now)
    except Exception as exc:
        _log.warning("paid read budget could not be verified: %s", exc)
        await db.rollback()
        return "defer"
    if not ok:
        job.status = "deferred" if job.status in ("new", "deferred") else job.status
        job.error = "budget"
        job.updated_at = now
        await db.commit()
        return "defer"
    job.status = "running"
    job.attempts = int(job.attempts or 0) + 1
    job.reserved_usd = cost()
    job.budget_day = day_of(now)
    job.lease_until = now + lease
    job.error = None
    job.updated_at = now
    await db.commit()
    return "go"


async def steps(db, sha256: str) -> dict:
    job = (await db.execute(select(PaidReadJob).where(PaidReadJob.sha256 == sha256)
                            .execution_options(populate_existing=True))).scalar_one_or_none()
    return dict(job.steps or {}) if job is not None else {}


async def _set_step(db, sha256: str, name: str, value: dict) -> None:
    # jsonb_set keeps concurrent steps of one job from overwriting each other
    await db.execute(text(
        "UPDATE paid_read_jobs SET steps = jsonb_set(coalesce(steps, '{}'::jsonb), :path, "
        "CAST(:val AS jsonb), true), updated_at = now() WHERE sha256 = :sha"),
        {"path": [name], "val": json.dumps(value), "sha": sha256})
    await db.commit()


async def begin(db, sha256: str, name: str) -> None:
    await _set_step(db, sha256, name, {"state": "begun", "at": _now().isoformat()})


async def finish_step(db, sha256: str, name: str, result: dict) -> None:
    await _set_step(db, sha256, name, {"state": "done", "result": result, "at": _now().isoformat()})


async def settle(db, sha256: str, *, ok: bool, paid: bool = True) -> None:
    """The read is over. `paid`: whether any provider was called — money
    reserved for a read that never called one is released."""
    job = (await db.execute(select(PaidReadJob).where(PaidReadJob.sha256 == sha256)
                            .with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
    if job is None:
        return
    await _move(db, job.budget_day, Decimal(job.reserved_usd or 0), spent=paid)
    job.reserved_usd = 0
    job.status = "done" if ok else "failed"
    job.lease_until = None
    job.updated_at = _now()
    await db.commit()


async def budget_view(db, now: datetime | None = None) -> dict:
    row = await db.get(PaidReadBudget, day_of(now))
    return {"day": day_of(now), "cap_usd": float(cap()),
            "reserved_usd": float(row.reserved_usd) if row else 0.0,
            "spent_usd": float(row.spent_usd) if row else 0.0}

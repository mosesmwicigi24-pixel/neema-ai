import os

from fastapi import APIRouter, Request

router = APIRouter()


@router.get("/health")
async def health(request: Request):
    """Liveness, the running commit, and — the part that matters — whether
    Neema can still ANSWER.

    The account once ran out of credit and every turn failed for days: inbound
    messages kept arriving, the inbox looked busy, and the only trace was an
    ERROR line nobody was grepping (see services/agent_health.py). The failure
    reason has been recorded ever since, but only the 08:00 standup read it, so
    "why is Neema not replying?" still needed SSH. Now it is one curl.

    Deliberately COARSE: the kind of failure (credit / auth / model / rate) and
    how many, never the raw provider error, the customer's number, or anything
    else from the record — this endpoint is public.
    """
    out = {
        # version = the git sha baked into the image at build time (deploy.yml
        # passes GIT_SHA). Empty on local/dev builds. This is how we tell WHICH
        # commit the box is actually running — the box pulls :latest on a timer,
        # so "did the deploy land?" was unanswerable before this field.
        "status": "ok",
        "version": os.environ.get("GIT_SHA", ""),
    }
    # Best-effort by construction: monitoring must never break the thing it
    # monitors, so any failure to READ the health state leaves the payload as-is.
    try:
        from app.services.agent_health import ACTIONABLE, read_turn_failures
        failures = await read_turn_failures(getattr(request.app.state, "redis", None))
        if failures:
            kind = failures.get("kind") or "other"
            out["agent"] = {
                "replies": "failing",
                "kind": kind,
                "failed_last_hour": failures.get("count", 0),
                # the bit an operator acts on: does this clear itself, or does
                # someone have to go and fix billing/keys?
                "needs_a_human": kind in ACTIONABLE,
            }
        else:
            out["agent"] = {"replies": "ok"}
    except Exception:
        pass
    # ARE MESSAGES STILL ARRIVING? (2026-11-07): twice the owner reported
    # "no new inbound chats" and nothing outside the box could say when the
    # last customer message landed. Per channel: when, and how many in the
    # rolling hour — a name, a time, a count; never a number or a text.
    try:
        from app.services import inbound_health
        out["inbound"] = await inbound_health.read(getattr(request.app.state, "redis", None))
    except Exception:
        pass
    # CAN NEEMA STILL PLACE AN ORDER? (2026-10-05): the hub refused every
    # order for six weeks and nothing said so. The last probe / order outcome,
    # coarse only — never the token, the URL or the hub's reply.
    try:
        from app.services import hub_health
        out["hub_orders"] = hub_health.health_view(
            await hub_health.read(getattr(request.app.state, "redis", None)))
    except Exception:
        pass
    # Catalogue photos that show another kind of item than their product
    # (services/catalog_photo_guard): the product, which photo, what it shows.
    try:
        from app.services import catalog_photo_guard
        out["catalog_photos"] = await catalog_photo_guard.health_view(
            getattr(request.app.state, "redis", None))
    except Exception:
        pass
    # THE GATE BEFORE POSTING (owner, 2026-09-25): what the reviewer did today
    # — replies passed, rewritten once, held back for a colleague.
    try:
        from app.agent.review import read_verdicts, verdict_view
        out["review"] = verdict_view(await read_verdicts(getattr(request.app.state, "redis", None)))
    except Exception:
        pass
    # THE CONVERSATION BUDGET (owner, 2026-11-04): what it WOULD have done
    # today, record-only.
    try:
        from app.agent.conversation_budget import read_tally
        from app.core.config import settings as _s
        out["pacing_budget"] = {"mode": _s.pacing_budget_mode,
                                **await read_tally(getattr(request.app.state, "redis", None))}
    except Exception:
        pass
    # WHERE THE MONEY WENT (owner, 2026-09-26): today's spend against the
    # rungs, by purpose and by model — every model call is metered.
    try:
        from app.services.ai_budget import read_breakdown
        spend = await read_breakdown(getattr(request.app.state, "redis", None))
        if spend:
            # How long cached prompts waited between uses, per purpose — the
            # evidence for (or against) a longer cache TTL.
            try:
                from app.services.cache_gaps import read_gaps
                gaps = await read_gaps(getattr(request.app.state, "redis", None))
                if gaps:
                    spend["cache_gaps"] = gaps
            except Exception:
                pass
            out["spend"] = spend
    except Exception:
        pass
    # PACING (owner, 2026-09-26): chat volume today — economy turns, threads
    # cooled, messages silenced, cool-offs lifted by a buying signal, duplicates.
    try:
        from app.agent.cooling import read_tally as _cool_tally
        c = await _cool_tally(getattr(request.app.state, "redis", None))
        out["cooling"] = {"economy": c.get("economy", 0), "cooled": c.get("cooled", 0),
                          "deferred": c.get("deferred", 0), "question": c.get("question", 0),
                          "silenced": c.get("silenced", 0), "lifted": c.get("lifted", 0),
                          "duplicate": c.get("duplicate", 0)}
    except Exception:
        pass
    # WHERE EACH FACT COMES FROM (owner, 2026-11-16): hub or Neema's own copy,
    # and how fresh the hub copy in hand is.
    try:
        from app.services import sources as _sources
        out["sources"] = await _sources.read(getattr(request.app.state, "redis", None))
    except Exception:
        pass
    # THE KES PRICE IS THE TRUTH (owner, 2026-10-02): the hub rows whose own
    # USD disagrees with KES / rate — Neema quotes KES / rate past 5%, and the
    # team fixes the hub. Cached an hour.
    try:
        from app.services.price_audit import health_summary as _prices_summary
        out["prices"] = await _prices_summary(getattr(request.app.state, "redis", None))
    except Exception:
        pass
    # WE SELL CHURCH GOODS ONLY (owner, 2026-09-25): what the guard did today
    # — asks for other goods declined, threads paused, silenced, lifted.
    try:
        from app.agent.domain import read_tally
        g = await read_tally(getattr(request.app.state, "redis", None))
        out["guard"] = {"declined": g.get("declined", 0), "paused": g.get("paused", 0),
                        "silenced": g.get("silenced", 0), "lifted": g.get("lifted", 0),
                        "noted": g.get("noted", 0)}
    except Exception:
        pass
    # OUTBOUND COMMUNICATION, the shadow week (2026-11-06): what the dispatcher
    # decided today and yesterday and how many rows wait for a person — counts
    # only, so the week can be read from one curl.
    try:
        from app.services import outreach_log as _ol
        out["outreach"] = await _ol.health_view(getattr(request.app.state, "redis", None))
    except Exception:
        pass
    # RECOVERY SWEEPS (2026-10-10): which daily jobs are switched on and
    # what their last runs did — counts only, never a handle or a message.
    try:
        from app.services.recovery_jobs import health_view as _recovery_view
        out["recovery_jobs"] = await _recovery_view(getattr(request.app.state, "redis", None))
    except Exception:
        pass
    # Commitments the team owes customers (open availability checks): how
    # many, how many overdue or unowned, the oldest — counts only.
    try:
        from app.services.commitments import health_view as _commitments_view
        out["commitments"] = await _commitments_view()
    except Exception:
        pass
    return out

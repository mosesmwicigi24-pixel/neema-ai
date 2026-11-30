"""POST /api/hub/events — the hub tells Neema what happened to her orders.

HMAC-verified (X-Hub-Events-Signature: sha256=<hexdigest of raw body with
HUB_EVENTS_SECRET>), idempotent on event id. The event is committed to
`hub_event_inbox` BEFORE the 200 (a failure to record answers 503, so the hub
retries); the work then runs in the background and, if that is interrupted,
from the inbox loop (services/hub_inbox). INERT (503) until the secret is
configured — deploys dark.

Payload: {"id": "...", "type": "order.paid", "order_number": "...",
          "customer_phone": "+2547...", "amount": 12000, "currency": "KES",
          "tracking": "...", "items": [...]}  — see docs/AGENTIC_PARTNER_PLAN.md.
"""
import asyncio
import hashlib
import hmac
import json
import logging

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from app.core.config import settings

router = APIRouter()
_log = logging.getLogger("neema.hubevents")

_bg: set = set()


def _valid_signature(raw: bytes, header: str | None) -> bool:
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(settings.hub_events_secret.encode(), raw,
                        hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.split("=", 1)[1])


@router.post("/events")
async def receive_event(request: Request):
    if not settings.hub_events_secret:
        return Response(status_code=503)          # phase not enabled yet
    raw = await request.body()
    if not _valid_signature(raw, request.headers.get("x-hub-events-signature")):
        _log.warning("hub event rejected: bad signature")
        return Response(status_code=403)
    try:
        event = json.loads(raw)
    except Exception:
        return JSONResponse({"ok": False, "reason": "bad_json"}, status_code=422)

    redis = getattr(request.app.state, "redis", None)

    # ON DISK BEFORE THE ANSWER (services/hub_inbox): "ok" used to be sent and
    # the event then handled in an in-memory task — a restart after the ack
    # lost it, and the hub had been told it was delivered. Now the hub hears
    # "ok" only once the event is committed; anything else is a 503 it retries.
    from app.database import AsyncSessionLocal
    from app.services import hub_inbox
    if not hub_inbox.event_id(event):
        # nothing to key it on: handled as before, best-effort (catalogue pings)
        return await _process_unkeyed(event, redis)
    try:
        async with AsyncSessionLocal() as db:
            recorded, new = await hub_inbox.record(db, event)
    except Exception as exc:
        _log.error("hub event %s could not be recorded: %s", event.get("id"), exc)
        recorded, new = False, False
    if not recorded:
        return JSONResponse({"ok": False, "reason": "not_recorded"}, status_code=503)
    if redis is not None:
        try:
            from datetime import datetime, timezone
            from app.services.hub_events import LAST_EVENT_KEY
            await redis.set(LAST_EVENT_KEY, datetime.now(timezone.utc).isoformat(), ex=30 * 86400)
        except Exception:
            pass

    async def _process():
        try:
            async with AsyncSessionLocal() as db:
                out = await hub_inbox.process(db, redis, hub_inbox.event_id(event))
            _log.info("hub event %s (%s) → %s", event.get("id"), event.get("type"), out)
        except Exception as exc:
            # it is on disk: the inbox loop takes it from here
            _log.warning("hub event %s: first pass failed (%s) — the inbox will retry", event.get("id"), exc)

    task = asyncio.create_task(_process())
    _bg.add(task)
    task.add_done_callback(_bg.discard)
    return JSONResponse({"ok": True, "recorded": True, "duplicate": not new})


async def _process_unkeyed(event: dict, redis):
    async def _run():
        from app.database import AsyncSessionLocal
        from app.services import hub_events as svc
        try:
            async with AsyncSessionLocal() as db:
                out = await svc.handle_event(db, redis, event)
            _log.info("hub event (no id, %s) → %s", event.get("type"), out)
        except Exception as exc:
            _log.exception("hub event processing failed: %s", exc)

    task = asyncio.create_task(_run())
    _bg.add(task)
    task.add_done_callback(_bg.discard)
    return JSONResponse({"ok": True, "recorded": False})

"""The Activity Log panel's journey ledger — person-scoped, newest first.

The endpoint aggregates what the system already records (pickups, planned
check-ins, deals + promises, orders, calls) instead of only intercepts, so a
conversation that was never escalated still shows its journey.
"""
import asyncio
import types
import uuid
from datetime import datetime, timezone
from decimal import Decimal

from app.models.intercept import InterceptAction
from app.routers.admin import get_conversation_activity


class _Res:
    def __init__(self, payload):
        self._p = payload

    def scalar_one_or_none(self):
        return self._p

    def scalars(self):
        return types.SimpleNamespace(all=lambda: self._p)

    def all(self):
        return self._p


class _SeqDB:
    """Returns queued results in the order the endpoint issues its queries."""

    def __init__(self, results):
        self._results = list(results)

    async def execute(self, *a, **k):
        return _Res(self._results.pop(0))


def _ts(h):
    return datetime(2026, 8, 15, h, 0, tzinfo=timezone.utc)


def _world():
    conv_id = uuid.uuid4()
    sibling_id = uuid.uuid4()
    person_id = uuid.uuid4()
    conv = types.SimpleNamespace(id=conv_id, person_id=person_id, wa_id="254700000001")
    icpt = types.SimpleNamespace(
        id=uuid.uuid4(), conversation_id=conv_id, action=InterceptAction.escalated, agent_id=None,
        note="customer asked for a human", created_at=_ts(9))
    act = types.SimpleNamespace(
        id=uuid.uuid4(), conversation_id=conv_id, status="planned", kind="customer_promise",
        reason="they said next Sunday", due_at=_ts(18),
        created_at=_ts(10), updated_at=_ts(10))
    deal = types.SimpleNamespace(
        id=uuid.uuid4(), conversation_id=None, title="4 altar cloths", stage="qualified", status="open",
        next_action={"kind": "customer_promise", "note": "they said: next sunday"},
        created_at=_ts(8), updated_at=_ts(11))
    order = types.SimpleNamespace(
        id="254700000001_1", items=[{"name": "Tray"}], subtotal=Decimal("2500"),
        currency="KES", status="open", payment_status="unpaid", created_at=_ts(12),
        hub_order_id=731, hub_order_number="POS-731")
    call = types.SimpleNamespace(
        id=uuid.uuid4(), status="missed", answered_at=None, ended_at=None,
        started_at=_ts(13), agent_id=None)
    # The agent's own step (2026-08-19): every tool call is part of the journey.
    step = types.SimpleNamespace(
        id=uuid.uuid4(), conversation_id=conv_id, summary="Searched the catalogue",
        detail="“tray” → 2 result(s)", created_at=_ts(14))
    check = types.SimpleNamespace(
        id=uuid.uuid4(), conversation_id=sibling_id, summary="Asked the team to confirm availability",
        detail="Check whether the blue stole is available", created_at=_ts(15))
    # Query order: conv → sibling ids → intercepts → actions → deals → orders
    # → agent steps → calls
    db = _SeqDB([conv, [(conv_id,), (sibling_id,)], [icpt], [act], [deal], [order], [step, check], [call]])
    return conv_id, sibling_id, db


def test_activity_aggregates_every_journey_source():
    conv_id, _, db = _world()
    out = asyncio.run(get_conversation_activity(str(conv_id), db=db, agent=types.SimpleNamespace(is_superuser=True)))
    kinds = {e["kind"] for e in out["events"]}
    assert {"escalated", "checkin_planned", "deal", "promise", "order", "call",
            "tool"} <= kinds
    step = next(e for e in out["events"] if e["label"] == "Searched the catalogue")
    assert "2 result(s)" in step["detail"]


def test_activity_is_newest_first_and_labels_read_like_english():
    conv_id, _, db = _world()
    events = asyncio.run(
        get_conversation_activity(str(conv_id), db=db, agent=types.SimpleNamespace(is_superuser=True)))["events"]
    ats = [e["at"] for e in events]
    assert ats == sorted(ats, reverse=True)
    by_kind = {e["kind"]: e for e in events}
    assert "KES 2,500" in by_kind["order"]["detail"]
    assert by_kind["order"]["hub_order_id"] == 731
    assert by_kind["order"]["hub_order_number"] == "POS-731"
    assert by_kind["promise"]["label"] == "Customer promised"
    assert by_kind["checkin_planned"]["label"].startswith("Check-in planned")
    assert "Escalated" in by_kind["escalated"]["label"]
    assert by_kind["call"]["label"] == "Missed call"   # the words the Calls view uses


def test_customer_activity_links_only_a_recorded_source_chat():
    conv_id, sibling_id, db = _world()
    events = asyncio.run(get_conversation_activity(
        str(conv_id), db=db, agent=types.SimpleNamespace(is_superuser=True), level="customer",
    ))["events"]
    by_kind = {e["kind"]: e for e in events}
    assert by_kind["tool"]["label"] == "Asked the team to confirm availability"
    assert by_kind["tool"]["actor"] == "neema"
    assert by_kind["tool"]["source_conversation_id"] == str(sibling_id)
    assert by_kind["escalated"]["source_conversation_id"] == str(conv_id)
    assert by_kind["deal"]["source_conversation_id"] is None
    assert "source_conversation_id" not in by_kind["order"]
    assert "source_conversation_id" not in by_kind["call"]
    assert all(e["level"] == "customer" for e in events)


def test_activity_404s_on_a_missing_conversation():
    from fastapi import HTTPException
    db = _SeqDB([None])
    try:
        asyncio.run(get_conversation_activity(str(uuid.uuid4()), db=db, agent=types.SimpleNamespace(is_superuser=True)))
        raise AssertionError("expected 404")
    except HTTPException as e:
        assert e.status_code == 404

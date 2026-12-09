"""Staff-only evidence for replies. Hub still decides order state."""

from typing import Any
from uuid import UUID

from sqlalchemy import or_, select

from app.models.message import Message, MsgDirection, MsgSender
from app.services.order_milestones import milestones

KEY = "follow_up_evidence"
HUB_EVENTS = {
    "order.paid": "Payment confirmed",
    "order.production_started": "Hub reported a production update",
    "order.shipped": "Shipped",
    "order.delivered": "Hub reported a fulfilment update",
}
_MILESTONE_LABELS = {"paid": "Payment confirmed", "production": "In production",
                     "pickup": "Ready for collection", "shipped": "Dispatched", "delivered": "Delivered"}


def order_check(order_id: int, result: dict) -> dict:
    # Store status fields only, separate from the payment URL, totals and
    # other tool output. Use the order actually checked during this turn.
    statuses = {key: str(result[key])[:60] for key in (
        "status", "payment_status", "fulfillment_status",
    ) if result.get(key) and result.get("live") is not False}
    entry: dict[str, Any] = {
        "id": order_id,
        "number": str(result.get("order_number") or "")[:80],
        "available": bool(statuses),
        "checked_at": result.get("checked_at"),
        "update": " · ".join(_MILESTONE_LABELS[k] for k in _MILESTONE_LABELS if k in milestones(result))
        or "Order record found",
        **statuses,
    }
    if result.get("last_confirmed"):
        entry["last_confirmed"] = [
            {"at": item["checked_at"], "update": _MILESTONE_LABELS[key]}
            for item in result["last_confirmed"] for key in milestones(item)
        ]
    return entry


def stamp(question_ids=None, *, hub=None, team=None):
    if not (hub or team):
        return {}
    return {KEY: {
        "question_ids": [str(value) for value in (question_ids or [])][-20:],
        "hub": hub,
        "team": team,
    }}


def _uuid(value) -> UUID | None:
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None


def _message(row: Message) -> dict:
    return {"id": str(row.id), "text": row.text or row.media_caption or "",
            "media_type": row.media_type, "at": row.created_at.isoformat()}


def _payload(row: Message) -> dict:
    meta = row.raw_meta or {}
    return meta.get(KEY) or {}


async def latest_customer_message(db, conv_id):
    return (await db.scalars(
        select(Message).where(Message.conversation_id == conv_id,
                              Message.direction == MsgDirection.inbound,
                              Message.sender == MsgSender.user)
        .order_by(Message.created_at.desc(), Message.id.desc()).limit(1)
    )).first()


async def view(db, conv_id, *, show_orders):
    latest = await latest_customer_message(db, conv_id)
    matches = [Message.raw_meta[KEY]["team"].astext.is_not(None)]
    if show_orders:
        matches.extend([
            Message.raw_meta[KEY]["hub"].astext.is_not(None),
            (Message.raw_meta["source"].astext == "hub_events")
            & Message.raw_meta["action_kind"].astext.in_(HUB_EVENTS),
        ])
    replies = (await db.scalars(
        select(Message).where(Message.conversation_id == conv_id,
                              Message.direction == MsgDirection.outbound,
                              Message.sender == MsgSender.ai, or_(*matches))
        .order_by(Message.created_at.desc(), Message.id.desc()).limit(12)
    )).all()
    question_ids = {_uuid(value) for reply in replies
                    for value in _payload(reply).get("question_ids", [])} - {None}
    questions = {}
    if question_ids:
        rows = (await db.scalars(select(Message).where(
            Message.conversation_id == conv_id, Message.direction == MsgDirection.inbound,
            Message.sender == MsgSender.user, Message.id.in_(question_ids),
        ).order_by(Message.created_at, Message.id))).all()
        questions = {str(row.id): row for row in rows}
    exchanges = []
    linked = set()
    for reply in replies:
        meta = reply.raw_meta or {}
        evidence = _payload(reply)
        hub = evidence.get("hub") if show_orders else None
        if show_orders and not hub and meta.get("source") == "hub_events":
            label = HUB_EVENTS.get(meta.get("action_kind"))
            if label:
                hub = {"id": meta.get("hub_order_id"), "number": meta.get("reference"),
                       "available": True, "update": label}
        ids = set(evidence.get("question_ids", []))
        # A deleted, cross-thread or later message cannot back this reply.
        context = [row for mid, row in questions.items()
                   if mid in ids and row.created_at <= reply.created_at]
        linked.update(str(row.id) for row in context)
        delivery = (meta.get("delivery") or {}).get("status")
        exchanges.append({
            "questions": [_message(row) for row in context],
            "hub": hub, "team": evidence.get("team"),
            "reply": _message(reply) | {"delivery": delivery},
            "kind": "hub_update" if meta.get("source") == "hub_events" else
                    "team" if evidence.get("team") else "reply",
        })
    return {"latest_customer": _message(latest) if latest and str(latest.id) not in linked else None,
            "exchanges": exchanges}

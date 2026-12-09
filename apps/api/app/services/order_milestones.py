"""Customer-facing meaning of Hub status fields and lifecycle events."""

import re
from datetime import datetime
from zoneinfo import ZoneInfo

PAID = frozenset({"paid", "completed", "settled", "success", "successful", "complete"})
SHIP = frozenset({"shipped", "dispatched", "in_transit"})


def milestones(order: dict) -> frozenset[str]:
    if order.get("live") is False or order.get("found") is False:
        return frozenset()
    status = str(order.get("status") or "").strip().lower()
    payment = str(order.get("payment_status") or "").strip().lower()
    fulfillment = str(order.get("fulfillment_status") or "").strip().lower()
    confirmed = set()
    if payment in PAID:
        confirmed.add("paid")
    if status == "cancelled":
        return frozenset(confirmed)
    if fulfillment in {"in_production", "production_started"}:
        confirmed.add("production")
    if fulfillment in {"ready_for_pickup", "ready_for_collection"}:
        confirmed.add("pickup")
    if status == "delivered" or fulfillment == "delivered":
        confirmed.add("delivered")
    elif status in SHIP or fulfillment in SHIP:
        confirmed.add("shipped")
    return frozenset(confirmed)


EVENT_MILESTONE = {
    "order.production_started": "production",
    "order.shipped": "shipped",
    "order.delivered": "delivered",
}


def confirms_event(event: dict) -> bool:
    needed = EVENT_MILESTONE.get(event.get("type"))
    return needed is None or needed in milestones(event)


def customer_id(value) -> int | None:
    text = str(value or "")
    if not (text.isascii() and text.isdigit() and 0 < len(text) <= 19):
        return None
    return int(text) or None


def last_confirmed(state: dict) -> list[dict]:
    """Persisted Hub evidence. Each milestone keeps its own observation time."""
    fields = {"status": "status", "payment": "payment_status", "fulfillment": "fulfillment_status"}
    seen = state.get("hub_seen") or {}
    if not isinstance(seen, dict):
        return []
    evidence = []
    order = {field: (seen.get(dim) or {}).get("v") for dim, field in fields.items()
             if (seen.get(dim) or {}).get("explicit") is True}
    if (seen.get("status") or {}).get("v") == "cancelled":
        order["status"] = "cancelled"
    allowed = milestones(order)
    for dimension, field in fields.items():
        stamp = seen.get(dimension) or {}
        confirmed = milestones({field: order.get(field)}) & allowed
        # Legacy rows may have inferred fulfilment from an event name. Only
        # explicit Hub fields stamped by the new reader are outage evidence.
        if not confirmed or not stamp.get("at") or stamp.get("explicit") is not True:
            continue
        try:
            time = datetime.fromisoformat(stamp["at"])
            if time.tzinfo is None:
                continue
        except (TypeError, ValueError):
            continue
        evidence.append({field: order[field], "checked_at": time.isoformat(),
                         "as_of": time.astimezone(ZoneInfo("Africa/Nairobi")).strftime("%d %b %Y, %H:%M EAT")})
    return evidence


_LAST_CHECK = re.compile(
    r"\b(?:last (?:confirmed|checked)|at (?:our|the) last check|mara ya mwisho|derni[eè]re vérification|última verificação)\b",
    re.I,
)
_CURRENT_UNCERTAIN = re.compile(
    r"(?:can(?:not|['’]t)|unable to) (?:(?:currently|yet) )?(?:verify|confirm)|"
    r"siwezi kuthibitisha|ne peux pas confirmer|não consigo confirmar",
    re.I,
)


def supported_milestones(order: dict, reply: str) -> frozenset[str]:
    """Last-known evidence may only be used in a reply that dates and qualifies it."""
    if order.get("live") is not False:
        return milestones(order)
    if not (_LAST_CHECK.search(reply) and _CURRENT_UNCERTAIN.search(reply)):
        return frozenset()
    return frozenset().union(*(milestones(item) for item in (order.get("last_confirmed") or [])
                              if item.get("as_of") and item["as_of"] in reply))

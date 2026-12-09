"""Customer-facing meaning of Hub status fields and lifecycle events."""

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

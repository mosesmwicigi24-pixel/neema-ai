import type { PaymentEvidence } from "./api";

export function closedReport(row: PaymentEvidence) {
    return row.review_state === "cancelled" || row.review_state === "refunded"
        || row.review_state === "closed_unverified";
}

export function splitEvidence(rows: PaymentEvidence[]) {
    // An order verified for a claim may also occur on a later history page.
    // Keep the first copy with the report links and never count it twice.
    const seen = new Set<number>();
    const paid = rows.filter(row => {
        if (!row.order || row.review_state) return false;
        if (!row.hub_id) return true;
        if (seen.has(row.hub_id)) return false;
        seen.add(row.hub_id);
        return true;
    });
    const pending = rows.filter(claim => {
        if (claim.order || closedReport(claim)) return false;
        // The server checks the full order identity. Never use the order number
        // from a different page to override an unresolved server decision.
        if (claim.claim_id) return true;
        return !paid.some(p => p.person === claim.person && p.order === claim.reference
            && Date.parse(p.at) >= Date.parse(claim.at));
    });
    return {paid, pending};
}

export function hubStatus(row: PaymentEvidence) {
    switch (row.review_state) {
        case "closed_unverified": return row.last_known ? "Hub check unavailable" : "Payment evidence needs checking";
        case "refunded": return "Refunded";
        case "cancelled": return "Cancelled";
        case "unavailable": return "Check unavailable";
        case "partial": return "Part paid";
        case "awaiting": return "Awaiting confirmation";
        default: return row.order ? "Fully paid" : row.reference ? "Awaiting confirmation" : "Order not linked";
    }
}

// Never infer fulfilment from the payment. Unknown states stay visible.
export function dispatchPriority(row: PaymentEvidence) {
    if (!row.order || row.review_state) return 2;
    if (["Delivered", "Completed", "Dispatched", "Shipped"].includes(row.fulfillment ?? "")) return 2;
    return row.fulfillment === "Ready" ? 0 : 1;
}

// Hub's till and order receipt both print order_number. Route by the verified
// numeric ID, never by customer text, an external payment ref or a public token.
export function hubOrderHref(row: PaymentEvidence) {
    const verified = row.order ? !row.review_state && row.order.trim()
        : row.reference?.trim() && (row.review_state === "awaiting" || row.review_state === "partial" || closedReport(row));
    if (!verified || !row.hub_id || !Number.isSafeInteger(row.hub_id) || row.hub_id < 1) return null;
    const hub = process.env.NEXT_PUBLIC_HUB_URL ?? "https://hub.bethanyhouse.co.ke";
    return hub.replace(/\/$/, "") + "/handoff/orders/" + row.hub_id;
}

export function hubReceiptHref(row: PaymentEvidence) {
    return row.order ? hubOrderHref(row) : null;
}

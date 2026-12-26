import type { PaymentEvidence } from "./api";

export function closedReport(row: PaymentEvidence) {
    return row.review_state === "cancelled" || row.review_state === "refunded";
}

export function knownOrderReference(entry: string, reference?: string | null): string | null {
    const ref = reference?.trim();
    if (!ref) return null;
    const order = ref.toUpperCase();
    const normalized = entry.trim().toUpperCase();
    return normalized === order || normalized === `RECEIPT-${order}.PDF` ? ref : null;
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
    const confirmKey = (row: PaymentEvidence) =>
        row.hub_id && row.reference && (row.review_state === "awaiting" || row.review_state === "partial")
            ? JSON.stringify([row.hub_id, row.person, row.reference]) : null;
    const reportedConfirm = new Set(rows.filter(row => row.claim_id).map(confirmKey).filter(Boolean));
    const seenHubConfirm = new Set<string>();
    const pending = rows.filter(claim => {
        if (claim.order || closedReport(claim)) return false;
        // The server checks the full order identity. Never use the order number
        // from a different page to override an unresolved server decision.
        if (claim.claim_id) return true;
        if (claim.hub_payment_pending) {
            const key = confirmKey(claim);
            if (!key || reportedConfirm.has(key) || seenHubConfirm.has(key)) return false;
            seenHubConfirm.add(key);
            return !paid.some(p => p.hub_id === claim.hub_id && p.person === claim.person && p.order === claim.reference);
        }
        return !paid.some(p => p.person === claim.person && p.order === claim.reference
            && Date.parse(p.at) >= Date.parse(claim.at));
    });
    return {paid, pending};
}

export type PaymentQueue = "pending" | "confirm" | "paid";

export function isPaymentQueue(queue: string): queue is PaymentQueue {
    return queue === "pending" || queue === "confirm" || queue === "paid";
}

export function paymentQueueRows(lists: ReturnType<typeof splitEvidence>, queue: PaymentQueue) {
    if (queue === "paid") return lists.paid.filter(row => row.fulfillment !== "Completed");
    return lists.pending.filter(row => {
        const confirm = !!row.hub_id && (row.review_state === "awaiting" || row.review_state === "partial");
        return queue === "confirm" ? confirm : !confirm;
    });
}

export function hubStatus(row: PaymentEvidence) {
    switch (row.review_state) {
        case "refunded": return "Refunded";
        case "cancelled": return "Cancelled";
        case "unavailable": return "Check unavailable";
        case "partial": return "Part paid";
        case "receipt_needed": return "Receipt needed";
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

export function hubRecordHref(record: "order" | "customer", id: number | null | undefined) {
    if (!id || !Number.isSafeInteger(id) || id < 1) return null;
    const hub = process.env.NEXT_PUBLIC_HUB_URL ?? "https://hub.bethanyhouse.co.ke";
    const path = record === "order" ? "/handoff/orders/" : "/admin/sales/customers/";
    return hub.replace(/\/$/, "") + path + id;
}

// Hub's till and order receipt both print order_number. Route by the verified
// numeric ID, never by customer text, an external payment ref or a public token.
export function hubOrderHref(row: PaymentEvidence) {
    const verified = row.order ? !row.review_state && row.order.trim()
        : row.reference?.trim() && (row.review_state === "awaiting" || row.review_state === "receipt_needed" || row.review_state === "partial" || closedReport(row));
    return verified ? hubRecordHref("order", row.hub_id) : null;
}

export function hubReceiptHref(row: PaymentEvidence) {
    return row.order ? hubOrderHref(row) : null;
}

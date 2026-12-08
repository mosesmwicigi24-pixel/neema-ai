import type { PaymentEvidence } from "./api";

export function closedReport(row: PaymentEvidence) {
    return row.review_state === "cancelled" || row.review_state === "refunded";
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

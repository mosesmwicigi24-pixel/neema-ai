import type { PaymentEvidence } from "./api";

/** A receipt or a different order from the same person cannot clear a claim. */
export function splitEvidence(rows: PaymentEvidence[]) {
    const paid = rows.filter(r => r.order);
    const pending = rows.filter(claim => !claim.order && !paid.some(p =>
        p.person === claim.person && p.order === claim.reference && Date.parse(p.at) >= Date.parse(claim.at)
    ));
    return {paid, pending};
}

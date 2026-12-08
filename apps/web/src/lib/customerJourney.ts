import type { ApiActivityEvent, PaymentEvidence } from "./api";
import type { Message } from "../types";

export interface EvidenceLists { pending: PaymentEvidence[]; paid: PaymentEvidence[] }

// Payment status belongs to an order. A linked profile or another chat is
// insufficient, and an older confirmation must never conceal a new claim.
export function threadEvidence(lists: EvidenceLists, id: string, person?: string | null) {
    const matches = (e: PaymentEvidence) =>
        e.conversation_id === id && e.person === (person || id);
    const newest = (a: PaymentEvidence, b: PaymentEvidence) => Date.parse(b.at) - Date.parse(a.at);
    return [...lists.pending.filter(matches).sort(newest), ...lists.paid.filter(matches).sort(newest)];
}

export type JourneyEntry = { at: string | null; key: string } & (
    | { kind: "message"; message: Message }
    | { kind: "activity"; event: ApiActivityEvent }
    | { kind: "payment"; evidence: PaymentEvidence }
);

// The ledger covers the whole customer. Message and payment rows belong
// only to the open chat. Keep the evidence time, never infer it from text.
export function journeyEntries(messages: Message[], events: ApiActivityEvent[], evidence: PaymentEvidence[]) {
    const rows: JourneyEntry[] = [];
    for (const m of messages) {
        if (m.isNote || m.type === "system_event" || String(m.id).startsWith("optimistic-")) continue;
        rows.push({ key: "m:" + m.id, at: m.created_at, kind: "message", message: m });
    }
    for (const event of events) {
        if (event.kind === "flag") continue; // Flags have their own cards in the conversation.
        rows.push({ key: "a:" + event.id, at: event.at, kind: "activity", event });
    }
    evidence.forEach((record, i) => rows.push({
        key: "p:" + i, at: record.at, kind: "payment", evidence: record,
    }));
    const stamp = (row: JourneyEntry) => {
        const t = Date.parse(row.at || "");
        return Number.isFinite(t) ? t : -Infinity;
    };
    return rows.sort((a, b) => stamp(a) - stamp(b));
}

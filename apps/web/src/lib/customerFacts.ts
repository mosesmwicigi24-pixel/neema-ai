import type { Conversation } from "../types";

type Handling = Pick<Conversation, "intercept_mode" | "assigned_agent_id" | "assigned_agent_name">;

export function handlingLabel(c: Handling, agent?: string) {
    if (c.intercept_mode === "paused") return { label: "Paused", mine: false, assigned: false };
    if (c.intercept_mode === "ai") return { label: "Neema", mine: false, assigned: true };
    if (!c.assigned_agent_id) return { label: "Unassigned", mine: false, assigned: false };
    const mine = c.assigned_agent_id === agent;
    const name = c.assigned_agent_name?.trim().split(/\s+/)[0];
    return { label: mine ? "You" : name || "Agent", mine, assigned: true };
}

// Never turn a numeric Messenger/Instagram handle into a phone number.
export function chatNumber(c: Pick<Conversation, "channel" | "wa_id">) {
    const value = c.wa_id?.trim() ?? "";
    return c.channel === "whatsapp" && /^\+?[1-9]\d{6,14}$/.test(value) ? value : "";
}

// A linked channel may have the only saved stage. Never borrow from a different
// customer or choose a stage by channel order when linked records disagree.
export function withLeadStage(c: Conversation, rows: Conversation[]): Conversation {
    if (c.lead_stage || !c.person_id) return c;
    let known: string | undefined;
    for (const row of rows) {
        if (row.person_id !== c.person_id || !row.lead_stage) continue;
        if (known && known !== row.lead_stage) return { ...c, lead_stage: "Check stage" };
        known = row.lead_stage;
    }
    return known ? { ...c, lead_stage: known } : c;
}

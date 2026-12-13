import type { AgentNotification } from "./websocket";

export interface StaffAlert {
    id: string;
    title: string;
    body: string;
    type: string;
    at: string;
    read: boolean;
    convId?: string;
}

export function newAlert(n: AgentNotification, id: string, now = Date.now()): StaffAlert {
    const stamp = Number(n.ts);
    const at = stamp > 0 ? stamp * (stamp < 1e12 ? 1000 : 1) : Date.parse(n.ts || "");
    return { id, title: n.title, body: n.body, type: n.type, read: false,
        at: new Date(at > 0 && at <= now ? at : now).toISOString(),
        convId: n.conversationId || n.conv_id || n.convId };
}

export function updateAlerts(items: StaffAlert[], action: StaffAlert | "clear" | "read" | "dismiss", id?: string) {
    if (typeof action === "object") return [action, ...items].slice(0, 60);
    if (action === "clear") return [];
    if (action === "dismiss") return items.filter(n => n.id !== id);
    return items.map(n => !id || n.id === id ? {...n, read:true} : n);
}

export function silentAlert(type: string, until: number, now = Date.now()) {
    return !/call/i.test(type) && (until === -1 || until > now);
}

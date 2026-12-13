import { useCallback, useEffect, useRef, useState } from "react";
import { newAlert, silentAlert, updateAlerts, type StaffAlert } from "@/lib/alertTray";
import type { AgentNotification } from "@/lib/websocket";

function load(agent: string) {
    let items: StaffAlert[] = [];
    let until = 0;
    try {
        until = Number(localStorage.getItem("neema_mute:" + agent)) || 0;
        // The old desktop cache was shared across accounts. Never display it
        // to a user whose identity cannot be established from that cache.
        if (!window.matchMedia("(max-width:767px)").matches) {
            const stored = JSON.parse(localStorage.getItem("neema_alerts:" + agent) || "[]");
            if (Array.isArray(stored)) items = stored.filter(n => n && typeof n.title === "string" &&
                typeof n.body === "string" && typeof n.id === "string").slice(0, 60);
        }
    } catch { /* Private browsing or corrupt storage. Keep this session usable. */ }
    return {agent, items, until};
}

export function useAlertTray(agent: string | null) {
    const [state, set] = useState<{agent:string; items:StaffAlert[]; until:number}>();
    const serial = useRef(0);
    const current = state?.agent === agent ? state : undefined;
    const until = current?.until ?? 0;
    useEffect(() => { set(agent ? load(agent) : undefined); }, [agent]);
    useEffect(() => {
        if (!current) return;
        try {
            localStorage.setItem("neema_mute:" + current.agent, String(current.until));
            if (!window.matchMedia("(max-width:767px)").matches)
                localStorage.setItem("neema_alerts:" + current.agent, JSON.stringify(current.items));
        } catch { /* In-memory alert controls still work. */ }
    }, [current]);
    useEffect(() => {
        if (until <= 0) return;
        const id = window.setTimeout(() => set(s => s && s.agent === agent && s.until === until ?
            {...s, until:0} : s), Math.max(0, until-Date.now()));
        return () => window.clearTimeout(id);
    }, [until, agent]);
    const update = useCallback((action: Parameters<typeof updateAlerts>[1], id?: string) => {
        set(s => s && s.agent === agent ? {...s, items:updateAlerts(s.items, action, id)} : s);
    }, [agent]);
    const receive = useCallback((n: AgentNotification) => {
        update(newAlert(n, Date.now() + "-" + (++serial.current)));
        return silentAlert(n.type, until);
    }, [update, until]);
    const items = current?.items ?? [];
    return {items, unread:items.filter(n=>!n.read).length, receive, update, until,
        mute: (hours:number) => set(s=>s && s.agent === agent ?
            {...s, until: hours > 0 ? Date.now()+hours*3600000 : hours} : s)};
}

export type AlertTray = ReturnType<typeof useAlertTray>;

"use client";

// The call surface — WhatsApp calls look like WhatsApp calls (docs/CALLING_UX.md §5),
// Messenger calls keep the same layout and controls in Messenger's accent
// (blue → purple ring, blue Answer, "Messenger voice call").
//
//  • CallStage: the full card, rendered INSIDE the dashboard content area
//    (absolute overlay) so the sidebar stays visible. Avatar, name, "WhatsApp
//    voice call", the phase's own words, controls in a bottom bar — Decline
//    left, Answer right and largest, as on a phone. After the call, the
//    wrap-up: the outcome in words and the next action.
//  • CallBar: the minimised call (§6) — a slim bar at the top of the content
//    area, in the layout flow so it never covers the view under it. Also the
//    "{First} allowed calls · Call now" banner.
//
// Reads all state/actions from CallProvider; renders nothing when idle. Never
// shows what the WhatsApp API can't do: no video, hold, transfer, conference.
import React, { useEffect, useId, useRef, useState } from "react";
import {
    useCall, useCallPresence, callerLabel, firstName, isLivePhase, channelLabel, YOU_ELSEWHERE,
    type CallOutcome, type CallPhase,
} from "@/lib/callContext";
import type { CallChannel } from "@/lib/api";
import { isWhatsAppAccountId } from "@/lib/callCard";
import type { OpenChatRequest } from "@/types";
import { permissionLines, relTime, type PermTone } from "@/lib/callStatus";
import resultStyles from "./CallResult.module.css";

const WA = {
    bg: "#0B141A", bg2: "#111B21", panel: "#202C33", text: "#E9EDEF", muted: "#8696A0",
    green: "#25D366", greenDeep: "#00A884", greenText: "#008069", red: "#EA0038", amber: "#FFB02E",
};

// Messenger's accent. White glyph on #0084FF is 3.7:1 (≥ 3:1 for the Answer
// icon); text buttons sit on the darker #0066D6 (5.4:1 for white text).
export const MSGR = {
    blue: "#0084FF", ink: "#0066D6", purple: "#A033FF",
    ring: "linear-gradient(135deg, #0084FF 0%, #A033FF 100%)",
};

/** The one accent a call's surface changes by channel — everything else is shared. */
function accent(ch: CallChannel | undefined) {
    const m = ch === "messenger";
    return {
        answer: m ? MSGR.blue : WA.greenDeep,    // the round Answer button (icon only)
        button: m ? MSGR.ink : WA.greenText,     // buttons with white text
        pulse: m ? MSGR.blue : WA.greenDeep,
        ring: m ? MSGR.ring : null,
    };
}

const ICONS: Record<string, React.ReactElement> = {
    phone: <path d="M3 5a2 2 0 012-2h3.28a1 1 0 01.948.684l1.498 4.493a1 1 0 01-.502 1.21l-2.257 1.13a11.042 11.042 0 005.516 5.516l1.13-2.257a1 1 0 011.21-.502l4.493 1.498a1 1 0 01.684.949V19a2 2 0 01-2 2h-1C9.716 21 3 14.284 3 6V5z" />,
    // The handset tipped down, filled — the hang-up glyph every phone uses.
    "phone-off": <path transform="rotate(135 12 12) translate(0.5 0.5) scale(0.95)" fill="currentColor" stroke="none" d="M3 5a2 2 0 012-2h3.28a1 1 0 01.948.684l1.498 4.493a1 1 0 01-.502 1.21l-2.257 1.13a11.042 11.042 0 005.516 5.516l1.13-2.257a1 1 0 011.21-.502l4.493 1.498a1 1 0 01.684.949V19a2 2 0 01-2 2h-1C9.716 21 3 14.284 3 6V5z" />,
    "phone-fill": <path fill="currentColor" stroke="none" d="M3 5a2 2 0 012-2h3.28a1 1 0 01.948.684l1.498 4.493a1 1 0 01-.502 1.21l-2.257 1.13a11.042 11.042 0 005.516 5.516l1.13-2.257a1 1 0 011.21-.502l4.493 1.498a1 1 0 01.684.949V19a2 2 0 01-2 2h-1C9.716 21 3 14.284 3 6V5z" />,
    callback: <path d="M9 14l-4-4 4-4M5 10h11a4 4 0 014 4v3" />,
    mic: <><path d="M12 2a3 3 0 00-3 3v6a3 3 0 006 0V5a3 3 0 00-3-3z" /><path d="M5 10v1a7 7 0 0014 0v-1M12 18v3" /></>,
    "mic-off": <><path d="M3 3l18 18" /><path d="M9 5a3 3 0 016 0v5m-1.3 2.7A3 3 0 019 11V9" /><path d="M5 10v1a7 7 0 0010.7 5.9M19 10v1a6.9 6.9 0 01-.3 2M12 18v3" /></>,
    audio: <><path d="M3 18v-6a9 9 0 0118 0v6" /><path d="M21 19a2 2 0 01-2 2h-1v-6h3v4zM3 19a2 2 0 002 2h1v-6H3v4z" /></>,
    chat: <path d="M21 11.5a8.4 8.4 0 01-9 8.4 8.6 8.6 0 01-3.8-.9L3 21l1.9-5.2a8.4 8.4 0 01-.9-3.8 8.5 8.5 0 018.5-8.5h.5a8.5 8.5 0 018 8v.5z" />,
    minimise: <path d="M6 9l6 6 6-6" />,
    x: <path d="M18 6L6 18M6 6l12 12" />,
    alert: <><path d="M12 9v4M12 17h.01" /><path d="M10.3 3.9L1.8 18a2 2 0 001.7 3h17a2 2 0 001.7-3L13.7 3.9a2 2 0 00-3.4 0z" /></>,
    "wifi-off": <><path d="M1 1l22 22M16.7 11.1A10.9 10.9 0 0119 12.6M5 12.6a10.9 10.9 0 015.2-2.5M10.7 5A16 16 0 0122.6 9M1.4 9a16 16 0 014.3-2.8M8.5 16.1a5 5 0 017 0M12 20h.01" /></>,
    check: <path d="M20 6L9 17l-5-5" />,
    in: <path d="M17 7L7 17M7 17h7M7 17v-7" />,
    clock: <><circle cx="12" cy="12" r="9" /><path d="M12 7v5l3 2" /></>,
    shield: <path d="M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6l8-3z" />,
    out: <path d="M7 17L17 7M17 7h-7M17 7v7" />,
};

function Icon({ name, size = 22, stroke = 2, fill, style }: { name: string; size?: number; stroke?: number; fill?: string; style?: React.CSSProperties }) {
    return (
        <svg width={size} height={size} viewBox="0 0 24 24" fill={fill ?? "none"} stroke="currentColor" strokeWidth={stroke} style={style}
            strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
            {ICONS[name]}
        </svg>
    );
}

/** The WhatsApp glyph (speech bubble + handset), for "WhatsApp voice call". */
export function WhatsAppGlyph({ size = 14, color = WA.green }: { size?: number; color?: string }) {
    return (
        <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true" focusable="false">
            <path fill={color} d="M12 2a10 10 0 00-8.6 15.1L2 22l5-1.3A10 10 0 1012 2zm0 1.8a8.2 8.2 0 11-4.2 15.3l-.3-.2-3 .8.8-2.9-.2-.3A8.2 8.2 0 0112 3.8z" />
            <path fill={color} d="M8.9 7.3c-.2-.4-.4-.4-.6-.4h-.5a1 1 0 00-.7.3 3 3 0 00-.9 2.2 5.2 5.2 0 001.1 2.7 11.8 11.8 0 004.6 4c2.3.9 2.7.7 3.2.7a2.7 2.7 0 001.8-1.3 2.2 2.2 0 00.2-1.3c-.1-.1-.3-.2-.6-.3l-1.9-.9c-.3-.1-.5-.2-.7.1l-.8 1a.5.5 0 01-.7.1 6.8 6.8 0 01-2-1.2 7.5 7.5 0 01-1.4-1.7.4.4 0 01.1-.6l.4-.5.3-.5a.5.5 0 000-.4l-.9-2z" />
        </svg>
    );
}

/** The Messenger glyph (bubble + lightning), for "Messenger voice call". */
export function MessengerGlyph({ size = 14, color }: { size?: number; color?: string }) {
    const gid = `msgr-${useId().replace(/[^a-zA-Z0-9_-]/g, "")}`;
    return (
        <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true" focusable="false">
            {!color && (
                <defs>
                    <linearGradient id={gid} x1="0" y1="1" x2="1" y2="0">
                        <stop offset="0" stopColor={MSGR.blue} /><stop offset="1" stopColor={MSGR.purple} />
                    </linearGradient>
                </defs>
            )}
            <path fill={color ?? `url(#${gid})`} d="M12 2C6.36 2 2 6.13 2 11.7c0 2.91 1.19 5.44 3.14 7.17.16.14.26.35.27.57l.05 1.78a.8.8 0 001.12.71l1.98-.87a.8.8 0 01.53-.04c.91.25 1.87.38 2.91.38 5.64 0 10-4.13 10-9.7S17.64 2 12 2z" />
            <path fill="#fff" d="M6 14.54l2.94-4.66a1.5 1.5 0 012.17-.4l2.34 1.75a.6.6 0 00.72 0l3.16-2.4c.42-.32.97.18.69.63l-2.94 4.66a1.5 1.5 0 01-2.17.4l-2.34-1.75a.6.6 0 00-.72 0l-3.16 2.4c-.42.32-.97-.18-.69-.63z" />
        </svg>
    );
}

/** The call's app glyph: WhatsApp or Messenger. */
export function ChannelGlyph({ channel, size = 14, color }: { channel?: CallChannel | string | null; size?: number; color?: string }) {
    return channel === "messenger" ? <MessengerGlyph size={size} color={color} /> : <WhatsAppGlyph size={size} color={color} />;
}

/** The live timer: mm:ss, as a phone shows it ("03:07"). */
const fmtClock = (s: number) => `${Math.floor(s / 60).toString().padStart(2, "0")}:${(s % 60).toString().padStart(2, "0")}`;
/** A colleague by first name, as the card addresses everyone ("Answered by Ann"). */
const agentFirst = (n?: string | null) => (n || "").trim().split(/\s+/)[0] || "";

export const fmtDuration = (s: number) => `${Math.floor(s / 60)}:${(s % 60).toString().padStart(2, "0")}`;

// mm:ss from the moment media connected — a clock, not a counter that drifts.
function Elapsed({ since }: { since: number }) {
    const [now, setNow] = useState(() => Date.now());
    useEffect(() => {
        const t = setInterval(() => setNow(Date.now()), 500);
        return () => clearInterval(t);
    }, [since]);
    return <>{fmtClock(Math.max(0, Math.floor((now - since) / 1000)))}</>;
}

// The phase's own words (§3 table).
const PHASE_WORDS: Partial<Record<CallPhase, string>> = {
    incoming: "Incoming…",
    placing: "Calling…",
    ringing_out: "Ringing…",
    connecting: "Connecting…",
    reconnecting: "Reconnecting…",
    ending: "Ending…",
};

function outcomeWords(o: CallOutcome | null, c: ReturnType<typeof useCall>): string {
    if (!c) return "";
    const first = firstName(c.call);
    const d = c.duration ? ` · ${fmtDuration(c.duration)}` : "";
    switch (o) {
        case "completed": return `Call ended${d}`;
        case "answered_elsewhere":
            return c.byAgent === YOU_ELSEWHERE ? "Answered on your other device" : `Answered by ${agentFirst(c.byAgent) || "a colleague"}`;
        case "declined": return c.byAgent ? `Declined by ${agentFirst(c.byAgent)}` : "Call declined";
        case "missed": return "Missed call";
        case "callback": return c.byAgent ? `${agentFirst(c.byAgent)} saved it to call back — find it under Calls`
            : "Saved to call back — find it under Calls";
        case "no_answer": return "No answer";
        case "rejected": return `${first} declined the call`;
        case "cancelled": return "Call cancelled";
        case "connection_lost": return `Call dropped${d} — the connection was lost`;
        case "failed": return c.reason || "The call couldn't be connected";
        case "permission_needed": return `${first} hasn't allowed ${channelLabel(c.call?.channel)} calls yet`;
        case "permission_requested": return `Call request sent — you'll be told when ${first} taps Allow`;
        case "permission_granted": return `${first} already allows calls — call now`;
        case "mic_blocked": return "Microphone blocked — allow it in settings";
        default: return "Call ended";
    }
}

// Every outcome is an icon AND words (never colour alone, §5).
const OUTCOME_ICON: Record<CallOutcome, string> = {
    completed: "phone-off", answered_elsewhere: "check", declined: "phone-off", missed: "in",
    callback: "callback", no_answer: "alert", rejected: "x", cancelled: "phone-off", connection_lost: "wifi-off",
    failed: "alert", permission_needed: "alert", permission_requested: "check", permission_granted: "check", mic_blocked: "alert",
};

// Neutral wrap-ups close themselves; ones that leave the agent owing the
// customer something (missed, no answer, dropped, failed, permission) never do.
const AUTO_CLOSE: Partial<Record<CallOutcome, number>> = {
    answered_elsewhere: 4000,
    cancelled: 2000,
    callback: 4000,
    declined: 5000,
    permission_requested: 6000,
    completed: 8000,
};

type Action = { label: string; onClick: () => void; primary?: boolean; busy?: boolean; disabled?: boolean; title?: string };

/** When asking again becomes possible (a 138009 refusal, or Meta's limit counters). */
function askAgainAt(c: NonNullable<ReturnType<typeof useCall>>): string | null {
    if (c.availableAt) return c.availableAt;
    const p = c.permission;
    return p && p.can_request === false && p.status !== "granted" ? p.request_available_at ?? null : null;
}

function wrapUpActions(c: NonNullable<ReturnType<typeof useCall>>, showHelp: () => void, openSettings?: () => void): Action[] {
    // Done is a calm, deliberate tap — the one moment we ask (once ever) to
    // notify about calls that ring while Neema is in a background tab.
    const done: Action = { label: "Done", onClick: () => { c.dismiss(); c.offerNotifications(); } };
    const chat = (label: string, primary = false): Action => ({ label, onClick: c.openChat, primary });
    const inbound = c.call?.direction === "inbound";
    const app = channelLabel(c.call?.channel);
    // Settings → WhatsApp calling can't fix a Messenger refusal (a Page token, the allowlist).
    const settings: Action | null = openSettings && c.call?.channel !== "messenger"
        ? { label: "Open WhatsApp calling settings", onClick: () => { c.dismiss(); openSettings(); }, primary: true } : null;
    const askAt = askAgainAt(c);
    const sendRequest = (): Action => {
        const blocked = c.permission?.can_request === false || (c.errAction === "wait" && !!askAt);
        return {
            label: c.permissionBusy ? "Sending…" : "Send call request", onClick: c.requestPermission, primary: !blocked,
            busy: c.permissionBusy, disabled: blocked,
            title: blocked ? (askAt ? `${app} allows another request ${relTime(askAt)}` : `${app}'s request limit is reached`) : undefined,
        };
    };
    switch (c.outcome) {
        case "completed": return [chat("Open chat", true), { label: "Call again", onClick: c.redial }, done];
        case "answered_elsewhere": return [done];
        case "declined": return [chat("Message"), done];
        case "missed": return [{ label: "Call back", onClick: c.redial, primary: true }, chat("Message"), done];
        case "callback": return [done];
        case "no_answer": return [{ label: "Call again", onClick: c.redial, primary: true }, chat("Message"), done];
        // They turned it down: write instead, or leave it for later — never redial at once.
        case "rejected": return [chat("Message", true), done];
        case "cancelled": return [done];
        case "connection_lost": return [{ label: "Call again", onClick: c.redial, primary: true }, chat("Open chat"), done];
        case "failed":
            switch (c.errAction) {
                case "request_permission": return [sendRequest(), chat("Message"), done];
                case "wait": return [chat("Message", true), done];
                case "admin": return settings ? [settings, chat("Message"), done] : [chat("Message", true), done];
                case "none": return [chat("Message", true), done];
                default: return [{ label: inbound ? "Call back" : "Try again", onClick: c.redial, primary: true }, chat("Message"), done];
            }
        case "permission_needed":
            // No template for customers outside the 24 h window: only an admin can fix it.
            if (c.errCode === "template_required" || c.errAction === "admin") {
                return settings ? [settings, chat("Message"), { label: "Cancel", onClick: c.dismiss }]
                    : [chat("Message", true), { label: "Cancel", onClick: c.dismiss }];
            }
            return [sendRequest(), chat("Message"), { label: "Cancel", onClick: c.dismiss }];
        case "permission_requested": return [chat("Message"), done];
        case "permission_granted": return [{ label: "Call now", onClick: c.redial, primary: true }, done];
        case "mic_blocked": return [{ label: "How to allow it", onClick: showHelp, primary: true }, done];
        default: return [done];
    }
}

const TONE: Record<PermTone, { color: string; icon: string }> = {
    ok: { color: "#7EE2A8", icon: "check" },
    wait: { color: WA.amber, icon: "clock" },
    bad: { color: "#FFB3C0", icon: "alert" },
    info: { color: WA.muted, icon: "shield" },
};

/** The permission facts under a wrap-up (and the caution before a call) — text + icon, never colour alone. */
function PermissionFacts({ c }: { c: NonNullable<ReturnType<typeof useCall>> }) {
    const first = firstName(c.call);
    let lines = permissionLines(c.permission, first)
        // The status line already says these.
        .filter((l) => !l.text.endsWith("hasn't allowed calls yet"))
        .filter((l) => !(c.outcome === "permission_requested" && l.text.startsWith("Request sent")));
    const askAt = askAgainAt(c);
    if (askAt && !lines.some((l) => l.text.startsWith("You can ask again"))) {
        lines = [...lines, { text: `You can ask again ${relTime(askAt)}`, tone: "wait" }];
    }
    if (!lines.length) return null;
    return (
        <ul className="mt-2 flex flex-col items-center gap-1" aria-label="Call permission">
            {lines.map((l) => (
                <li key={l.text} className="flex items-center gap-1.5" style={{ fontSize: 13, color: TONE[l.tone].color }}>
                    <Icon name={TONE[l.tone].icon} size={14} /> {l.text}
                </li>
            ))}
        </ul>
    );
}

function RoundBtn({ label, a11y, icon, onClick, color, fg = "#fff", size = 60, pressed, expanded, btnRef, disabled }: {
    label: string; a11y?: string; icon: string; onClick: () => void; color: string; fg?: string; size?: number;
    pressed?: boolean; expanded?: boolean; btnRef?: React.Ref<HTMLButtonElement>; disabled?: boolean;
}) {
    return (
        <button ref={btnRef} type="button" onClick={onClick} disabled={disabled} aria-label={a11y ?? label}
            aria-pressed={pressed} aria-expanded={expanded} aria-haspopup={expanded !== undefined ? "menu" : undefined}
            className="cs-btn flex flex-col items-center gap-1.5 disabled:opacity-50" style={{ minWidth: Math.max(size, 56) }}>
            <span className="rounded-full flex items-center justify-center"
                style={{ width: size, height: size, backgroundColor: color, color: fg, boxShadow: "0 6px 16px rgba(0,0,0,0.35)" }}>
                <Icon name={icon} size={Math.round(size * (icon.startsWith("phone") ? 0.46 : 0.4))} />
            </span>
            <span aria-hidden="true" style={{ fontSize: 12.5, color: WA.muted, lineHeight: 1.2 }}>{label}</span>
        </button>
    );
}

function Avatar({ label, size, pulse, channel, noInitials }: { label: string; size: string; pulse: boolean; channel?: CallChannel; noInitials?: boolean }) {
    const initials = noInitials ? "" : label.replace("+", "").split(/\s+/).filter(Boolean).map((w) => w[0]).slice(0, 2).join("").toUpperCase() || "?";
    const a = accent(channel);
    // Messenger: the blue → purple ring around the same avatar.
    const ring = a.ring ? 3 : 0;
    return (
        <div className="relative flex-shrink-0" style={{ width: size, height: size }} data-channel={channel ?? "whatsapp"}>
            {pulse && (
                <>
                    <span className="cs-pulse absolute inset-0 rounded-full" style={{ background: a.pulse }} />
                    <span className="cs-pulse cs-pulse2 absolute inset-0 rounded-full" style={{ background: a.pulse }} />
                </>
            )}
            {a.ring && <span data-ring="" className="absolute inset-0 rounded-full" style={{ background: a.ring }} aria-hidden="true" />}
            <div className="relative rounded-full flex items-center justify-center font-semibold select-none"
                style={{ width: `calc(${size} - ${ring * 2}px)`, height: `calc(${size} - ${ring * 2}px)`, margin: ring,
                         backgroundColor: "#2A3942", color: WA.text, fontSize: `calc(${size} * 0.36)`,
                         boxShadow: ring ? `0 0 0 2px ${WA.bg}` : undefined }}>
                {!initials || /^\d/.test(initials) ? <Icon name="phone" size={40} /> : initials}
            </div>
        </div>
    );
}

// Microphone / speaker picker — only what this browser can actually switch.
function AudioMenu({ onClose }: { onClose: () => void }) {
    const c = useCall();
    const ref = useRef<HTMLDivElement>(null);
    useEffect(() => {
        c?.refreshDevices();
        const onDown = (e: MouseEvent) => { if (ref.current && !ref.current.contains(e.target as Node)) onClose(); };
        const onKey = (e: KeyboardEvent) => {
            if (e.key === "Escape") { e.stopPropagation(); onClose(); return; }
            // A menu moves with the arrow keys (Tab leaves it).
            if (e.key !== "ArrowDown" && e.key !== "ArrowUp" && e.key !== "Home" && e.key !== "End") return;
            const items = Array.from(ref.current?.querySelectorAll<HTMLButtonElement>("button") ?? []);
            if (!items.length) return;
            e.preventDefault();
            const at = items.indexOf(document.activeElement as HTMLButtonElement);
            const next = e.key === "Home" ? 0 : e.key === "End" ? items.length - 1
                : e.key === "ArrowDown" ? (at + 1) % items.length : (at - 1 + items.length) % items.length;
            items[next]?.focus();
        };
        document.addEventListener("mousedown", onDown);
        document.addEventListener("keydown", onKey, true);
        ref.current?.querySelector<HTMLButtonElement>("button")?.focus();
        return () => { document.removeEventListener("mousedown", onDown); document.removeEventListener("keydown", onKey, true); };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);
    if (!c) return null;
    const Row = ({ label, selected, onClick }: { label: string; selected: boolean; onClick: () => void }) => (
        <button type="button" role="menuitemradio" aria-checked={selected} onClick={onClick}
            className="w-full flex items-center gap-2 px-3 text-left rounded-lg hover:bg-white/5"
            style={{ minHeight: 44, fontSize: 14, color: WA.text }}>
            <span style={{ width: 18, color: WA.green }}>{selected ? <Icon name="check" size={16} /> : null}</span>
            <span className="truncate">{label}</span>
        </button>
    );
    return (
        <div ref={ref} role="menu" aria-label="Audio devices"
            className="absolute bottom-full mb-3 left-1/2 -translate-x-1/2 w-[min(300px,calc(100vw-32px))] rounded-2xl p-2 z-10"
            style={{ backgroundColor: WA.panel, boxShadow: "0 12px 40px rgba(0,0,0,0.5)", border: "1px solid rgba(255,255,255,0.06)" }}>
            <div className="px-3 pt-1 pb-1" style={{ fontSize: 12, color: WA.muted }}>Microphone</div>
            <Row label="System default" selected={!c.inputId} onClick={() => { c.selectInput(""); onClose(); }} />
            {c.inputs.map((d) => (
                <Row key={d.deviceId} label={d.label} selected={c.inputId === d.deviceId} onClick={() => { c.selectInput(d.deviceId); onClose(); }} />
            ))}
            {c.canPickOutput && c.outputs.length > 0 && (
                <>
                    <div className="px-3 pt-2 pb-1" style={{ fontSize: 12, color: WA.muted }}>Speaker</div>
                    <Row label="System default" selected={!c.outputId} onClick={() => { c.selectOutput(""); onClose(); }} />
                    {c.outputs.map((d) => (
                        <Row key={d.deviceId} label={d.label} selected={c.outputId === d.deviceId} onClick={() => { c.selectOutput(d.deviceId); onClose(); }} />
                    ))}
                </>
            )}
            {!c.canPickOutput && (
                // iPhone and iPad browsers do not let a page choose between the
                // loudspeaker and the earpiece: say so, and say what does.
                <div className="px-3 pt-2 pb-2" style={{ fontSize: 12, lineHeight: 1.4, color: WA.muted }}>
                    This browser can&apos;t switch between loudspeaker and earpiece. Use a headset or
                    the phone&apos;s own audio control, or take calls in the Neema app, which has a speaker switch.
                </div>
            )}
        </div>
    );
}

// "Grace is also calling" — no hold in the API, so answering means ending this one.
function WaitingBanner({ compact }: { compact?: boolean }) {
    const c = useCall();
    if (!c?.waiting) return null;
    const who = callerLabel(c.waiting);
    const wch = c.waiting.channel;
    const btn = "rounded-full px-1.5 font-semibold leading-tight";
    return (
        <div role="alert" className={`flex flex-col gap-2 ${compact ? "px-3 py-2" : "px-4 py-3 rounded-2xl"}`}
            style={{ backgroundColor: WA.panel, color: WA.text }}>
            <span className="flex items-center gap-2 min-w-0" style={{ fontSize: 14 }}>
                <ChannelGlyph channel={wch} size={16} />
                <span className="truncate"><b className="font-semibold">{who}</b> is also calling<span className="sr-only"> on {channelLabel(wch)}</span></span>
            </span>
            <span className="grid grid-cols-3 gap-2 max-w-md">
                <button type="button" onClick={c.declineWaiting} aria-label={`Decline ${who}'s call`}
                    className={btn} style={{ minHeight: 44, fontSize: 12.5, backgroundColor: WA.red, color: "#fff" }}>Decline</button>
                <button type="button" onClick={c.callbackWaiting}
                    className={btn} style={{ minHeight: 44, fontSize: 12.5, backgroundColor: "rgba(255,255,255,0.08)", color: WA.text }}>Call back later</button>
                <button type="button" onClick={c.endAndAnswerWaiting}
                    className={btn} style={{ minHeight: 44, fontSize: 12.5, backgroundColor: accent(wch).button, color: "#fff" }}>
                    {c.phase === "incoming" ? "Answer instead" : "End & answer"}
                </button>
            </span>
        </div>
    );
}

const STYLES = `
[data-callui] button:not(.cs-btn):focus-visible { outline: 2px solid #E9EDEF; outline-offset: 2px; }
.cs-btn > span:first-child { transition: transform .15s ease, filter .15s ease; }
.cs-btn:hover:not(:disabled) > span:first-child { filter: brightness(1.08); }
.cs-btn:active:not(:disabled) > span:first-child { transform: scale(.95); }
.cs-btn:focus-visible { outline: none; }
.cs-btn:focus-visible > span:first-child { outline: 3px solid #E9EDEF; outline-offset: 3px; }
@keyframes csPulse { 0% { transform: scale(1); opacity: .35 } 100% { transform: scale(1.9); opacity: 0 } }
.cs-pulse { animation: csPulse 1.8s ease-out infinite; }
.cs-pulse2 { animation-delay: .9s; }
@keyframes csSpin { to { transform: rotate(360deg) } }
.cs-spin { animation: csSpin .9s linear infinite; }
@keyframes csIn { from { opacity: 0 } to { opacity: 1 } }
.cs-in { animation: csIn .16s ease-out; }
@media (prefers-reduced-motion: reduce) {
  .cs-pulse, .cs-spin, .cs-in { animation: none !important; }
  .cs-pulse { display: none; }
}`;

/** Where an agent is sent to fix a blocked microphone (web: the site's permission). */
const MIC_HELP = "Click the lock or tune icon left of the address bar → Site settings → Microphone → Allow, then call again.";

/** What a screen reader hears when the call changes phase — once per change,
 *  never the ticking clock. */
function announcement(c: NonNullable<ReturnType<typeof useCall>>): string {
    const who = callerLabel(c.call);
    switch (c.phase) {
        case "incoming": return `Incoming ${channelLabel(c.call?.channel)} call from ${who}`;
        case "placing": return `Calling ${who}`;
        case "ringing_out": return "Ringing";
        case "connecting": return "Connecting";
        case "active": return `Connected to ${who}`;
        case "reconnecting": return "Reconnecting — the connection dropped";
        case "ending": return "Ending call";
        case "ended": return outcomeWords(c.outcome, c);
        default: return "";
    }
}

export function CallStage({ onOpenConversation, onOpenCallingSettings, desktopCalls }: {
    onOpenConversation?: (req: OpenChatRequest) => void;
    desktopCalls?: boolean;
    /** Only for agents who may change settings (manage_settings): Settings → WhatsApp calling. */
    onOpenCallingSettings?: () => void;
}): React.ReactElement | null {
    const c = useCall();
    const answerRef = useRef<HTMLButtonElement>(null);
    const cardRef = useRef<HTMLDivElement>(null);
    const audioBtnRef = useRef<HTMLButtonElement>(null);
    const minimiseBtnRef = useRef<HTMLButtonElement>(null);
    // Per-screen UI state, keyed so a new phase / call starts clean without an
    // effect resetting it: the audio menu belongs to one phase of one call,
    // the mic how-to and the auto-close hold to one call.
    const [audioOpenFor, setAudioOpenFor] = useState<string | null>(null);
    const [holdFor, setHoldFor] = useState<string | null>(null);
    const [micHelpFor, setMicHelpFor] = useState<string | null>(null);

    // The dashboard tells the call how to open a customer's chat.
    const setChatOpener = c?.setChatOpener;
    const openerRef = useRef(onOpenConversation);
    useEffect(() => { openerRef.current = onOpenConversation; }, [onOpenConversation]);
    useEffect(() => {
        if (!setChatOpener) return;
        setChatOpener((t) => openerRef.current?.({ key: t.waId, conversationId: t.conversationId ?? null, name: t.name ?? null }));
        return () => setChatOpener(null);
    }, [setChatOpener]);

    const phase = c?.phase ?? "idle";
    const callId = c?.call?.callId;
    const minimised = !!c?.minimised;
    // A wrap-up that changes its words (permission needed → request sent) is a
    // new screen: the hold on the old one doesn't carry over.
    const screenKey = `${phase}:${callId ?? ""}:${phase === "ended" ? c?.outcome ?? "" : ""}`;
    const audioOpen = audioOpenFor === screenKey;
    const setAudioOpen = (open: boolean) => setAudioOpenFor(open ? screenKey : null);
    const hold = holdFor === screenKey;
    const setHold = (on: boolean) => setHoldFor(on ? screenKey : null);
    const micHelp = !!callId && micHelpFor === callId;

    // Focus lands on Answer the moment a call rings.
    useEffect(() => {
        if (phase === "incoming" && !minimised) answerRef.current?.focus({ preventScroll: true });
    }, [phase, callId, minimised]);

    // The wrap-up's main action takes focus, so Enter does the obvious next thing.
    const primaryRef = useRef<HTMLButtonElement>(null);
    useEffect(() => {
        if (phase === "ended" && !minimised) primaryRef.current?.focus({ preventScroll: true });
    }, [phase, callId, minimised, c?.outcome]);

    // Escape minimises a live call and closes a wrap-up (the audio menu takes
    // Escape first). A ringing call ignores it — Escape must never decline.
    const minimise = c?.minimise;
    const dismissCard = c?.dismiss;
    useEffect(() => {
        if (minimised) return;
        const live = ["connecting", "active", "reconnecting", "placing", "ringing_out"].includes(phase);
        if (!(live && minimise) && !(phase === "ended" && dismissCard)) return;
        const onKey = (e: KeyboardEvent) => {
            if (e.key !== "Escape" || audioOpen || e.defaultPrevented) return;
            if (live) minimise?.(); else dismissCard?.();
        };
        window.addEventListener("keydown", onKey);
        return () => window.removeEventListener("keydown", onKey);
    }, [phase, minimised, audioOpen, minimise, dismissCard]);

    // Focus: the card takes it when it appears (Answer / the wrap-up's main
    // action do, below; otherwise its first control), and gives it back to
    // where the agent was when it goes away for good. Minimising hands it to
    // the call bar (CallBar).
    const covering = phase !== "idle" && !minimised;
    const returnFocusRef = useRef<HTMLElement | null>(null);
    useEffect(() => {
        if (!covering) return;
        const prev = document.activeElement as HTMLElement | null;
        if (prev && prev !== document.body && !cardRef.current?.contains(prev)) returnFocusRef.current = prev;
        const t = requestAnimationFrame(() => {
            const card = cardRef.current;
            if (card && !card.contains(document.activeElement)) {
                (minimiseBtnRef.current ?? card.querySelector<HTMLElement>("button"))?.focus({ preventScroll: true });
            }
        });
        return () => cancelAnimationFrame(t);
    }, [covering]);
    useEffect(() => {
        if (phase !== "idle") return;
        const back = returnFocusRef.current;
        returnFocusRef.current = null;
        const lost = !document.activeElement || document.activeElement === document.body;
        if (back && back.isConnected && lost) back.focus({ preventScroll: true });
    }, [phase]);


    // Neutral wrap-ups close on their own — paused while the pointer or focus is on the card.
    const outcome = c?.outcome ?? null;
    const dismiss = c?.dismiss;
    const recordingNote = c?.recordingNote;
    useEffect(() => {
        if (phase !== "ended" || !outcome || !dismiss || hold) return;
        let ms = AUTO_CLOSE[outcome];
        if (!ms) return;
        if (recordingNote && ms < 8000) ms = 8000;   // long enough to read the recording line
        const t = setTimeout(dismiss, ms);
        return () => clearTimeout(t);
    }, [phase, outcome, dismiss, hold, callId, recordingNote]);

    // One polite live region, always mounted (also while minimised), so each
    // phase change is announced exactly once.
    const announcer = (
        <div className="sr-only" aria-live="polite" aria-atomic="true">{c ? announcement(c) : ""}</div>
    );
    if (!c || phase === "idle" || minimised) return announcer;

    const who = callerLabel(c.call);
    const channel: CallChannel = c.call?.channel ?? "whatsapp";
    const messenger = channel === "messenger";
    const app = channelLabel(channel);
    const tint = accent(channel);
    const live = isLivePhase(phase);
    const inCall = phase === "active" || phase === "reconnecting";
    const ended = phase === "ended";
    const ringingHere = phase === "incoming";
    const pulse = ringingHere || phase === "placing" || phase === "ringing_out";
    const audioSupported = typeof navigator !== "undefined" && !!navigator.mediaDevices?.enumerateDevices;

    // Status line — the phase's own words; the timer only while connected.
    let status: React.ReactNode;
    if (phase === "active" && c.answeredAt) {
        status = (
            <span className="flex items-center gap-3">
                {/* Visual only — the announcer says "Connected" once; the clock is never read out per tick. */}
                <span className="tabular-nums" role="timer" aria-label="Call duration" style={{ fontSize: 17, color: WA.text }}><Elapsed since={c.answeredAt} /></span>
                {c.recording && (
                    <span className="flex items-center gap-1.5" style={{ fontSize: 13, color: "#FF6B81" }}>
                        <span className="w-2 h-2 rounded-full" style={{ backgroundColor: "#FF3B5C" }} aria-hidden="true" /> Recording
                    </span>
                )}
            </span>
        );
    } else if (phase === "reconnecting") {
        status = (
            <span className="flex items-center gap-1.5" style={{ color: WA.amber }}>
                <Icon name="wifi-off" size={16} /> Reconnecting…
            </span>
        );
    } else if (phase === "connecting" || phase === "ending") {
        status = (
            <span className="flex items-center gap-2">
                <span className="cs-spin inline-block w-3.5 h-3.5 rounded-full border-2" aria-hidden="true"
                    style={{ borderColor: "rgba(233,237,239,0.25)", borderTopColor: WA.text }} />
                {PHASE_WORDS[phase]}
            </span>
        );
    } else if (ended) {
        // Inline icon so a two-line reason wraps around it, centred.
        status = (
            <span className="block text-center">
                <Icon name={c.outcome ? OUTCOME_ICON[c.outcome] : "phone-off"} size={16}
                    style={{ display: "inline", verticalAlign: "-3px", marginRight: 6 }} />
                {outcomeWords(c.outcome, c)}
            </span>
        );
    } else {
        status = PHASE_WORDS[phase] ?? "";
    }
    const endedTone = ended && ["missed", "no_answer", "rejected", "connection_lost", "failed", "mic_blocked", "permission_needed"].includes(c.outcome ?? "");

    const actions = ended ? wrapUpActions(c, () => setMicHelpFor(callId ?? null), onOpenCallingSettings) : [];
    // Refusals only an admin can clear (expired token, no template, not configured).
    const needsAdmin = ended && (c.outcome === "failed" || c.outcome === "permission_needed")
        && (c.errAction === "admin" || c.errCode === "template_required");
    const waitAt = ended && c.outcome === "failed" && c.errAction === "wait" ? c.availableAt : null;
    // Before (and while) ringing them: they've let our last calls ring out — WhatsApp revokes at 4.
    const streak = c.permission?.unanswered_streak ?? 0;
    // WhatsApp's revoke-after-4 rule — Messenger has none to warn about.
    const caution = (phase === "placing" || phase === "ringing_out") && streak >= 2
        && (c.call?.channel ?? "whatsapp") === "whatsapp";

    // Keep provider errors, permission screens, and incoming calls on the full
    // call surface. Only ordinary outbound results get the compact desktop layout.
    if (desktopCalls && ended && c.call?.direction === "outbound" && !c.waiting && !c.deviceNotice &&
        (c.outcome === "completed" || c.outcome === "no_answer")) {
        const done = actions.find(action => action.label === "Done");
        return <>
            {announcer}
            <div className={resultStyles.shade}>
                <div ref={cardRef} data-callui="" role="dialog" aria-label="Call result" className={resultStyles.panel}
                    onFocusCapture={() => setHold(true)}
                    onBlurCapture={event => { if (!event.currentTarget.contains(event.relatedTarget)) setHold(false); }}>
                    <p className={resultStyles.eyebrow}>Call result</p>
                    <h2>{c.outcome === "completed" ? "Callback answered" : "No answer"}</h2>
                    <p>{app} voice call with {who}</p>
                    {c.recordingNote && <p>{c.recordingNote}</p>}
                    <button type="button" className={resultStyles.done} ref={primaryRef} onClick={done?.onClick ?? c.dismiss}>Done</button>
                    <div className={resultStyles.actions}>
                        {actions.filter(action => action !== done).map(action =>
                            <button key={action.label} type="button" onClick={action.onClick}
                                disabled={action.disabled || action.busy}>{action.label}</button>)}
                    </div>
                </div>
            </div>
        </>;
    }

    return (
        <>
        {announcer}
        {/* The view under the card is inert while it covers it (CallCovered),
            so Tab stays on the card and the app's sidebar. */}
        <div ref={cardRef} data-callui=""
            className="cs-in absolute inset-0 z-50 flex flex-col overflow-y-auto"
            style={{ background: `linear-gradient(180deg, ${WA.bg} 0%, ${WA.bg2} 100%)`, color: WA.text }}
            role="dialog" aria-modal="false" aria-label={`${app} voice call with ${who}`} data-channel={channel}>
            <style>{STYLES}</style>

            {/* Top: minimise / close + the waiting banner and device notices */}
            <div className="w-full max-w-lg mx-auto px-4 pt-3 flex flex-col gap-2">
                <div className="flex items-center justify-between" style={{ minHeight: 44 }}>
                    {live ? (
                        <button ref={minimiseBtnRef} type="button" onClick={c.minimise} aria-label="Minimise call"
                            className="rounded-full flex items-center justify-center hover:bg-white/5"
                            style={{ width: 44, height: 44, color: WA.muted }}>
                            <Icon name="minimise" />
                        </button>
                    ) : <span />}
                    {ended && (
                        <button type="button" onClick={c.dismiss} aria-label="Close"
                            className="rounded-full flex items-center justify-center hover:bg-white/5"
                            style={{ width: 44, height: 44, color: WA.muted }}>
                            <Icon name="x" />
                        </button>
                    )}
                </div>
                <WaitingBanner />
                {c.deviceNotice && (
                    <div role="status" className="rounded-xl px-3 py-2 flex items-center gap-2"
                        style={{ backgroundColor: WA.panel, fontSize: 13 }}>
                        <Icon name="audio" size={16} /> {c.deviceNotice}
                    </div>
                )}
            </div>

            {/* Who + what's happening, then the controls — spread over a phone's
                height, one centred group on a wide screen. */}
            {/* (No min-h-0: on a short screen the card scrolls — nothing ever overlaps.) */}
            <div className="flex-1 flex flex-col md:justify-center">
            <div className="flex-1 md:flex-none flex flex-col items-center justify-center text-center px-4 py-4">
                {/* Smaller while a second call's banner needs the room, so the controls stay in view. */}
                <Avatar label={who} size={c.waiting ? "clamp(48px, 10vh, 96px)" : "clamp(64px, 16vh, 128px)"} pulse={pulse}
                    channel={channel} noInitials={messenger && !c.call?.name} />
                <h2 title={who} className="mt-4 font-semibold leading-tight max-w-full break-words line-clamp-2"
                    style={{ fontSize: "clamp(22px, 5vw, 28px)" }}>{who}</h2>
                {/* A Messenger PSID is no number: never shown. */}
                {c.call?.name && c.call.from && !messenger && !isWhatsAppAccountId(c.call.from) && (
                    <div className="mt-1 tabular-nums" style={{ fontSize: 14, color: WA.muted }}>+{c.call.from}</div>
                )}
                <div className="mt-2 flex items-center gap-1.5" style={{ fontSize: 14, color: WA.muted }}>
                    <ChannelGlyph channel={channel} size={15} /> {app} voice call
                </div>
                {/* Readable in place, but not a live region: the announcer above
                    speaks each change once; this holds the ticking clock. */}
                <div
                    className="mt-3 flex items-center justify-center gap-2 max-w-md"
                    style={{ fontSize: 15, color: endedTone ? "#FFD1D9" : WA.text, minHeight: 24 }}>
                    {status}
                </div>
                {ended && c.outcome === "missed" && c.reason && (
                    <div className="mt-1" style={{ fontSize: 13, color: WA.muted }}>{c.reason}</div>
                )}
                {ended && c.outcome === "permission_needed" && c.reason && (
                    <div role="alert" className="mt-2" style={{ fontSize: 13, color: "#FFB3C0" }}>{c.reason}</div>
                )}
                {ended && c.outcome === "permission_needed" && !c.reason && (
                    <div className="mt-2 max-w-sm" style={{ fontSize: 13, color: WA.muted }}>
                        {messenger
                            ? "Messenger only lets a business call someone who accepted a call request. The request is a Messenger message with Accept and Decline buttons."
                            : "WhatsApp only lets a business call someone who allowed it. The request is a WhatsApp message with an Allow button."}
                    </div>
                )}
                {ended && (c.outcome === "permission_needed" || c.outcome === "permission_requested"
                    || c.outcome === "permission_granted") && <PermissionFacts c={c} />}
                {needsAdmin && (
                    <div className="mt-2 flex items-center gap-1.5 rounded-full px-3 py-1.5"
                        style={{ fontSize: 13, backgroundColor: "rgba(255,176,46,0.14)", color: WA.amber }}>
                        <Icon name="shield" size={15} />
                        {onOpenCallingSettings ? "An admin must fix this — you can, in Settings" : "Ask an admin — only they can fix this"}
                    </div>
                )}
                {waitAt && (
                    <div className="mt-2 flex items-center gap-1.5" style={{ fontSize: 13, color: WA.amber }}>
                        <Icon name="clock" size={14} /> Try again {relTime(waitAt)}
                    </div>
                )}
                {caution && (
                    <div role="note" className="mt-3 max-w-sm flex items-start gap-1.5 rounded-xl px-3 py-2 text-left"
                        style={{ fontSize: 13, backgroundColor: "rgba(255,176,46,0.12)", color: WA.amber }}>
                        <Icon name="alert" size={15} style={{ flexShrink: 0, marginTop: 2 }} />
                        <span>{firstName(c.call)} missed your last {streak} calls — WhatsApp removes call permission after 4 in a row. Consider a message first.</span>
                    </div>
                )}
                {ended && c.outcome === "mic_blocked" && micHelp && (
                    <div className="mt-3 max-w-sm rounded-xl px-3 py-2" style={{ fontSize: 13, backgroundColor: WA.panel }}>{MIC_HELP}</div>
                )}
                {ended && c.recordingNote && (
                    <div className="mt-3 flex items-center gap-1.5" style={{ fontSize: 13, color: WA.muted }}>
                        <span className="w-2 h-2 rounded-full" style={{ backgroundColor: WA.muted }} aria-hidden="true" />
                        {c.recordingNote}
                    </div>
                )}
                {ringingHere && c.notice && (
                    <div role="alert" className="mt-3 flex items-center gap-1.5 rounded-full px-3 py-1.5"
                        style={{ fontSize: 13, backgroundColor: "rgba(255,176,46,0.14)", color: WA.amber }}>
                        <Icon name="wifi-off" size={15} /> {c.notice}
                    </div>
                )}
            </div>

            {/* The controls. Pointing at (or tabbing through) them pauses a
                wrap-up's auto-close — the rest of the card doesn't, or a
                resting mouse would keep "Answered by Ann" up forever. Only a
                pointer that MOVES here counts: the one resting where End / Decline
                was a moment ago (the wrap-up's buttons appear under it) would
                otherwise hold "Call cancelled" up until the agent nudged it. */}
            <div className="w-full max-w-lg mx-auto px-3 sm:px-4 pb-6 pt-2 md:pt-6"
                onMouseMove={(e) => { if (!hold && (e.movementX || e.movementY)) setHold(true); }}
                onMouseLeave={() => setHold(false)}
                onKeyDown={() => { if (!hold) setHold(true); }}>
                {ringingHere && (
                    <div className="flex flex-col items-center gap-3">
                        <div className="w-full max-w-[340px] flex items-end justify-between px-2">
                            <RoundBtn label="Decline" a11y="Decline call" icon="phone-off" color={WA.red} size={60}
                                onClick={c.decline} />
                            <RoundBtn label="Answer" a11y="Answer call" icon="phone-fill" color={tint.answer} size={72}
                                onClick={c.answer} btnRef={answerRef} />
                        </div>
                        <button type="button" onClick={c.callbackLater}
                            className="rounded-full px-4 hover:bg-white/5 flex items-center gap-1.5"
                            style={{ minHeight: 44, fontSize: 14, color: WA.text }}>
                            <Icon name="callback" size={16} /> Call back later
                        </button>
                    </div>
                )}

                {(live || phase === "ending") && (
                    <div className="relative rounded-[28px] px-1 sm:px-2 py-3 flex items-start justify-around sm:gap-1"
                        style={{ backgroundColor: WA.panel }}>
                        <RoundBtn label="Mute" a11y="Mute microphone" icon={c.muted ? "mic-off" : "mic"} size={56}
                            color={c.muted ? WA.text : "rgba(255,255,255,0.08)"} fg={c.muted ? WA.bg : WA.text}
                            pressed={c.muted} onClick={c.toggleMute} disabled={phase === "ending"} />
                        {(phase === "connecting" || inCall) && audioSupported && (
                            <div className="relative">
                                <RoundBtn label="Audio" a11y="Audio devices" icon="audio" size={56} color="rgba(255,255,255,0.08)" fg={WA.text}
                                    btnRef={audioBtnRef} expanded={audioOpen} onClick={() => setAudioOpen(!audioOpen)} />
                                {audioOpen && <AudioMenu onClose={() => { setAudioOpen(false); audioBtnRef.current?.focus({ preventScroll: true }); }} />}
                            </div>
                        )}
                        {inCall && (
                            <RoundBtn label="Chat" a11y={`Open chat with ${who} — the call keeps going`} icon="chat" size={56} color="rgba(255,255,255,0.08)" fg={WA.text}
                                onClick={c.openChat} />
                        )}
                        {inCall && (
                            <RoundBtn label="Minimise" icon="minimise" size={56} color="rgba(255,255,255,0.08)" fg={WA.text}
                                onClick={c.minimise} />
                        )}
                        <RoundBtn label="End" a11y="End call" icon="phone-off" size={56} color={WA.red} onClick={c.hangup}
                            disabled={phase === "ending"} />
                    </div>
                )}

                {ended && (
                    <div className="flex flex-wrap items-center justify-center gap-2">
                        {actions.map((a, i) => (
                            <button key={a.label} type="button" onClick={a.onClick} disabled={a.busy || a.disabled}
                                title={a.title}
                                ref={i === 0 ? primaryRef : undefined}
                                // Three choices don't fit one row on a phone: the main one
                                // gets its own full-width row, the others sit under it.
                                className={`rounded-full px-5 font-semibold disabled:opacity-60 ${
                                    a.primary && actions.length > 2 ? "basis-full sm:basis-auto" : "flex-1 sm:flex-none max-w-[200px]"}`}
                                style={{
                                    minHeight: 48, fontSize: 15,
                                    backgroundColor: a.primary ? tint.button : "rgba(255,255,255,0.08)",
                                    color: a.primary ? "#fff" : WA.text,
                                }}>
                                {a.label}
                            </button>
                        ))}
                    </div>
                )}
            </div>
            </div>
        </div>
        </>
    );
}

/** The view under the call card: inert (not focusable, not read out) while the
 *  card covers it, so keyboard and screen-reader users stay on the call. Its
 *  children come from the dashboard and are not re-rendered by call changes. */
export function CallCovered({ children, className }: { children: React.ReactNode; className?: string }) {
    const presence = useCallPresence();
    const covered = !!presence?.covering;
    return <div className={className} inert={covered} aria-hidden={covered || undefined}>{children}</div>;
}

// ── The minimised call + the "allowed calls" banner — a slim strip in the
// layout flow at the top of the content area (never over a toast or the composer).
export function CallBar(): React.ReactElement | null {
    const c = useCall();
    const expandRef = useRef<HTMLButtonElement>(null);
    const phase = c?.phase ?? "idle";
    const barShown = !!c?.minimised && phase !== "idle";
    // Minimising unmounts the card — its focus would fall to <body>. Hand it
    // to the bar instead (unless the agent already moved on, e.g. Chat
    // focused the reply box).
    useEffect(() => {
        if (!barShown) return;
        const t = requestAnimationFrame(() => {
            const a = document.activeElement;
            if (!a || a === document.body) expandRef.current?.focus({ preventScroll: true });
        });
        return () => cancelAnimationFrame(t);
    }, [barShown]);
    if (!c) return null;

    if (phase === "idle" || (phase === "ended" && !c.minimised)) {
        if (!c.granted || phase !== "idle") return null;
        const first = firstName({ name: c.granted.name, from: c.granted.waId, channel: c.granted.channel });
        return (
            <div role="status" data-callui="" className="flex items-center gap-3 px-4 flex-shrink-0"
                style={{ minHeight: 48, backgroundColor: WA.bg2, color: WA.text }}>
                <style>{STYLES}</style>
                <ChannelGlyph channel={c.granted.channel} size={18} />
                <span className="flex-1 min-w-0 truncate" style={{ fontSize: 14 }}>
                    <b className="font-semibold">{first}</b> allowed {c.granted.channel === "messenger" ? "Messenger calls" : "calls"}
                </span>
                <button type="button" onClick={c.callGranted}
                    className="rounded-full px-4 font-semibold flex items-center gap-1.5"
                    style={{ minHeight: 44, fontSize: 14, backgroundColor: accent(c.granted.channel).button, color: "#fff" }}>
                    <Icon name="phone" size={15} /> Call now
                </button>
                <button type="button" onClick={c.dismissGranted} aria-label="Dismiss"
                    className="rounded-full flex items-center justify-center hover:bg-white/5"
                    style={{ width: 44, height: 44, color: WA.muted }}>
                    <Icon name="x" size={18} />
                </button>
            </div>
        );
    }
    if (!c.minimised) return null;

    const who = callerLabel(c.call);
    if (phase === "ended") {
        // A wrap-up that arrived while minimised: the words + its main action.
        const primary = wrapUpActions(c, c.expand).find((a) => a.primary);
        return (
            <div data-callui="" className="flex items-center gap-2 px-3 flex-shrink-0"
                style={{ minHeight: 48, backgroundColor: WA.bg2, color: WA.text }}>
                <style>{STYLES}</style>
                <button ref={expandRef} type="button" onClick={c.expand} className="flex-1 min-w-0 flex items-center gap-2 text-left"
                    style={{ minHeight: 44 }} aria-label={`Show call with ${who}`}>
                    <span className="flex-shrink-0"><ChannelGlyph channel={c.call?.channel} size={16} color={WA.muted} /></span>
                    {/* Two lines: the outcome is the news — it must never be the part cut off. */}
                    <span className="min-w-0 flex flex-col leading-tight">
                        <b className="font-semibold truncate" style={{ fontSize: 13 }}>{who}</b>
                        <span className="truncate" style={{ fontSize: 13, color: WA.muted }}>{outcomeWords(c.outcome, c)}</span>
                    </span>
                </button>
                {primary && (
                    <button type="button" onClick={primary.onClick} disabled={primary.busy || primary.disabled}
                        className="rounded-full px-3 font-semibold flex-shrink-0"
                        style={{ minHeight: 44, fontSize: 13, backgroundColor: accent(c.call?.channel).button, color: "#fff" }}>{primary.label}</button>
                )}
                <button type="button" onClick={c.dismiss}
                    className="rounded-full px-3 flex-shrink-0 hover:bg-white/5"
                    style={{ minHeight: 44, fontSize: 13, color: WA.text }}>Done</button>
            </div>
        );
    }

    const reconnecting = phase === "reconnecting";
    const dot = reconnecting ? WA.amber : WA.green;
    return (
        <div data-callui="" role="region" aria-label="Current call" className="flex-shrink-0" style={{ backgroundColor: WA.bg2, color: WA.text }}>
            <style>{STYLES}</style>
            <div className="flex items-center gap-1 pl-3 pr-2" style={{ minHeight: 48 }}>
                <button ref={expandRef} type="button" onClick={c.expand} aria-label={`Show call with ${who}`}
                    className="flex-1 min-w-0 flex items-center gap-2 text-left" style={{ minHeight: 44 }}>
                    <span className="w-2.5 h-2.5 rounded-full flex-shrink-0" style={{ backgroundColor: dot }} aria-hidden="true" />
                    {c.call?.channel === "messenger" && <span className="flex-shrink-0"><MessengerGlyph size={14} /></span>}
                    <span className="truncate font-semibold" style={{ fontSize: 14 }}>{who}</span>
                    <span className="flex items-center gap-1 flex-shrink-0 tabular-nums"
                        style={{ fontSize: 13, color: reconnecting ? WA.amber : WA.muted }}>
                        {reconnecting && <Icon name="wifi-off" size={14} />}
                        {phase === "active" && c.answeredAt
                            ? <span aria-hidden="true"><Elapsed since={c.answeredAt} /></span>
                            : <span aria-hidden="true">{PHASE_WORDS[phase]}</span>}
                        {phase === "active" && c.recording && <span className="ml-1" style={{ color: "#FF6B81" }}>● Rec</span>}
                    </span>
                </button>
                {(phase === "active" || phase === "reconnecting") && (
                    <button type="button" onClick={c.openChat} aria-label={`Open chat with ${who}`} title="Open chat — the call keeps going"
                        className="rounded-full flex items-center justify-center flex-shrink-0 hover:bg-white/5"
                        style={{ width: 44, height: 44, color: WA.text }}>
                        <Icon name="chat" size={18} />
                    </button>
                )}
                <button type="button" onClick={c.toggleMute} aria-label="Mute microphone" aria-pressed={c.muted}
                    disabled={phase === "ending"}
                    className="rounded-full flex items-center justify-center flex-shrink-0"
                    style={{ width: 44, height: 44, backgroundColor: c.muted ? WA.text : "transparent", color: c.muted ? WA.bg : WA.text }}>
                    <Icon name={c.muted ? "mic-off" : "mic"} size={18} />
                </button>
                <button type="button" onClick={c.hangup} aria-label="End call" disabled={phase === "ending"}
                    className="rounded-full flex items-center justify-center flex-shrink-0"
                    style={{ width: 44, height: 44, backgroundColor: WA.red, color: "#fff" }}>
                    <Icon name="phone-off" size={18} />
                </button>
            </div>
            <WaitingBanner compact />
        </div>
    );
}

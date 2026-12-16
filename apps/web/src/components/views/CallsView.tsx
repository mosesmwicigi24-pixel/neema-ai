"use client";

// Call history and detail share the live call context and server records.
import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { callsApi, type ApiCall, type CallTranscriptResp, type CustomerGlance } from "@/lib/api";
import { useWs } from "@/lib/websocket";
import { useCall, channelOf } from "@/lib/callContext";
import Image from "next/image";
import { Check } from "lucide-react";
import { callStatus, fmtCallDuration, upsertCall, CALL_ICON_PATH, speakerTurns, dayDate } from "@/lib/callStatus";
import type { SharedViewProps, OpenChatRequest } from "@/types";
import { countryName, dayLabel, formatPhone } from "@/lib/utils";
import { CustomerSidebar, type CustomerProfileOverview } from "@/components/ui/CustomerSidebar";
import { Avatar } from "@/components/ui/Avatar";
import { callBackHandle, isWhatsAppAccountId, mediaSrc } from "@/lib/callCard";
import { callBackHistory } from "@/lib/callHistory";
import s from "./CallsView.module.css";

const whoOf = (c: ApiCall) => c.name || (c.wa_id ? `+${c.wa_id}` : channelOf(c.channel) === "messenger" ? "Messenger caller" : "Unknown caller");
/** The customer's handle on the call's channel (wa_id, or the PSID). */
const handleOf = callBackHandle;

const CH_BADGE = { whatsapp: { label: "WhatsApp" }, messenger: { label: "Messenger" } } as const;

const glyphSize = {
    missed: 23, incoming: 23, callback: 18, phone: 18, notification: 16, back: 16,
    chat: 15, play: 15, wave: 19, chevron: 14, reply: 15, "detail-phone": 15,
} as const;

function CallGlyph({ name }: { name: keyof typeof glyphSize }) {
    const size = glyphSize[name];
    return <span className={s.glyph} aria-hidden="true">
        <Image src={`/calls/light/${name}.svg`} width={size} height={size} alt="" unoptimized/>
        <Image src={`/calls/dark/${name}.svg`} width={size} height={size} alt="" unoptimized/>
    </span>;
}

function ChannelBadge({ channel }: { channel: keyof typeof CH_BADGE }) {
    return <span className={s.channelBadge} data-call-channel={channel}>
        <Image src={`/inbox/${channel}.png`} width={14} height={14} alt="" unoptimized/>
        {CH_BADGE[channel].label}
    </span>;
}

const initialsOf = (who: string): React.ReactNode => {
    const i = who.replace("+", "").split(/\s+/).filter(Boolean).map((w) => w[0]).slice(0, 2).join("").toUpperCase();
    // A bare number has no initials — show a handset, as the call card does.
    return !i || /^\d/.test(i) ? <PhoneGlyph size={16} /> : i;
};

const timeFormat = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit" });
const clock = (value?: string | null) => {
    const time = Date.parse(value ?? "");
    return Number.isFinite(time) ? timeFormat.format(time) : "";
};

function CallIcon({ c, size = 13 }: { c: ApiCall; size?: number }) {
    const st = callStatus(c);
    return (
        <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2.2}
            strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" className="flex-shrink-0">
            <path d={CALL_ICON_PATH[st.icon]} />
        </svg>
    );
}

// WhatsApp voicemail: the audio itself is a normal message in the chat.
const VoicemailGlyph = ({ size = 13 }: { size?: number }) => (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2.2}
        strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" className="flex-shrink-0">
        <circle cx="6" cy="12" r="3.5" /><circle cx="18" cy="12" r="3.5" /><path d="M6 15.5h12" />
    </svg>
);
/** Meta's restriction reasons, in words an agent can act on. */
const RESTRICTION_WORDS: Record<string, string> = {
    LOW_BUSINESS_INITIATED_CALLING_QUALITY: "too many of our calls were rated poorly",
    RESTRICTED_BUSINESS_INITIATED_CALLING: "customers reported or blocked our calls",
    LOW_USER_INITIATED_CALLING_QUALITY: "customers rated their calls to us poorly",
    USER_INITIATED_CALLS_LOW_PICKUP_RATE: "too many customer calls went unanswered",
    RESTRICTED_USER_INITIATED_CALLING_CALL_BUTTON_HIDDEN: "the call button is hidden from customers for now",
    RESTRICTED_USER_INITIATED_CALLING: "customers can't call us for now",
};
const restrictionReason = (reasons: string[]): string =>
    reasons.map((r) => RESTRICTION_WORDS[r] ?? r.toLowerCase().replace(/_/g, " ")).join("; ") || "calling quality";

const PhoneGlyph = ({ size = 16 }: { size?: number }) => (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2}
        strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d={CALL_ICON_PATH.live} />
    </svg>
);

interface CallsViewProps extends SharedViewProps {
    /** Open the customer's chat — by thread id when the row has one (else the
     *  number), optionally with a reply pre-filled in the composer (not sent). */
    onOpenConversation?: (req: OpenChatRequest) => void;
    /** Deep-link (e.g. from the hub's order page): focus this customer's calls. */
    focusWaId?: string | null;
    onConsumeFocus?: () => void;
}

// The transcript + AI summary + insights for one call. Lazily fetches the
// transcript, offers on-demand transcription (the free path — CPU is spent
// only when you ask), and polls while it runs.
function CallTranscript({ call, onUseReply }: { call: ApiCall; onUseReply?: (text: string) => void }): React.ReactElement {
    const callId = call.call_id;
    const [data, setData] = useState<CallTranscriptResp | null>(null);
    const [failed, setFailed] = useState(false);
    const [showFull, setShowFull] = useState(false);
    const [playing, setPlaying] = useState(false);
    const [busy, setBusy] = useState(false);
    const [err, setErr] = useState<string | null>(null);
    const request = useRef<symbol | null>(null);

    const load = useCallback(async () => {
        const current = Symbol();
        request.current = current;
        try {
            const next = await callsApi.transcript(callId);
            if (current !== request.current) return;
            if (next.call_id !== callId) { setFailed(true); return; }
            setData(next);
            setFailed(false);
        } catch {
            if (current === request.current) setFailed(true);
        }
    }, [callId]);
    useEffect(() => {
        void load();
        return () => { request.current = null; };
    }, [load, call.has_recording, call.has_transcript, call.transcript_status, call.summary]);
    const state = data?.state ?? (data?.status === "pending" ? "queued"
        : data?.status?.startsWith("failed") ? "failed" : data?.status);
    const endedAt = Date.parse(call.ended_at ?? "");
    const waitingForRecording = !!data && !data.has_recording && !data.transcript && state === "none";
    useEffect(() => {
        const processing = state === "queued" || state === "processing";
        const uploadWindowEnds = endedAt + 120_000;
        if (!processing && !(waitingForRecording && Date.now() < uploadWindowEnds)) return;
        const timer = window.setInterval(() => {
            if (!processing && Date.now() >= uploadWindowEnds) {
                window.clearInterval(timer);
            } else if (document.visibilityState === "visible") {
                void load();
            }
        }, 5000);
        return () => window.clearInterval(timer);
    }, [state, load, endedAt, waitingForRecording]);

    const runTranscribe = async () => {
        setBusy(true);
        setErr(null);
        try { await callsApi.transcribe(callId); await load(); }
        catch { setErr("Couldn’t start transcription. Try again."); }
        finally { setBusy(false); }
    };

    const insights = data?.insights;
    const summary = data?.summary;
    const followUp = insights?.follow_up_message?.trim();
    const src = mediaSrc(data?.recording_url, process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000/api");
    const turns = showFull ? speakerTurns(data?.transcript) : null;
    const facts = [["Products", insights?.products], ["Prices mentioned", insights?.prices],
        ["Objections", insights?.objections], ["Commitments", insights?.commitments]] as const;
    return <div className={s.notes}>
        {failed && <div role="status" className={s.message} data-kind="error">
            <span>Couldn’t load recording details.</span><button type="button" onClick={load}>Retry</button>
        </div>}
        {!data && !failed && <p role="status">Loading recording…</p>}
        {src && (playing ? <audio src={src} controls autoPlay preload="none" aria-label="Call recording"
            onError={() => setErr("Couldn’t play the recording. Reload the recording details to try again.")}/>
            : <button type="button" className={s.play} onClick={() => { setErr(null); setPlaying(true); }}>
                <span><CallGlyph name="play"/></span>
                <span><strong>Play recording</strong>{!!call.duration && <small>{fmtCallDuration(call.duration)}</small>}</span>
                <CallGlyph name="wave"/>
            </button>)}
        {data?.transcript && <div className={s.transcript}>
            <button type="button" aria-expanded={showFull} onClick={() => setShowFull(value => !value)}>
                {showFull ? "Hide" : "Show"} full transcript{data.language ? ` · ${data.language}` : ""}
                <CallGlyph name="chevron"/>
            </button>
            {showFull && (turns ? <ol className={s.speakerTurns} aria-label="Transcript">
                {turns.map((turn, i) => <li key={i}><b>{turn.who}</b><p>{turn.text}</p></li>)}
            </ol> : <p className={s.copy}>{data.transcript}</p>)}
        </div>}
        {(summary || insights) && <div className={s.summary}>
            {summary && <div><h3>Call summary</h3><p className={s.copy}>{summary}</p></div>}
            {insights?.next_action && <div><h3 className={s.accent}>Next step</h3><p>{insights.next_action}</p></div>}
            {facts.map(([title, items]) => items?.length ? <div key={title}>
                <h3>{title}</h3><ul>{items.map((item, i) => <li key={i}>{item}</li>)}</ul>
            </div> : null)}
            {followUp && <div className={s.suggestion}>
                <h3>Suggested follow-up</h3><p className={s.copy}>{followUp}</p>
                {onUseReply && <><button type="button" onClick={() => onUseReply(followUp)}>
                    <CallGlyph name="reply"/>Use as reply
                </button><small>Opens the chat with it in the reply box. Nothing is sent.</small></>}
            </div>}
        </div>}
        {(state === "queued" || state === "processing") && <p role="status">Transcribing recording…</p>}
        {(state === "recorded" || state === "failed") && <div className={s.message} data-kind={state === "failed" ? "error" : undefined}>
            <span>{state === "failed" ? `Transcription failed${data?.failure ? ` · ${data.failure}` : ""}.` : "Recording saved."}</span>
            <button type="button" disabled={busy} onClick={runTranscribe}>
                {busy ? "Starting…" : state === "failed" ? "Retry" : "Transcribe & summarise"}
            </button>
        </div>}
        {data && !data.has_recording && <div className={s.message}>
            <span>No recording is attached to this call.</span>
            {!failed && <button type="button" onClick={load}>Check again</button>}
        </div>}
        {data?.transcript && !summary && state === "done" && <p>No summary is available. Review the transcript for the call details.</p>}
        {data?.has_recording && !src && <p>The recording couldn’t be loaded.</p>}
        {err && <div role="status" className={s.message} data-kind="error">
            <span>{err}</span>
            {playing && <button type="button" onClick={() => { setPlaying(false); setErr(null); void load(); }}>Reload</button>}
        </div>}
    </div>;
}

// rang → answered by → ended, with the waits and the talk time.
function Timeline({ c }: { c: ApiCall }) {
    const out = c.direction === "outbound";
    const st = callStatus(c);
    const secs = (a?: string | null, b?: string | null) => {
        const delta = Date.parse(b ?? "") - Date.parse(a ?? "");
        return Number.isFinite(delta) ? Math.max(0, Math.round(delta / 1000)) : null;
    };
    const rang = secs(c.started_at, c.answered_at ?? c.ended_at);
    const steps: { label: string; at?: string | null; color: string }[] = [
        { label: out ? `Called${c.agent_name ? ` by ${c.agent_name}` : ""}` : "Rang the team", at: c.started_at, color: "var(--calls-information)" },
    ];
    if (c.answered_at) {
        steps.push({
            label: `${out ? "Customer answered" : `Answered${c.agent_name ? ` by ${c.agent_name}` : ""}`}${rang !== null ? ` · after ${rang}s` : ""}`,
            at: c.answered_at, color: "var(--calls-positive)",
        });
    }
    if (st.live) {
        steps.push({ label: st.word, color: "var(--calls-positive)" });
    } else {
        const talk = c.duration ?? secs(c.answered_at, c.ended_at);
        const words = c.audio_failed ? st.word : c.answered_at || ["completed", "ended"].includes(c.status)
            ? `Ended${talk ? ` · ${fmtCallDuration(talk)} talk time` : ""}`
            : `${st.word}${rang !== null && !c.answered_at ? ` · rang ${rang}s` : ""}`
              + (c.agent_name && ["declined", "callback", "cancelled"].includes(c.status) ? ` · ${c.agent_name}` : "");
        steps.push({ label: words, at: c.ended_at, color: c.audio_failed || st.icon === "missed" ? "var(--calls-danger)" : "var(--calls-positive)" });
    }
    return (
        <ol className={s.timelineSteps}>
            {steps.map((step, i) => <li key={i}>
                <span className={s.timelineDot} style={{ background: step.color }} aria-hidden="true"/>
                <span>{step.label}</span>
                {step.at && <time dateTime={step.at}>{clock(step.at)}</time>}
            </li>)}
        </ol>
    );
}

function CallDetail({ c, recent, onBack, onCallBack, onOpenChat, onUseReply, onFollowUpDone, busyDone, callBusy, isMobile }: {
    c: ApiCall; onBack: () => void; onCallBack?: () => void; onOpenChat?: () => void;
    onUseReply?: (text: string) => void;
    onFollowUpDone: () => void; busyDone: boolean; callBusy: boolean; isMobile: boolean; recent?: boolean;
}) {
    const who = whoOf(c);
    const status = callStatus(c);
    const hasNotes = c.has_recording || c.summary || c.insights || (c.transcript_status && c.transcript_status !== "none");
    const connected = !c.audio_failed && (c.answered_at || ["completed", "ended"].includes(c.status));
    return <article className={s.detail} data-call-panel={recent ? "recent" : "selected"} data-call-id={c.call_id}
        aria-label={recent ? `Recent callback, ${who}` : `Call details, ${who}`}>
        <div className={s.detailTop}>
            <button type="button" onClick={onBack} className={s.back}
                aria-label={isMobile ? "Back to all calls" : recent ? "Close recent callback" : "Close call details"}>
                <CallGlyph name="back"/>{isMobile ? "All calls" : "Close"}
            </button>
            {c.follow_up_open && <span className={s.followTag}>Follow-up open</span>}
        </div>
        <div className={s.identity}>
            <span className={s.initials} aria-hidden="true">{initialsOf(who)}</span>
            <div><h1>{who}</h1>{c.name && c.wa_id
                ? <p>{formatPhone(c.wa_id)}</p>
                : !isMobile && <p>{CH_BADGE[channelOf(c.channel)].label} contact</p>}</div>
        </div>
        <div className={s.callMeta}>
            <ChannelBadge channel={channelOf(c.channel)}/>
            <span className={s.statusBadge} data-positive={!c.audio_failed && (status.live || status.icon === "in" && Boolean(c.answered_at))}>
                <CallIcon c={c}/>{c.status === "missed" ? "Missed call" : status.word}
            </span>
            {!!c.duration && <span>· {fmtCallDuration(c.duration)}</span>}
            {c.has_voicemail && <span><VoicemailGlyph/> Voicemail</span>}
        </div>
        <div className={s.detailActions}>
            {onCallBack && <button type="button" className={s.primary} onClick={onCallBack} disabled={callBusy}>
                <CallGlyph name="detail-phone"/>{callBusy ? "On a call" : "Call back"}
            </button>}
            {onOpenChat && <button type="button" className={s.secondary} onClick={onOpenChat}>
                <CallGlyph name="chat"/>{c.has_voicemail ? "Open chat to listen" : "Open chat"}
            </button>}
        </div>
        {c.follow_up_open && <button type="button" className={s.markDone} onClick={onFollowUpDone} disabled={busyDone}>
            {busyDone ? "Saving…" : "Mark follow-up done"}
        </button>}
        <section className={s.recording}>
            <h2>Recording &amp; notes</h2>
            {hasNotes || connected ? <CallTranscript call={c} onUseReply={onUseReply}/>
                : <p>{status.live ? "The call is still going." : "The call didn’t connect. There’s no recording."}</p>}
        </section>
        <section className={s.timeline}>
            <div className={s.sectionHeading}><h2>Timeline</h2><span>{dayLabel(c.started_at)}</span></div>
            <Timeline c={c}/>
        </section>
    </article>;
}

function CustomerPanel({ mobile, name, ...props }: Pick<React.ComponentProps<typeof CustomerSidebar>,
    "conversation" | "onToast" | "onClose" | "onOpenIdentity"> & { mobile: boolean; name: string }) {
    const [score, setScore] = useState<number | null>(null);
    const [overview, setOverview] = useState<CustomerProfileOverview | null>(null);
    const onSummary = useCallback((_id: string, facts: CustomerGlance) => setScore(facts.lead_score ?? null), []);
    const profile = <CustomerSidebar {...props} onSummary={onSummary} onOverview={mobile ? undefined : setOverview} className={s.profile}/>;
    const channel = channelOf(props.conversation.channel);
    const label = CH_BADGE[channel].label;
    const country = overview?.country || (overview?.country_iso && countryName(overview.country_iso));
    const stage = overview?.lead_stage?.replaceAll("_", " ");
    const phone = formatPhone(overview?.phone || props.conversation.wa_id);
    const validScore = typeof score === "number" && Number.isFinite(score) ? Math.max(0, Math.min(100, Math.round(score))) : null;
    return mobile ? <details className={s.customer}>
        <summary><span><strong>Customer</strong><small>{name}</small></span>
            {score !== null && <span className={s.score}><strong>{score}/100</strong><small>Lead score</small></span>}
            <CallGlyph name="chevron"/>
        </summary>
        {profile}
    </details> : <section className={s.desktopCustomer}>
        <details className={s.customer}>
            <summary><span>Customer</span><CallGlyph name="chevron"/></summary>
            {profile}
        </details>
        <div className={s.customerOverview}>
            <div className={s.customerIdentity}>
                <Avatar name={overview?.name || name} customerKey={props.conversation.external_id || name} size={40}/>
                <div><strong>{overview?.name || name}</strong><small>{label} profile</small>
                    {phone && <small>{phone}</small>}</div>
            </div>
            {(stage || country) && <div className={s.customerTags}>
                {stage && <span>{stage}</span>}{country && <span>{country}</span>}
            </div>}
            {validScore !== null && <div className={s.customerScore}>
                <div><span>Lead score</span><strong>{validScore}/100</strong></div>
                <meter min={0} max={100} value={validScore} aria-label="Lead score"/>
            </div>}
            <ChannelBadge channel={channel}/>
        </div>
    </section>;
}

function Skeleton() {
    return <div aria-busy="true" aria-label="Loading calls" className={s.skeleton}>
        {Array.from({ length: 4 }, (_, i) => <div key={i}/>)}
    </div>;
}

export function CallsView({ isMobile, onOpenConversation, onToast, focusWaId, onConsumeFocus }: CallsViewProps): React.ReactElement {
    const ws = useWs();
    const callCtx = useCall();
    const [calls, setCalls] = useState<ApiCall[] | null>(null);
    const [loadError, setLoadError] = useState(false);
    const [filter, setFilter] = useState<"all" | "follow_up">("all");
    // Channel chip: every call, or only WhatsApp / only Messenger.
    const [chFilter, setChFilter] = useState<"all" | "whatsapp" | "messenger">("all");
    const [followUps, setFollowUps] = useState<ApiCall[] | null>(null);
    // Clicking a call opens its details + the caller's FULL CRM panel right
    // here (profile, lead score, orders) — no bouncing to the inbox.
    const [selectedId, setSelectedId] = useState<string | null>();
    const [dismissedCallback, setDismissedCallback] = useState<string | null>(null);
    const [busyDone, setBusyDone] = useState<string | null>(null);
    const [online, setOnline] = useState(true);
    const [notifyHidden, setNotifyHidden] = useState(true);
    const [confirm, setConfirm] = useState<ApiCall | null>(null);
    const [lastCallback, setLastCallback] = useState<{ originalId: string; previousAttempt?: string } | null>(null);
    const callbackDialog = useRef<HTMLDialogElement>(null);
    const screen = useRef<HTMLDivElement>(null);
    const historyTop = useRef(0);
    const openedRow = useRef<string | null>(null);
    const listRequest = useRef<symbol | null>(null);

    const load = useCallback(() => {
        const current = Symbol();
        listRequest.current = current;
        Promise.all([callsApi.list({ limit: 100 }), callsApi.list({ view: "follow_up", limit: 100 })])
            .then(([all, pending]) => {
                if (current !== listRequest.current) return;
                setCalls(all);
                setFollowUps(pending);
                setLoadError(false);
            })
            .catch(() => { if (current === listRequest.current) setLoadError(true); });
    }, []);
    useEffect(() => {
        load();
        // Mobile browsers can suspend live events while the dashboard is in the background.
        const refreshWhenVisible = () => {
            if (document.visibilityState === "visible") load();
        };
        document.addEventListener("visibilitychange", refreshWhenVisible);
        const timer = window.setInterval(refreshWhenVisible, 60000);
        return () => {
            listRequest.current = null;
            document.removeEventListener("visibilitychange", refreshWhenVisible);
            window.clearInterval(timer);
        };
    }, [load]);

    useEffect(() => {
        const sync = () => setOnline(navigator.onLine);
        sync();
        const back = () => { sync(); load(); };
        window.addEventListener("online", back);
        window.addEventListener("offline", sync);
        return () => { window.removeEventListener("online", back); window.removeEventListener("offline", sync); };
    }, [load]);

    // Offer background-tab call notifications once, here where calls are the topic.
    useEffect(() => {
        try { setNotifyHidden(!!localStorage.getItem("neema:call-notify-dismissed")); } catch { setNotifyHidden(false); }
    }, []);

    // Live: rows change in place. call_update carries the full row; the other
    // events patch the fields they know about.
    const patchRow = useCallback((callId: string, fields: Partial<ApiCall>) => {
        const apply = (list: ApiCall[] | null) =>
            list ? list.map((c) => (c.call_id === callId ? { ...c, ...fields } : c)) : list;
        setCalls(apply);
        setFollowUps(apply);
    }, []);
    const reloadSoon = useRef<ReturnType<typeof setTimeout> | null>(null);
    useEffect(() => {
        if (!ws) return;
        const on = (e: { type?: string; call?: ApiCall; call_id?: string; outcome?: string; duration?: number | null;
                         agent_name?: string | null; agent_id?: string | null; direction?: string; audio_failed?: boolean }) => {
            if (e?.type === "call_update" && e.call) {
                const row = e.call;
                setCalls((prev) => (prev ? upsertCall(prev, row) : prev));
                setFollowUps((prev) => {
                    if (!prev) return prev;
                    const rest = prev.filter((c) => c.call_id !== row.call_id);
                    return row.follow_up_open ? upsertCall(rest, row) : rest;
                });
            } else if (e?.type === "call_ended" && e.call_id) {
                patchRow(e.call_id, {
                    status: e.outcome || "completed",
                    ...(e.audio_failed ? { audio_failed: true, duration: null } :
                        e.duration != null ? { duration: e.duration } : {}),
                    ...(e.agent_name ? { agent_name: e.agent_name } : {}),
                    ended_at: new Date().toISOString(),
                });
                // A connected call can resolve an earlier follow-up on the server.
                if (reloadSoon.current) clearTimeout(reloadSoon.current);
                reloadSoon.current = setTimeout(load, 1000);
            } else if (e?.type === "call_answered" && e.call_id) {
                patchRow(e.call_id, { status: "answered", answered_at: new Date().toISOString(),
                    ...(e.agent_name ? { agent_name: e.agent_name } : {}) });
            }
        };
        ws.on("event", on);
        return () => { ws.off("event", on); if (reloadSoon.current) clearTimeout(reloadSoon.current); };
    }, [ws, patchRow, load]);

    // Deep-link focus: once the log has loaded, open the caller panel for the
    // customer the link named. Waits for `calls` so a cold navigation from the
    // hub doesn't consume the key against an empty list.
    useEffect(() => {
        if (!focusWaId || calls === null) return;
        const key = focusWaId.replace(/^\+/, "");
        const match = [...calls]
            .sort((a, b) => (b.started_at ?? "").localeCompare(a.started_at ?? ""))
            .find((c) => c.wa_id === key);
        if (match) setSelectedId(match.call_id);
        else onToast?.("No calls with this customer yet — showing the full call log.", "warning");
        onConsumeFocus?.();
    }, [focusWaId, calls, onConsumeFocus, onToast]);

    const allCalls = useMemo(() => {
        if (!calls) return null;
        const byId = new Map(calls.map(row => [row.call_id, row]));
        for (const pending of followUps ?? []) {
            if (!byId.has(pending.call_id)) byId.set(pending.call_id, pending);
        }
        return [...byId.values()].sort((a, b) => (b.started_at ?? "").localeCompare(a.started_at ?? ""));
    }, [calls, followUps]);
    const callbacks = useMemo(() => callBackHistory(allCalls ?? []), [allCalls]);
    const listed = filter === "follow_up" ? followUps : allCalls;
    const shown = useMemo(() => (listed && chFilter !== "all" ? listed.filter((c) => channelOf(c.channel) === chFilter) : listed),
        [listed, chFilter]);
    const messengerOut = !!callCtx?.channels?.messenger?.outbound;
    const anyMessenger = messengerOut || !!callCtx?.channels?.messenger?.inbound
        || (calls ?? []).some((c) => channelOf(c.channel) === "messenger");
    const followCount = followUps?.length;
    const latestCallback = !isMobile ? allCalls?.find(row => {
        const callback = callbacks.get(row.call_id);
        return callback?.answered && callback.attempt.call_id === row.call_id;
    }) : undefined;
    const initialSelection = !isMobile && selectedId === undefined
        ? shown?.find(row => row.follow_up_open) ?? shown?.find(row => row.call_id !== latestCallback?.call_id)
        : undefined;
    const visibleSelectionId = selectedId ?? initialSelection?.call_id;
    const selected = useMemo(
        () => allCalls?.find(row => row.call_id === visibleSelectionId) ?? null,
        [visibleSelectionId, allCalls]);
    const recent = latestCallback && latestCallback.call_id !== dismissedCallback &&
        latestCallback.call_id !== selected?.call_id ? latestCallback : undefined;
    useEffect(() => {
        if (initialSelection) setSelectedId(current => current === undefined ? initialSelection.call_id : current);
    }, [initialSelection]);

    const groups = useMemo(() => {
        const out: { label: string; rows: ApiCall[] }[] = [];
        for (const c of shown ?? []) {
            const label = dayLabel(c.started_at);
            const last = out[out.length - 1];
            if (last && last.label === label) last.rows.push(c);
            else out.push({ label, rows: [c] });
        }
        return out;
    }, [shown]);

    // A call back goes out on the call's own app — Messenger only while it can call.
    const canCallBack = useCallback((c: ApiCall) =>
        channelOf(c.channel) === "messenger" ? !!c.external_id && messengerOut : !!c.wa_id || isWhatsAppAccountId(c.external_id),
        [messengerOut]);
    const callBack = useCallback(async (c: ApiCall) => {
        if (!canCallBack(c)) return;
        if (!callCtx) return onToast("Calling unavailable", "error");
        const ch = channelOf(c.channel);
        try {
            const result = await callCtx.initiateCall(handleOf(c), c.name, c.conversation_id ?? null, { channel: ch });
            if (!result.ok) onToast(result.error || "Couldn’t place the call", "error");
        } catch {
            onToast("Couldn’t place the call. Try again.", "error");
        }
    }, [callCtx, onToast, canCallBack]);

    function askCallback(call: ApiCall) {
        if (!canCallBack(call) || callBusy) return;
        setConfirm(call);
        callbackDialog.current?.showModal();
    }

    function confirmCallback() {
        if (!confirm || callBusy) return;
        const previousAttempt = callbacks.get(confirm.call_id)?.attempt.call_id;
        setLastCallback({ originalId: confirm.call_id, previousAttempt });
        callbackDialog.current?.close();
        void callBack(confirm);
    }

    const phase = callCtx?.phase;
    const callId = callCtx?.call?.callId;
    useEffect(() => {
        if (phase === "ended" && callId && callId !== "pending") load();
    }, [phase, callId, load]);

    useLayoutEffect(() => {
        if (!isMobile || !screen.current) return;
        if (selectedId) {
            screen.current.scrollTop = 0;
            screen.current.querySelector<HTMLButtonElement>('[aria-label="Back to all calls"]')?.focus({ preventScroll:true });
        } else if (openedRow.current) {
            screen.current.scrollTop = historyTop.current;
            const row = Array.from(screen.current.querySelectorAll<HTMLButtonElement>("[data-call-detail]"))
                .find(button => button.dataset.callDetail === openedRow.current);
            row?.focus({ preventScroll:true });
            openedRow.current = null;
        }
    }, [isMobile, selectedId]);

    // No second call while one rings, is placed, live or ending.
    const callBusy = !!callCtx && callCtx.phase !== "idle" && callCtx.phase !== "ended";

    // Back to the customer's chat — the row's thread when it has one, else the
    // number (a caller who never messaged gets a clear "no chat yet" pane
    // there). A live call keeps running, minimised.
    const openChat = useCallback(async (c: ApiCall, prefill?: string) => {
        const handle = handleOf(c);
        if (!onOpenConversation || (!handle && !c.conversation_id)) return;
        try {
            let conversationId = c.conversation_id ?? null;
            if (!conversationId && isWhatsAppAccountId(handle)) {
                conversationId = (await callsApi.openConversation(c.call_id)).conversation_id;
            }
            onOpenConversation({ key: handle, conversationId, name: c.name, prefill: prefill ?? null });
        } catch {
            onToast("Couldn’t open the customer’s chat", "error");
        }
    }, [onOpenConversation, onToast]);
    const openChatFor = (c: ApiCall) =>
        onOpenConversation && (handleOf(c) || c.conversation_id) ? () => openChat(c) : undefined;

    const markDone = useCallback(async (c: ApiCall) => {
        setBusyDone(c.call_id);
        patchRow(c.call_id, { follow_up_open: false, follow_up_done_at: new Date().toISOString() });
        setFollowUps((prev) => (prev ? prev.filter((x) => x.call_id !== c.call_id) : prev));
        try { await callsApi.followUpDone(c.call_id); onToast("Follow-up marked done"); }
        catch {
            patchRow(c.call_id, { follow_up_open: true, follow_up_done_at: null });
            setFollowUps((prev) => (prev ? upsertCall(prev, { ...c, follow_up_open: true }) : prev));
            onToast("Couldn't mark it done — try again", "error");
        } finally { setBusyDone(null); }
    }, [patchRow, onToast]);

    // The caller panel: a synthetic conversation handle is enough — the sidebar
    // fetches the real CRM profile by wa_id itself.
    const selMessenger = !!selected && channelOf(selected.channel) === "messenger";
    const selConv = selected && (selMessenger ? selected.external_id : selected.wa_id)
        ? ({
              id: `call:${selected.call_id}`,
              wa_id: selMessenger ? null : selected.wa_id,
              external_id: selMessenger ? selected.external_id : selected.wa_id,
              channel: selMessenger ? "messenger" : "whatsapp",
              name: selected.name,
              last_message_at: selected.started_at,
          } as unknown as React.ComponentProps<typeof CustomerSidebar>["conversation"])
        : null;

    const showList = !isMobile || !selected;
    const notifyOffer = !notifyHidden && callCtx?.notifyPermission === "default";
    const callbackResult = lastCallback && callbacks.get(lastCallback.originalId);
    const changed = callbackResult && callbackResult.attempt.call_id !== lastCallback?.previousAttempt
        ? callbackResult : null;
    const caughtUp = Boolean(followUps && followUps.length === 0 && online && !loadError);
    const caughtUpMessage = changed?.answered
        ? "The last callback was answered. No pending follow-ups in recent calls."
        : "No pending follow-ups in recent calls.";

    function renderRow(c: ApiCall) {
        const who = whoOf(c);
        const st = callStatus(c);
        const callback = callbacks.get(c.call_id);
        const returned = callback?.answered && callback.attempt.call_id === c.call_id;
        const retry = callback && !callback.answered;
        const label = returned ? "Callback answered" : retry ? "No answer" : c.status === "missed" ? "Missed call" : st.word;
        const tone = c.audio_failed || c.follow_up_open || ["missed", "no_answer", "failed", "rejected"].includes(c.status)
            ? "missed" : st.live || returned || c.answered_at || ["completed", "ended"].includes(c.status) ? "answered" : "other";
        const icon = tone === "missed" ? "missed" : returned || c.direction === "outbound" ? "phone" : "incoming";
        const when = clock(c.started_at);
        const isSelected = selected?.call_id === c.call_id || recent?.call_id === c.call_id;
        return <div className={s.row} key={c.call_id} data-tone={tone} data-selected={isSelected}>
            <button type="button" className={s.rowOpen} data-call-detail={c.call_id} aria-pressed={isSelected} onClick={() => {
                if (!isMobile && c.call_id === latestCallback?.call_id) {
                    setDismissedCallback(null);
                    return;
                }
                if (isMobile) {
                    historyTop.current = screen.current?.scrollTop ?? 0;
                    openedRow.current = c.call_id;
                }
                setSelectedId(c.call_id);
            }}
                aria-label={`${who}, ${label}, details, ${CH_BADGE[channelOf(c.channel)].label}`}>
                <span className={s.statusIcon}>{returned && !isMobile
                    ? <Image src="/calls/desktop/returned.svg" alt="" width={22} height={22} unoptimized className={s.returnedGlyph}/>
                    : <CallGlyph name={icon}/>}</span>
                <span className={s.rowCopy}>
                    <strong>{who}</strong>
                    <span className={s.rowResult}>
                        <b>{label}{retry && ` · ${clock(callback.attempt.started_at)}`}</b>
                        {!!c.duration && <span>· {fmtCallDuration(c.duration)}</span>}
                        {c.agent_name && <span>· {c.agent_name.split(" ")[0]}</span>}
                    </span>
                    <span className={s.rowMeta}>
                        <ChannelBadge channel={channelOf(c.channel)}/>
                        {returned && <span>· Originally missed at {clock(callback.original.started_at)}</span>}
                        {c.has_voicemail && <span><VoicemailGlyph size={11}/> Voicemail</span>}
                        {(c.summary || c.has_recording) && <span>· {c.summary ? "Summary" : "Recorded"}</span>}
                    </span>
                </span>
            </button>
            <div className={s.rowActions}>
                {when && <time dateTime={c.started_at ?? undefined}>{retry ? `Missed at ${when}` : when}</time>}
                {canCallBack(c) && <button type="button" data-priority={Boolean(c.follow_up_open)}
                    onClick={() => askCallback(c)} disabled={callBusy} className={s.rowCallback}
                    aria-label={`${retry ? "Retry call to" : "Call back"} ${who} on ${CH_BADGE[channelOf(c.channel)].label}`}>
                    <CallGlyph name={c.follow_up_open ? "callback" : "phone"}/>
                    {c.follow_up_open && (retry ? "Retry call" : "Call back")}
                </button>}
            </div>
        </div>;
    }

    function renderDetail(call: ApiCall, isRecent = false) {
        const chat = openChatFor(call);
        return <CallDetail key={call.call_id} c={call} isMobile={Boolean(isMobile)} recent={isRecent}
            onBack={() => isRecent ? setDismissedCallback(call.call_id) : setSelectedId(null)}
            onCallBack={canCallBack(call) ? () => askCallback(call) : undefined}
            callBusy={callBusy} onOpenChat={chat} onUseReply={chat ? (reply) => openChat(call, reply) : undefined}
            onFollowUpDone={() => markDone(call)} busyDone={busyDone === call.call_id}/>;
    }

    return (
        <div className={s.screen} ref={screen} data-mobile={Boolean(isMobile)}>
            <div className={s.layout} data-split={!isMobile}>
                {showList && <div className={s.history}>
                    <header className={s.overview}>
                        <h1>Calls</h1>
                        <p>{anyMessenger ? "WhatsApp and Messenger voice calls" : "WhatsApp voice calls"}</p>
                        <div className={s.tabs} role="group" aria-label="Filter calls">
                            {([["all", "All calls"], ["follow_up", "Follow-ups"]] as const).map(([id, label]) =>
                                <button key={id} type="button" aria-pressed={filter === id} onClick={() => setFilter(id)}>
                                    {label}
                                    {id === "follow_up" && followCount != null &&
                                        <span className={s.count} data-clear={caughtUp}>{followCount}</span>}
                                </button>)}
                        </div>
                        {anyMessenger && <div className={s.channels} role="group" aria-label="Filter by app">
                            {([["all", "All apps"], ["whatsapp", "WhatsApp"], ["messenger", "Messenger"]] as const).map(([id, label]) =>
                                <button key={id} type="button" aria-pressed={chFilter === id} onClick={() => setChFilter(id)}>
                                    {id === "all" ? label : <ChannelBadge channel={id}/>}
                                </button>)}
                        </div>}
                    </header>

                    {callCtx?.restriction && <div role="alert" className={s.message} data-kind="error">
                        <span>WhatsApp paused business-initiated calling{callCtx.restriction.until ? ` until ${dayDate(callCtx.restriction.until)}` : ""}: {restrictionReason(callCtx.restriction.reasons)}</span>
                        <button type="button" onClick={callCtx.dismissRestriction} aria-label="Dismiss">Dismiss</button>
                    </div>}
                    {!online && <p role="status" className={s.message}>You’re offline. Showing the last loaded calls.</p>}
                    {loadError && <div role="status" className={s.message} data-kind="error">
                        <span>{shown === null ? "Couldn’t load calls." : "Couldn’t refresh the list."}</span>
                        <button type="button" onClick={load}>Retry</button>
                    </div>}

                    <div className={s.sectionHeading}>
                        <h2>{filter === "follow_up" ? "Follow-ups" : "Call history"}</h2>
                        {groups[0] && <span>{groups[0].label}</span>}
                    </div>
                    {changed && !(caughtUp && changed.answered) && <div role="status" className={s.result} data-success={changed.answered}>
                        <strong>{changed.answered ? "Callback answered" : "No answer on callback"}</strong>
                        <p>{whoOf(changed.original)} {changed.answered ? "no longer needs follow-up." : "stays in Needs follow-up."}</p>
                    </div>}
                    {caughtUp && <div className={s.caughtUp}>
                        {filter === "all" && <h3>Needs follow-up</h3>}
                        <div className={s.result} data-success="true">
                            <Check aria-hidden="true" size={18}/>
                            <div><strong>All caught up</strong><p>{caughtUpMessage}</p></div>
                        </div>
                    </div>}
                    {shown === null ? (!loadError && <Skeleton/>) : shown.length === 0 && !caughtUp ? (
                        <p className={s.empty}>{filter === "follow_up" ? "No follow-ups in this view." : "No calls in this view."}</p>
                    ) : null}
                    {groups.map((group, index) => {
                        const pending = group.rows.filter(row => row.follow_up_open);
                        const answered = group.rows.filter(row => !row.follow_up_open && !row.audio_failed &&
                            (row.answered_at || ["answered", "completed", "ended"].includes(row.status)));
                        const audioFailed = group.rows.filter(row => row.audio_failed && !row.follow_up_open);
                        const featured = new Set([...pending, ...answered, ...audioFailed].map(row => row.call_id));
                        const other = group.rows.filter(row => !featured.has(row.call_id));
                        return <section key={group.label} aria-label={group.label} className={s.dayGroup}>
                            {index > 0 && <h3 className={s.dateLabel}>{group.label}</h3>}
                            {pending.length > 0 && <div className={s.pendingRows}>
                                <h3>Needs follow-up</h3>{pending.map(renderRow)}
                            </div>}
                            {answered.length > 0 && <div>
                                <h3 className={s.groupLabel}>Answered calls</h3>
                                <div className={s.rowGroup}>{answered.map(renderRow)}</div>
                            </div>}
                            {audioFailed.length > 0 && <div className={s.rowGroup}>{audioFailed.map(renderRow)}</div>}
                            {other.length > 0 && (featured.size > 0
                                ? <details className={s.other}><summary>Other calls ({other.length})</summary>
                                    <div className={s.rowGroup}>{other.map(renderRow)}</div>
                                </details>
                                : <div className={s.rowGroup}>{other.map(renderRow)}</div>)}
                        </section>;
                    })}

                    {notifyOffer && <section className={s.notifications} aria-label="Call notifications">
                        <CallGlyph name="notification"/>
                        <div><h3>Call notifications</h3><p>Get alerts while Neema is in another tab.</p></div>
                        <div>
                            <button type="button" onClick={() => {
                                setNotifyHidden(true);
                                try { localStorage.setItem("neema:call-notify-dismissed", "1"); } catch { /* private mode */ }
                            }}>Not now</button>
                            <button type="button" onClick={() => callCtx?.requestNotifications()}>Turn on</button>
                        </div>
                    </section>}
                </div>}

                {(recent || selected) && <div className={s.detailColumn} aria-label="Open call details">
                    {recent && renderDetail(recent, true)}
                    {selected && renderDetail(selected)}
                    {selected && selConv && <CustomerPanel key={`customer-${selected.call_id}`} mobile={Boolean(isMobile)} name={whoOf(selected)}
                        conversation={selConv} onToast={onToast} onClose={() => setSelectedId(null)}
                        onOpenIdentity={(_channel, externalId) => onOpenConversation?.({ key: externalId })}/>}
                </div>}
            </div>
            <dialog ref={callbackDialog} className={s.callbackDialog} aria-labelledby="call-confirm-title"
                onClose={event => { if (!event.currentTarget.open) setConfirm(null); }}>
                {confirm && <div className={s.dialogBody}>
                    {isMobile && <span className={s.dialogIcon}><CallGlyph name="callback"/></span>}
                    <p className={s.dialogChannel}>{isMobile ? CH_BADGE[channelOf(confirm.channel)].label : "Callback"}</p>
                    <h2 id="call-confirm-title">Call {whoOf(confirm)}?</h2>
                    <p>Start a voice call on {CH_BADGE[channelOf(confirm.channel)].label}.</p>
                    <div className={s.detailActions}>
                        <button type="button" className={s.secondary} autoFocus onClick={() => callbackDialog.current?.close()}>Cancel</button>
                        <button type="button" className={s.primary} disabled={callBusy} onClick={confirmCallback}>Call back</button>
                    </div>
                </div>}
            </dialog>
        </div>
    );
}

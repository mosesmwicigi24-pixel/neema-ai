"use client";

import { History, Phone } from "lucide-react";
import { skipToken, useInfiniteQuery, useQuery, useQueryClient, type InfiniteData } from "@tanstack/react-query";
import { HistoryIcon, type CallHistoryIconName } from "./CallHistoryIcon";
import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from "react";
import type { Conversation } from "@/types";
import { callsApi, type ApiCall, type ConversationCallPage } from "@/lib/api";
import { callBackHandle, callCardView, fmtDuration, isWhatsAppAccountId } from "@/lib/callCard";
import { useCallPresence } from "@/lib/callContext";
import { callBackHistory } from "@/lib/callHistory";
import { callStatus } from "@/lib/callStatus";
import { CallHistoryRecording } from "./CallHistoryRecording";
import s from "./ConversationCallHistory.module.css";

const weekday = new Intl.DateTimeFormat("en-GB", { weekday: "short" });
const shortDate = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short" });
const clock = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
const count = (n: number, noun: string, plural = noun + "s") => `${n} ${n === 1 ? noun : plural}`;
const hasSummary = (call: ApiCall) => Boolean(call.summary?.trim());
type Entry = { call: ApiCall; number: number };
type HistoryList = "history" | "story";
type HistoryView = { kind: HistoryList } | { kind: "call"; id: string; from: HistoryList };
const label = (n: number) => `Call ${String(n).padStart(2, "0")}`;
const handler = (call: ApiCall) => !call.audio_failed && ["completed", "ended", "answered"].includes(call.status) ? call.agent_name : null;
const dayKey = (date: Date | null) => date
    ? `${date.getFullYear()}-${date.getMonth() + 1}-${date.getDate()}`
    : "unknown";
const dateOf = (value: string | null) => {
    const parsed = new Date(value ?? "");
    return Number.isFinite(parsed.getTime()) ? parsed : null;
};
const queryKey = (id: string) => ["conversation-call-history", id];

export function useConversationHasCalls(id?: string) {
    const { data } = useQuery({
        queryKey: [...queryKey(id ?? ""), "availability"],
        queryFn: id ? ({ signal }) => callsApi.conversationHistoryAvailability(id, signal) : skipToken,
        staleTime: 30_000,
    });
    return data?.has_calls ?? false;
}

export function invalidateConversationCallHistory(client: ReturnType<typeof useQueryClient>, id: string) {
    void client.invalidateQueries({ queryKey: queryKey(id) });
}

function outcome(call: ApiCall): { title: string; badge: string; tone: string; icon: CallHistoryIconName; description: string } {
    const status = callStatus(call);
    const card = callCardView(call);
    if (call.audio_failed || call.status === "failed")
        return { title: call.audio_failed ? "Audio failed" : "Failed call", badge: status.word, tone: "bad", icon: "failed",
            description: call.audio_failed ? "The call ended before audio connected." : "The call didn’t connect." };
    if (card.owed || card.returned)
        return { title: "Missed call", badge: card.returned ? "Followed up" : "Missed",
            tone: card.returned ? "neutral" : "attention", icon: "missed", description: "The incoming call was not answered." };
    if (call.status === "no_answer")
        return { title: "Unanswered call", badge: "No answer", tone: "attention", icon: "callback",
            description: "The outgoing call rang without an answer." };
    const summary = hasSummary(call);
    return { title: card.title, badge: status.live || card.tone === "bad" || card.tone === "warn" ? status.word
        : summary ? "Summary ready" : "No summary", tone: summary ? "ready" : card.tone === "bad" ? "bad" : "neutral",
        icon: call.direction === "outbound" ? "figma-outgoing" : "incoming",
        description: card.duration || card.outcome };
}

function storyText(call: ApiCall) {
    const o = outcome(call);
    return call.summary?.trim() || (o.tone === "bad" || o.tone === "attention" || o.icon === "missed"
        ? o.description : "No summary available.");
}

function StoryLines({ rows, onOpen, preview }: { rows: Entry[]; onOpen: (id: string) => void; preview?: boolean }) {
    return <ul className={s.storyLines} data-preview={preview || undefined}>{rows.map(({ call, number }) => (
        <li key={call.call_id}>
            <button type="button" data-story-call={call.call_id} onClick={() => onOpen(call.call_id)}>
                {label(number)}{handler(call) && <> · <strong>{handler(call)}</strong></>}{" — "}<em>{storyText(call)}</em>
                {!preview && call.reviewed_at && <> <span className={s.badge} data-tone="ready">Reviewed</span></>}
            </button>
        </li>
    ))}</ul>;
}

export function ConversationCallHistoryEntry({ calls, onOpen, compact }: {
    calls: ApiCall[]; onOpen: () => void; compact?: boolean;
}) {
    const summaries = calls.filter(hasSummary).length;
    const detail = calls.length > 0
        ? `${calls.length >= 50 ? count(calls.length, "recent call") : count(calls.length, "call")} · ${count(summaries, "summary", "summaries")} available`
        : "See calls and summaries";
    if (compact) return <button type="button" onClick={onOpen} aria-description={detail}>
        <History size={15} aria-hidden/> <span>Call history</span>
    </button>;

    return <button type="button" className={s.entry} onClick={onOpen}>
        <span className={s.entryIcon}><HistoryIcon name="history"/></span>
        <span><strong>Call history</strong><small>{detail}</small></span>
        <HistoryIcon name="chatChevron"/>
    </button>;
}

function CallConfirmation({ dialog, name, channel, callback, busy, onConfirm }: {
    dialog: RefObject<HTMLDialogElement | null>; name: string; channel: string;
    callback?: boolean; busy?: boolean; onConfirm: () => void;
}) {
    return <dialog ref={dialog} className={s.confirm} aria-label={callback ? "Confirm callback" : "Confirm call"}>
        <div className={s.card}>
            <h3>{callback ? "Call back" : "Call"} {name}?</h3>
            <p>Start a {channel} call from Neema.</p>
            <div className={s.actions}>
                <button type="button" className={s.action} onClick={() => dialog.current?.close()}>Cancel</button>
                <button type="button" className={s.action} data-tone="attention" onClick={onConfirm} disabled={busy}>
                    {callback ? "Place callback" : "Place call"}
                </button>
            </div>
        </div>
    </dialog>;
}

export function ConversationCallButton({ conversation, onError, compact, showUnavailable }: {
    conversation: Conversation; onError: (message: string) => void; compact?: boolean; showUnavailable?: boolean;
}) {
    const presence = useCallPresence();
    const dialog = useRef<HTMLDialogElement>(null);
    const messenger = conversation.channel === "messenger" && !!presence?.channels?.messenger?.outbound;
    const whatsapp = conversation.channel === "whatsapp" && presence?.channels?.whatsapp?.outbound !== false;
    const external = conversation.external_id ?? "";
    const handle = messenger ? external : whatsapp && isWhatsAppAccountId(external)
        ? external : (conversation.wa_id || external).replace(/^\+/, "");
    if (!presence || !(messenger ? /^\d+$/.test(handle) : whatsapp && (/^\d{7,15}$/.test(handle) || isWhatsAppAccountId(handle)))) {
        return showUnavailable ? <button type="button" className={s.headerCall} disabled
            aria-label="Call unavailable for this conversation" title="Calling is unavailable for this conversation">
            <Phone size={15} aria-hidden/> Call
        </button> : null;
    }
    const placeCall = async () => {
        if (presence.busy) return;
        dialog.current?.close();
        try {
            const result = await presence.initiateCall(handle, conversation.name, conversation.id,
                { channel: messenger ? "messenger" : "whatsapp" });
            if (!result.ok) onError(result.error || "Couldn’t place the call.");
        } catch {
            onError("Couldn’t place the call. Try again.");
        }
    };
    return <>
        <button type="button" className={s.headerCall} disabled={presence.busy} onClick={() => dialog.current?.showModal()}>
            {compact ? <Phone size={15} aria-hidden/> : <HistoryIcon name="phone"/>} Call
        </button>
        <CallConfirmation dialog={dialog} name={conversation.name || "this customer"} busy={presence.busy}
            channel={messenger ? "Messenger" : "WhatsApp"} onConfirm={() => void placeCall()}/>
    </>;
}

export function ConversationCallHistory({
    conversation, initialCall, onClose, onOpenChat, onUseReply, composerReady, returnLabel = "Conversation",
}: {
    conversation: Conversation; initialCall: ApiCall | null; onClose: () => void;
    onOpenChat?: (call: ApiCall) => void;
    onUseReply: (reply: string, call: ApiCall) => void; composerReady: boolean;
    returnLabel?: string;
}) {
    const client = useQueryClient();
    const presence = useCallPresence();
    const [view, setView] = useState<HistoryView>(() => initialCall
        ? { kind: "call", id: initialCall.call_id, from: "history" } : { kind: "history" });
    const [summaryOnly, setSummaryOnly] = useState(false);
    const selected = view.kind === "call" ? view.id : null;
    const storyOpen = view.kind === "story";
    const history = view.kind === "history";
    const [callbackError, setCallbackError] = useState("");
    const [callbackRequest, setCallbackRequest] = useState<{ originalId: string; attemptId?: string; previous?: string } | null>(null);
    const sendingCallback = useRef(false);
    const scroll = useRef<HTMLDivElement>(null);
    const panel = useRef<HTMLElement>(null);
    const listPosition = useRef<Record<HistoryList, { top: number; opener?: string }>>({
        history: { top: 0 }, story: { top: 0 },
    });
    const backButton = useRef<HTMLButtonElement>(null);
    const callbackDialog = useRef<HTMLDialogElement>(null);
    const groupsRef = useRef(new Map<string, HTMLElement>());
    const name = conversation.name || "Customer";

    const query = useInfiniteQuery({
        queryKey: queryKey(conversation.id),
        initialPageParam: null as string | null,
        queryFn: ({ pageParam, signal }) => callsApi.conversationHistory(conversation.id, pageParam, signal),
        getNextPageParam: page => page.next_cursor,
        retry: false,
        refetchOnWindowFocus: false,
    });
    // When permission or media setup finishes, refresh even if a socket event was missed.
    const phase = presence?.phase;
    useEffect(() => {
        if (callbackRequest && phase === "ended") invalidateConversationCallHistory(client, conversation.id);
    }, [callbackRequest, client, conversation.id, phase]);

    const pages = query.data?.pages;
    const total = pages?.[0]?.total ?? 0;
    const summaryTotal = pages?.[0]?.with_summaries ?? 0;
    const calls = [...new Map(pages?.flatMap(page => page.items.map(call => [call.call_id, call] as const))).values()];
    const entries = calls.map((call, i) => ({ call, number: Math.max(total, calls.length) - i }));
    const entry = entries.find(row => row.call.call_id === selected);
    const call = entry?.call ?? (initialCall?.call_id === selected ? initialCall : null);
    const started = dateOf(call?.started_at ?? null);
    const number = entry?.number;
    const neighboringEntries = view.kind === "call" && view.from === "history" && summaryOnly
        ? entries.filter(row => hasSummary(row.call)) : entries;
    const positionInList = entry ? neighboringEntries.indexOf(entry) : -1;
    const nearby = positionInList >= 0 ? neighboringEntries[positionInList + 1] ?? neighboringEntries[positionInList - 1] : null;
    const callback = callbackRequest && callBackHistory(calls).get(callbackRequest.originalId);
    const exactAttempt = callbackRequest?.attemptId && calls.find(row => row.call_id === callbackRequest.attemptId);
    const callbackResult = callbackRequest?.attemptId ? exactAttempt && !callStatus(exactAttempt).live ? {
        attempt: exactAttempt,
        answered: !exactAttempt.audio_failed && ["completed", "ended"].includes(exactAttempt.status)
            && Boolean(exactAttempt.answered_at || (exactAttempt.duration ?? 0) > 0),
    } : null : callback && callback.attempt.call_id !== callbackRequest?.previous ? callback : null;
    const recaps = entries.filter(row => hasSummary(row.call));
    const recapCall = recaps[0]?.call;
    const nextStep = recaps.find(row => row.call.insights?.next_action?.trim())?.call.insights?.next_action?.trim();
    const longHistory = total >= 100;
    const groups = new Map<string, { date: Date | null; rows: Entry[] }>();
    for (const row of entries) {
        if (summaryOnly && !hasSummary(row.call)) continue;
        const date = dateOf(row.call.started_at);
        const key = dayKey(date);
        const group = groups.get(key);
        if (group) group.rows.push(row);
        else groups.set(key, { date, rows: [row] });
    }
    const title = storyOpen ? "Call story" : selected ? (number ? label(number) : "Call details") : "Call history";
    const channel = conversation.channel === "whatsapp" ? "WhatsApp"
        : conversation.channel === "messenger" ? "Messenger" : "";
    const direction = call?.direction === "outbound" ? "Outgoing" : "Incoming";
    const callChannel = call ? callCardView(call).app : channel;
    const handle = call ? callBackHandle(call) : "";
    const canCallback = !!call && !callStatus(call).live && !!presence && (callChannel === "Messenger"
        ? !!handle && !!presence.channels?.messenger?.outbound
        : presence.channels?.whatsapp?.outbound !== false && (!!call.wa_id || isWhatsAppAccountId(call.external_id)));
    const currentOutcome = call ? outcome(call) : null;

    function saveListPosition(list: HistoryList, opener: string) {
        listPosition.current[list] = { top: scroll.current?.scrollTop ?? 0, opener };
    }
    function openCall(id: string, fromRecap = false) {
        if (view.kind !== "call") saveListPosition(view.kind, fromRecap ? `recap:${id}` : id);
        setView({ kind: "call", id, from: view.kind === "call" ? view.from : view.kind });
        setCallbackError("");
    }
    function openStory() {
        saveListPosition("history", "read-story");
        listPosition.current.story = { top: 0 };
        setView({ kind: "story" });
    }
    async function markReviewed(id: string) {
        const review = await callsApi.markReviewed(conversation.id, id);
        if (review.call_id !== id || !review.reviewed_at) throw new Error("Couldn’t verify that the review was saved.");
        client.setQueryData<InfiniteData<ConversationCallPage>>(queryKey(conversation.id), current => current && ({
            ...current,
            pages: current.pages.map(page => ({
                ...page,
                items: page.items.map(row => row.call_id === id ? { ...row, ...review } : row),
            })),
        }));
        if (!entries.some(row => row.call.call_id === id)) invalidateConversationCallHistory(client, conversation.id);
        setView(current => current.kind === "call" && current.id === id ? { kind: current.from } : current);
    }
    function back() {
        if (view.kind === "call") setView({ kind: view.from });
        else if (view.kind === "story") setView({ kind: "history" });
        else onClose();
    }
    useLayoutEffect(() => {
        const position = view.kind === "call" ? null : listPosition.current[view.kind];
        if (scroll.current) scroll.current.scrollTop = position?.top ?? 0;
        const opener = position?.opener;
        const recap = opener?.startsWith("recap:");
        const id = opener && CSS.escape(recap ? opener.slice(6) : opener);
        const selector = opener === "read-story" ? "[data-open-call-story]"
            : id && (recap || view.kind === "story") ? `[data-story-call="${id}"]`
            : id ? `[data-call-id="${id}"]` : "";
        const target = selector ? panel.current?.querySelector<HTMLButtonElement>(selector) : undefined;
        (target ?? backButton.current)?.focus({ preventScroll: true });
    }, [view]);

    async function placeCallback() {
        if (!call || !presence || !canCallback || presence.busy || sendingCallback.current) return;
        sendingCallback.current = true;
        callbackDialog.current?.close();
        setCallbackError("");
        setCallbackRequest({ originalId: call.call_id, previous: callBackHistory(calls).get(call.call_id)?.attempt.call_id });
        try {
            const result = await presence.initiateCall(handle, call.name || conversation.name, call.conversation_id ?? conversation.id,
                { channel: callChannel === "Messenger" ? "messenger" : "whatsapp" });
            if (!result.ok) {
                setCallbackRequest(null);
                setCallbackError(result.error || "Couldn’t place the callback.");
            } else {
                if (result.callId) setCallbackRequest(current => current && { ...current, attemptId: result.callId });
                setView(current => current.kind === "call" ? { kind: current.from } : current);
            }
        } catch {
            setCallbackRequest(null);
            setCallbackError("Couldn’t place the callback. Try again.");
        } finally {
            sendingCallback.current = false;
        }
    }

    const recordingPanel = call && !callStatus(call).live && <CallHistoryRecording key={call.call_id} call={call}
        callLabel={number ? label(number) : name}
        onReview={pages?.[0]?.can_review && !call.reviewed_at ? () => markReviewed(call.call_id) : undefined} onBack={back}/>;
    const older = query.hasNextPage && <div className={s.loadMore}>
        {query.isFetchNextPageError && <p role="alert">Couldn’t load older calls.</p>}
        <button type="button" disabled={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>
            {query.isFetchingNextPage ? "Loading older calls…" : query.isFetchNextPageError ? "Retry" : "Load older calls"}
        </button>
    </div>;

    return <section ref={panel} className={s.panel} aria-label={title} onKeyDown={event => {
        if (event.key === "Escape" && !event.defaultPrevented && !callbackDialog.current?.open) {
            event.stopPropagation();
            back();
        }
    }}>
        <header className={s.head}>
            <div className={s.recordingTitle}>
                <button ref={backButton} type="button" className={s.back} onClick={back}>
                    <HistoryIcon name={selected && summaryOnly ? "figma-detailBack" : "back"}/>
                    {view.kind === "call" && view.from === "story" ? "Call story"
                        : selected && summaryOnly ? "With summaries" : selected || storyOpen ? "Call history" : returnLabel}
                </button>
                {call && <button type="button" className={s.action} onClick={() => onOpenChat ? onOpenChat(call) : onClose()}>Open chat</button>}
            </div>
            <div className={s.historyTitle}>
                {selected && summaryOnly && currentOutcome && <span className={s.summaryDetailIcon}>
                    <HistoryIcon name={direction === "Incoming" ? "figma-detailIncoming" : currentOutcome.icon}/>
                </span>}
                <div>
                    <h2>{title}</h2>
                    <p>{name}{selected ? ` · ${direction} ${callChannel} call`
                        : storyOpen ? ` · ${count(total, "call")} · Newest first` : channel && ` · ${channel}`}</p>
                </div>
                {selected && summaryOnly && currentOutcome && <span className={s.badge} data-tone="ready">
                    {call?.reviewed_at ? "Reviewed" : "Summary ready"}
                </span>}
            </div>
        </header>
        {history && total > 0 && <div className={s.historyControls}>
            <div>
                <section className={s.recap} aria-label={longHistory ? "Call story preview" : "Across calls"}>
                    <button type="button" className={s.storyHead} data-open-call-story={!longHistory || undefined}
                        aria-label={longHistory ? "Open call story" : `Read all ${total} calls`} onClick={openStory}>
                        <span><HistoryIcon name="figma-layers"/></span>
                        <span><strong>{longHistory ? "Call story" : "Across calls"}</strong>
                            <small>{summaryTotal} of {count(total, "call")} with summaries</small></span>
                    </button>
                    {longHistory && recaps.length > 0 ? <StoryLines rows={recaps.slice(0, 2)} preview onOpen={id => openCall(id, true)}/>
                        : recapCall?.summary && <p>{recapCall.summary.trim()}</p>}
                    {nextStep && <p className={s.nextLine}><HistoryIcon name="storyArrow"/> <span>Next: {nextStep}</span></p>}
                    {longHistory && <button type="button" className={s.readStory} data-open-call-story onClick={openStory}>
                        Read all {total} calls <HistoryIcon name="storyChevron"/>
                    </button>}
                </section>
                <div className={s.filters} aria-label="Filter call history" role="group">
                    <button type="button" aria-pressed={!summaryOnly} onClick={() => {
                        setSummaryOnly(false);
                        if (scroll.current) scroll.current.scrollTop = 0;
                    }}>
                        {!summaryOnly && <HistoryIcon name="check"/>} All calls · {total}
                    </button>
                    <button type="button" aria-pressed={summaryOnly} onClick={() => {
                        setSummaryOnly(true);
                        if (scroll.current) scroll.current.scrollTop = 0;
                    }}>
                        {summaryOnly && <HistoryIcon name="check"/>} With summaries · {summaryTotal}
                    </button>
                </div>
                {longHistory && groups.size > 1 && <nav className={s.jump} aria-label="Jump to call date">
                    <strong>Jump to</strong>
                    <div>{Array.from(groups, ([key, group]) => group.date && <button type="button" key={key}
                        onClick={() => {
                            const target = groupsRef.current.get(key);
                            target?.focus({ preventScroll: true });
                            target?.scrollIntoView({ block: "start" });
                        }}>{shortDate.format(group.date)}</button>)}
                        {query.hasNextPage && <button type="button" disabled={query.isFetchingNextPage}
                            onClick={() => void query.fetchNextPage()}>{query.isFetchingNextPage ? "Loading dates…" : "Older dates"}</button>}
                    </div>
                </nav>}
            </div>
        </div>}
        <div className={s.body} ref={scroll}>
            {history && <>
                {callbackResult && <section className={s.result} data-tone={callbackResult.answered ? "neutral" : "attention"} aria-live="polite">
                    <h3>{callbackResult.answered ? "Callback answered" : callbackResult.attempt.audio_failed ? "Callback audio failed"
                        : callbackResult.attempt.status === "failed" ? "Callback failed" : "Callback unanswered"}</h3>
                    <p>{callbackResult.answered ? callbackResult.attempt.summary?.trim() || "The customer picked up."
                        : callbackResult.attempt.audio_failed || callbackResult.attempt.status === "failed"
                            ? "The callback didn’t connect. This still needs a follow-up."
                            : "The customer didn’t pick up. This still needs a follow-up."}</p>
                    <button type="button" className={s.action} onClick={() => openCall(callbackResult.attempt.call_id)}>View callback</button>
                </section>}
                {query.isPending && <p role="status">Loading call history…</p>}
                {query.isError && !pages && <section className={s.card}>
                    <p role="alert">Couldn’t load call history.</p>
                    <button type="button" className={s.action} onClick={() => void query.refetch()}>Retry</button>
                </section>}
                {query.isRefetchError && !query.isFetchNextPageError && pages && <section className={s.card}>
                    <p role="status">Couldn’t refresh. Showing the last loaded call history.</p>
                    <button type="button" className={s.action} onClick={() => void query.refetch()}>Retry</button>
                </section>}
                {pages && !total && <section className={s.card}><h3>No calls yet</h3><p>Calls with this customer will appear here.</p></section>}
                {total > 0 && <>
                    <div className={s.listMeta}>
                        <strong>{count(summaryOnly ? summaryTotal : total, "call")}{summaryOnly && " with summaries"}</strong>
                        <span>Newest first</span>
                    </div>
                    {Array.from(groups, ([key, group]) => <section key={key} tabIndex={-1} className={s.group}
                        ref={el => { if (el) groupsRef.current.set(key, el); else groupsRef.current.delete(key); }}>
                        <div><h3>{group.date ? `${weekday.format(group.date)}, ${shortDate.format(group.date)}` : "Date unavailable"}</h3><small>{count(group.rows.length, "call")}</small></div>
                        <ul className={s.rows}>{group.rows.map(({ call: row, number }) => {
                            const o = outcome(row);
                            const rowDate = dateOf(row.started_at);
                            const rowDirection = row.direction === "outbound" ? "Outgoing" : "Incoming";
                            const attempt = callbackResult?.attempt.call_id === row.call_id;
                            const exceptional = o.tone === "bad" || o.tone === "attention" || attempt;
                            return <li key={row.id}><button type="button" data-mode={summaryOnly ? "summary" : "all"}
                                data-call-id={row.call_id} onClick={() => openCall(row.call_id)}>
                                <span className={s.rowIcon} data-tone={exceptional || row.reviewed_at ? o.tone : undefined}
                                    data-has-summary={hasSummary(row)}>
                                    <HistoryIcon name={attempt ? "callback" : o.icon}/>
                                </span>
                                <span className={s.rowText}>
                                    <span>{label(number)}{handler(row) && <> · <strong>{handler(row)}</strong></>}</span>
                                    <small>{attempt ? "Outgoing callback" : rowDirection} · {o.icon === "missed" ? "Not answered" : o.icon === "failed" ? "No connection" : o.description}</small>
                                </span>
                                <span className={s.rowMeta}>
                                    {rowDate && <time dateTime={row.started_at ?? undefined}>{clock.format(rowDate)}</time>}
                                    {(!summaryOnly || exceptional) && <span className={s.badge} data-tone={exceptional ? o.tone : undefined}>
                                        {attempt && callbackResult.answered ? "Answered" : o.badge}
                                    </span>}
                                    {row.reviewed_at ? <span className={s.badge} data-tone="ready">Reviewed</span>
                                        : !summaryOnly && !exceptional && row.has_recording ? <small>Not reviewed</small> : null}
                                </span>
                                {(longHistory || exceptional || row.reviewed_at) && <HistoryIcon name="chevron"/>}
                                {summaryOnly && <span className={s.rowSummary}>{row.summary?.trim()}</span>}
                            </button></li>;
                        })}</ul>
                    </section>)}
                    {summaryOnly && !groups.size && <p role="status">{summaryTotal ? "Load older calls to see more summaries." : "No summaries available."}</p>}
                    {older}
                    {!query.hasNextPage && <p className={s.historyEnd}>{summaryOnly ? "End of call summaries" : "End of call history"}</p>}
                </>}
            </>}
            {storyOpen && <section className={s.card}>
                <p className={s.muted}>{count(summaryTotal, "summary", "summaries")} available. Calls without a summary are included.</p>
                <StoryLines rows={entries} onOpen={openCall}/>
                {older}
            </section>}
            {selected && call && currentOutcome && <>
                <section className={s.card}>
                    {(!summaryOnly || currentOutcome.tone === "bad" || currentOutcome.tone === "attention") && <div className={s.detailHeading}>
                        <span className={s.rowIcon} data-tone={currentOutcome.tone}><HistoryIcon name={currentOutcome.icon}/></span>
                        <div><h3>{currentOutcome.title}</h3>
                            {started && <small>{shortDate.format(started)} · {clock.format(started)}</small>}
                        </div>
                        <span className={s.badge} data-tone={call.reviewed_at ? "ready" : currentOutcome.tone}>
                            {call.reviewed_at ? "Reviewed" : currentOutcome.icon === "missed" && currentOutcome.tone === "attention"
                                ? "Needs attention" : currentOutcome.badge}
                        </span>
                    </div>}
                    {(currentOutcome.tone === "bad" || currentOutcome.tone === "attention") && <p>{currentOutcome.description}</p>}
                    {!callStatus(call).live && (fmtDuration(call.duration) || handler(call)) && <dl className={s.facts}>
                        {summaryOnly && currentOutcome.tone !== "bad" && currentOutcome.tone !== "attention" && started &&
                            <div><dt>Date &amp; time</dt><dd>{shortDate.format(started)} · {clock.format(started)}</dd></div>}
                        {fmtDuration(call.duration) && <div><dt>Duration</dt><dd>{fmtDuration(call.duration)}</dd></div>}
                        {handler(call) && <div><dt>Handled by</dt><dd>{handler(call)}</dd></div>}
                    </dl>}
                </section>
                {!summaryOnly && recordingPanel}
                {hasSummary(call) ? <section className={s.story}>
                    <h3><HistoryIcon name="summary"/> Call summary</h3>
                    <p>{call.summary}</p>
                </section> : !callStatus(call).live && currentOutcome.tone !== "bad" && currentOutcome.tone !== "attention" && <section className={s.card}>
                    <span className={s.rowIcon}><HistoryIcon name="emptySummary"/></span>
                    <h3>No summary available</h3><p className={s.muted}>This call is in the history, but there’s no summary to review.</p>
                </section>}
                {summaryOnly && recordingPanel}
                {call.insights && <section className={s.metadata} aria-label="Call notes">
                    {([["Products", call.insights.products], ["Prices mentioned", call.insights.prices],
                        ["Objections", call.insights.objections], ["Commitments", call.insights.commitments]] as const)
                        .filter(([, values]) => values?.length)
                        .map(([heading, values]) => <div key={heading}><h4>{heading}</h4><ul>{values?.map((item, i) => <li key={i}>{item}</li>)}</ul></div>)}
                </section>}
                {(call.insights?.next_action || canCallback) && <section className={s.result}>
                    <h3><HistoryIcon name="figma-next"/> {call.insights?.next_action || currentOutcome.tone === "attention" ? "Next step" : "Follow up"}</h3>
                    {call.insights?.next_action ? <p>{call.insights.next_action}</p>
                        : currentOutcome.icon === "missed" && canCallback ? <p>Call the customer back when you’re available.</p> : null}
                    {canCallback && <button type="button" className={s.action} data-tone="attention" disabled={presence?.busy}
                        onClick={() => callbackDialog.current?.showModal()}><HistoryIcon name="callback"/> Call back</button>}
                    {callbackError && <p role="alert">{callbackError}</p>}
                </section>}
                {canCallback && <CallConfirmation dialog={callbackDialog} name={name} channel={callChannel} callback
                    busy={presence?.busy} onConfirm={() => void placeCallback()}/>}
                {call.insights?.follow_up_message?.trim() && <section className={s.card}>
                    <h3>Suggested reply</h3><p>{call.insights.follow_up_message}</p>
                    <div className={s.actions}>
                        <button type="button" className={s.action} data-tone="ready" onClick={() => onUseReply(call.insights!.follow_up_message!.trim(), call)}>
                            <HistoryIcon name="reply"/> Use as reply
                        </button>
                        <small>{composerReady ? "Adds a draft without sending" : "Pick up the chat to send the draft"}</small>
                    </div>
                </section>}
                <div className={s.actions}>
                    {nearby && <button type="button" className={s.action} onClick={() => openCall(nearby.call.call_id)}>
                        <HistoryIcon name="history"/> View {label(nearby.number).toLowerCase()} <HistoryIcon name="chatChevron"/>
                    </button>}
                </div>
            </>}
        </div>
    </section>;
}

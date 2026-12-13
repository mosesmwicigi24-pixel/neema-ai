"use client";

/**
 * useInbox — the conversation list, one page of people at a time.
 *
 * It replaced a single fetch of EVERY conversation (14,000 rows, 13 MB) on a
 * 60-second poll that could lose to its own 30-second timeout. Three rules
 * shape it, each one a bug the old design had or pagination would have caused:
 *
 * 1. `conversations` is a CACHE of every row ever loaded — never just the
 *    visible page. The inbox looks conversations up by id in eight places (the
 *    open thread, identity switching, drafts, ownership checks…). If the open
 *    thread fell out of the array, the pane showed "Select a conversation".
 *    What the list SHOWS is `visibleIds`: the current filter's server pages.
 *
 * 2. A refresh MERGES. The old code replaced the whole list on every fetch;
 *    with pages, that would wipe everything scrolled into past page one — and
 *    the row the hub's chat deep link inserts.
 *
 * 3. The newest request wins. Poll, push events, action refetches and tab
 *    focus used to overlap, and whichever finished LAST won, even if older.
 *    Every response is checked against a sequence number and the live filter.
 *
 * Badges come from `summary`, counted by the server over ALL conversations —
 * a count over the loaded rows would be a count of one page.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
    conversationsApi,
    mapConversation,
    type ApiConversation,
    type InboxQuery,
    type InboxSummary,
} from "@/lib/api";
import type { Conversation } from "@/types";
import { useWs } from "@/lib/websocket";
import { ListMemory, ReadGate, listStateOf, rowsOfChannel, type ListState, type RememberedList, type Ticket } from "@/lib/inboxLists";

const PAGE = 50;
const POLL_MS = 60_000;
/** Per agent: the old single key showed the previous agent's inbox to the
 *  next person who signed in on the same browser. */
const SNAP_PREFIX = "neema:inbox:v2:";
const LEGACY_SNAP = "neema:snap:conversations";

const DEFAULT_FILTERS: InboxQuery = { tab: "all", channel: "all", mode: "all", tag: null, q: "" };

const filterKeyOf = (f: InboxQuery) =>
    JSON.stringify([f.owner ?? "all", f.queue ?? "all", f.tab ?? "all", f.channel ?? "all", f.mode ?? "all", f.tag ?? null, (f.q ?? "").trim()]);
const DEFAULT_KEY = filterKeyOf(DEFAULT_FILTERS);

const alreadyLoaded = (all: RememberedList | null, channel: string | undefined, cache: Map<string, Conversation>) =>
    all ? rowsOfChannel(all.ids, channel, (id) => cache.get(id)?.channel || "whatsapp") : [];

const byRecency = (a: Conversation, b: Conversation) =>
    (b.last_message_at ?? "").localeCompare(a.last_message_at ?? "");

interface Snapshot { items: ApiConversation[]; next_cursor: string | null }

function readSnapshot(agentId: string | null): Snapshot | null {
    if (!agentId || typeof window === "undefined") return null;
    try {
        const raw = localStorage.getItem(SNAP_PREFIX + agentId);
        return raw ? (JSON.parse(raw) as Snapshot) : null;
    } catch {
        return null;
    }
}

function writeSnapshot(agentId: string | null, snap: Snapshot) {
    if (!agentId) return;
    try {
        localStorage.setItem(SNAP_PREFIX + agentId, JSON.stringify(snap));
    } catch { /* quota / private mode — best effort */ }
}

export interface Inbox {
    /** Every row ever loaded, most recent first. For LOOKUPS. */
    conversations: Conversation[];
    /** The rows the current filter's server pages returned. For the LIST. */
    visibleIds: Set<string>;
    filters: InboxQuery;
    setFilters: (patch: Partial<InboxQuery>) => void;
    summary: InboxSummary | null;
    /** The first page for the current filters is on its way AND there is
     *  nothing to show for them yet (a cold miss). A filter seen before shows
     *  its remembered rows while it refreshes, and is not `loading`. */
    loading: boolean;
    /** "cold": nothing known yet. "empty": the server answered with no rows. */
    listState: ListState;
    loadingMore: boolean;
    offline: boolean;
    reconnecting: boolean;
    pageError: boolean;
    badgeError: boolean;
    moreError: boolean;
    hasMore: boolean;
    /** Page one has come from the SERVER this session (not just a snapshot). */
    freshLoaded: boolean;
    refresh: () => void;
    loadMore: () => void;
    /** Optimistic local edit to cached rows; a quiet refresh follows. */
    setConversations: (updater: React.SetStateAction<Conversation[]>) => void;
    /** Add rows to the cache AND the visible list — e.g. a thread opened by a
     *  deep link that is older than anything loaded. */
    reveal: (rows: Conversation[]) => void;
    /** The open thread: kept fresh on every refresh even when it is not on
     *  page one, or taking it over would leave its row saying "AI". */
    watch: (id: string | null) => void;
    /** This chat was opened: zero its row and its share of every badge now,
     *  tell the server, then take the server's count. */
    markRead: (id: string) => void;
}

export function useInbox(enabled: boolean, agentId: string | null): Inbox {
    const [cache, setCache] = useState<Map<string, Conversation>>(() => new Map());
    /** `answered`: these ids are what the SERVER returned for `key` (not a
     *  placeholder while its first read is on the way). */
    const [order, setOrder] = useState<{ key: string; ids: string[]; answered?: boolean }>({ key: DEFAULT_KEY, ids: [] });
    const [filters, setFiltersState] = useState<InboxQuery>(DEFAULT_FILTERS);
    const [summary, setSummary] = useState<InboxSummary | null>(null);
    const [loading, setLoading] = useState(false);
    const [offline, setOffline] = useState(false);
    const [reconnecting, setReconnecting] = useState(false);
    const [pageError, setPageError] = useState(false);
    const [badgeError, setBadgeError] = useState(false);
    const [moreError, setMoreError] = useState(false);
    const badgeSeq = useRef(0);
    const [loadingMore, setLoadingMore] = useState(false);
    const [hasMore, setHasMore] = useState(false);
    const [freshLoaded, setFreshLoaded] = useState(false);

    const cacheRef = useRef(cache);
    cacheRef.current = cache;
    const filterKey = filterKeyOf(filters);
    const keyRef = useRef(filterKey);
    keyRef.current = filterKey;
    const filtersRef = useRef(filters);
    filtersRef.current = filters;
    const cursorRef = useRef<string | null>(null);
    /** Pages loaded for the current filters — a snapshot counts as one. */
    const pagesRef = useRef(0);
    const orderRef = useRef(order);
    orderRef.current = order;
    const gate = useRef<ReadGate | null>(null);
    gate.current ??= new ReadGate();
    /** What the server last returned per exact filter, for this agent only. */
    const memory = useRef<ListMemory | null>(null);
    memory.current ??= new ListMemory();
    memory.current.use(agentId);
    const moreSeq = useRef(0);
    const moreCtrl = useRef<AbortController | null>(null);
    /** Rows revealed for the current filters (deep links) — they survive a
     *  page-one replace, or the thread you opened would lose its list row. */
    const revealedRef = useRef<string[]>([]);
    const watchedRef = useRef<string | null>(null);

    const upsertRows = useCallback((rows: Conversation[]) => {
        if (!rows.length) return;
        setCache((prev) => {
            const next = new Map(prev);
            for (const r of rows) next.set(r.id, r);
            return next;
        });
    }, []);

    // ── Seed from this agent's snapshot so the inbox paints instantly ──────────
    const seeded = useRef<string | null>(null);
    useEffect(() => {
        if (!agentId || seeded.current === agentId) return;
        seeded.current = agentId;
        try { localStorage.removeItem(LEGACY_SNAP); } catch { /* ignore */ }
        const snap = readSnapshot(agentId);
        if (!snap?.items?.length) return;
        const rows = snap.items.map(mapConversation);
        upsertRows(rows);
        setOrder((o) => (o.ids.length ? o : { key: DEFAULT_KEY, ids: rows.map((r) => r.id) }));
        cursorRef.current = snap.next_cursor;
        pagesRef.current = 1;
        setHasMore(Boolean(snap.next_cursor));
    }, [agentId, upsertRows]);

    const readBadges = useCallback(() => {
        const seq = ++badgeSeq.current;
        conversationsApi.summary().then(value => {
            if (seq !== badgeSeq.current) return;
            setSummary(value);
            setBadgeError(false);
        }).catch(() => { if (seq === badgeSeq.current) setBadgeError(true); });
    }, []);

    // ── Page one (+ badges, unless only the filters changed) ─────────────────
    const remember = useCallback((key: string, ids: string[]) => {
        memory.current!.set(key, {
            ids, cursor: cursorRef.current, pages: pagesRef.current, revealed: revealedRef.current,
        });
    }, []);
    const readFirst = useCallback((withBadges: boolean) => {
        if (!enabled) return;
        if (withBadges) readBadges();
        const key = keyRef.current;
        // The same filters are already being read: one follow-up, not a pile.
        // Different filters: the read in flight is cancelled.
        const t: Ticket | null = gate.current!.begin(key);
        if (!t) return;
        const f = filtersRef.current;
        if (orderRef.current.key !== key || !orderRef.current.ids.length) setLoading(true);

        conversationsApi.page({ ...f, limit: PAGE }, t.signal)
            .then((res) => {
                // Superseded by a newer read, or the filters moved on.
                if (!gate.current!.current(t) || key !== keyRef.current) return;
                const rows = res.items.map(mapConversation);
                upsertRows(rows);
                const fresh = rows.map((r) => r.id);
                const o = orderRef.current;
                let ids: string[];
                if (o.key !== key || pagesRef.current <= 1) {
                    // Only page one was loaded (or a snapshot, possibly days
                    // old): REPLACE it and take the fresh cursor. Merging onto
                    // a stale cursor would skip anything that became active
                    // since but fell outside today's top page.
                    cursorRef.current = res.next_cursor;
                    pagesRef.current = 1;
                    setHasMore(Boolean(res.next_cursor));
                    // A "load more" still in flight was paging from the OLD
                    // cursor; landing now it would append past a boundary that
                    // no longer exists and leave a gap. Cancel it — the next
                    // scroll pages from the fresh cursor.
                    moreSeq.current++;
                    moreCtrl.current?.abort();
                    setLoadingMore(false);
                    const top = new Set(fresh);
                    ids = [...fresh, ...revealedRef.current.filter((id) => !top.has(id))];
                } else {
                    // Scrolled further this session: page one on top, the rest
                    // kept below; the cursor still points past the last page.
                    const top = new Set(fresh);
                    ids = [...fresh, ...o.ids.filter((id) => !top.has(id))];
                }
                setOrder({ key, ids, answered: true });
                remember(key, ids);
                setPageError(false);
                setFreshLoaded(true);
                setLoading(false);
                if (key === DEFAULT_KEY) writeSnapshot(agentId, res);
                const w = watchedRef.current;
                if (w && !fresh.includes(w)) {
                    conversationsApi.get(w)
                        .then((one) => { if (key === keyRef.current) upsertRows([mapConversation(one)]); })
                        .catch(() => { /* the thread keeps its last known row */ });
                }
            })
            .catch(() => {
                // A cancelled read is not a failure; its successor reports.
                if (gate.current!.current(t) && key === keyRef.current) {
                    setLoading(false);
                    setPageError(true);
                }
            })
            .finally(() => {
                if (gate.current!.end(t) && key === keyRef.current) readFirst(false);
            });
    }, [enabled, agentId, upsertRows, readBadges, remember]);
    const refresh = useCallback(() => readFirst(true), [readFirst]);

    // ── The next page of people ──────────────────────────────────────────────
    const loadMore = useCallback(() => {
        if (!enabled || loadingMore || !cursorRef.current) return;
        const seq = ++moreSeq.current;
        const key = keyRef.current;
        const cursor = cursorRef.current;
        moreCtrl.current?.abort();
        const ctrl = moreCtrl.current = new AbortController();
        setMoreError(false);
        setLoadingMore(true);
        conversationsApi.page({ ...filtersRef.current, limit: PAGE, cursor }, ctrl.signal)
            .then((res) => {
                if (seq !== moreSeq.current || key !== keyRef.current) return;
                const rows = res.items.map(mapConversation);
                upsertRows(rows);
                const o = orderRef.current;
                if (o.key !== key) return;
                const have = new Set(o.ids);
                const ids = [...o.ids, ...rows.map((r) => r.id).filter((id) => !have.has(id))];
                setOrder({ key, ids, answered: o.answered });
                cursorRef.current = res.next_cursor;
                pagesRef.current += 1;
                setHasMore(Boolean(res.next_cursor));
                if (o.answered) remember(key, ids);
            })
            .catch(() => {
                if (seq === moreSeq.current && key === keyRef.current) setMoreError(true);
            })
            .finally(() => { if (seq === moreSeq.current) setLoadingMore(false); });
    }, [enabled, loadingMore, upsertRows, remember]);

    // New filters start their own list; the cache (and the open thread) stays.
    // Filters seen before in this sign-in come back with their rows, their
    // place in the pages and their deep-link rows; the read that follows
    // refreshes them quietly. Otherwise it is a cold start.
    const enter = useCallback((key: string, f: InboxQuery) => {
        if (orderRef.current.key === key) return;
        setPageError(false);
        setMoreError(false);
        moreSeq.current++;
        moreCtrl.current?.abort();
        setLoadingMore(false);
        const kept = memory.current!.get(key);
        cursorRef.current = kept?.cursor ?? null;
        pagesRef.current = kept?.pages ?? 0;
        revealedRef.current = kept?.revealed ?? [];
        setHasMore(Boolean(kept?.cursor));
        // Never read before, but it is one CHANNEL of a list already read
        // with every other filter the same: the rows of that channel already
        // in hand are members of the new list. They show until the server
        // answers (and replaces them), not as the server's answer.
        const ids = kept?.ids ?? alreadyLoaded(
            (f.channel ?? "all") === "all" ? null
                : memory.current!.get(filterKeyOf({ ...f, channel: "all" })),
            f.channel, cacheRef.current);
        const next = { key, ids, answered: Boolean(kept) };
        orderRef.current = next;
        setOrder(next);
        setLoading(!ids.length);
    }, []);
    const setFilters = useCallback((patch: Partial<InboxQuery>) => {
        const next = { ...filtersRef.current, ...patch };
        if (filterKeyOf(next) === filterKeyOf(filtersRef.current)) return;
        // In the same render as the filters themselves: restoring a list one
        // paint later would flash the empty pane this is here to remove.
        if (enabled) enter(filterKeyOf(next), next);
        filtersRef.current = next;
        setFiltersState(next);
    }, [enabled, enter]);
    const started = useRef(false);
    useEffect(() => {
        if (!enabled) return;
        enter(filterKey, filtersRef.current);
        // The badges count every conversation, whatever the filters: only the
        // first read asks for them, a tab switch does not ask again.
        readFirst(!started.current);
        started.current = true;
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [enabled, filterKey]);

    // ── Poll (the push events are the primary signal) and refocus ────────────
    useEffect(() => {
        if (!enabled) return;
        const tick = () => { if (document.visibilityState === "visible") refresh(); };
        const id = window.setInterval(tick, POLL_MS);
        const onVis = () => { if (document.visibilityState === "visible") refresh(); };
        document.addEventListener("visibilitychange", onVis);
        return () => { window.clearInterval(id); document.removeEventListener("visibilitychange", onVis); };
    }, [enabled, refresh]);

    // ── Optimistic edits and reveals ─────────────────────────────────────────
    const quiet = useRef<number | undefined>(undefined);
    const setConversations = useCallback((updater: React.SetStateAction<Conversation[]>) => {
        setCache((prev) => {
            const arr = [...prev.values()];
            const next = typeof updater === "function" ? updater(arr) : updater;
            return new Map(next.map((c) => [c.id, c]));
        });
        window.clearTimeout(quiet.current);
        quiet.current = window.setTimeout(refresh, 2000);
    }, [refresh]);

    const reveal = useCallback((rows: Conversation[]) => {
        upsertRows(rows);
        revealedRef.current = [...new Set([...revealedRef.current, ...rows.map((r) => r.id)])];
        setOrder((o) => {
            const have = new Set(o.ids);
            const ids = [...o.ids, ...rows.map((r) => r.id).filter((id) => !have.has(id))];
            if (o.answered) remember(o.key, ids);
            return { ...o, ids };
        });
    }, [upsertRows, remember]);

    const watch = useCallback((id: string | null) => { watchedRef.current = id || null; }, []);

    // ── Read on open (owner, 2026-11-04: "when someone opens a chat, the
    //    counter should remove it … if there are 5 chats not opened, say 5") ──
    const refreshSummary = readBadges;
    const markRead = useCallback((id: string) => {
        const all = cacheRef.current;
        const conv = all.get(id);
        if (conv && (conv.unread ?? 0) > 0) {
            const ch = conv.channel || "whatsapp";
            const n = conv.unread ?? 0;
            // The person's row stays unread while another of their threads is.
            const rowStillUnread = !!conv.person_id && [...all.values()].some(
                (c) => c.id !== id && c.person_id === conv.person_id && (c.unread ?? 0) > 0);
            const dec = (m: Record<string, number> | undefined, key: string, by: number) =>
                m ? { ...m, [key]: Math.max(0, (m[key] ?? 0) - by) } : m;
            setSummary((s) => s && {
                ...s,
                unread: rowStillUnread ? s.unread : Math.max(0, s.unread - 1),
                unread_messages: dec(dec(s.unread_messages, "all", n)!, ch, n)!,
                unread_chats: rowStillUnread
                    ? dec(s.unread_chats, ch, 1)
                    : dec(dec(s.unread_chats, "all", 1), ch, 1),
            });
            setCache((prev) => {
                const next = new Map(prev);
                next.set(id, { ...conv, unread: 0, unread_count: 0 });
                return next;
            });
        }
        conversationsApi.markRead(id).then(refreshSummary).catch(() => { /* the next refresh corrects it */ });
    }, [refreshSummary]);

    // A colleague opened a chat on another screen: their read is ours too.
    const ws = useWs();
    useEffect(() => {
        if (!enabled) return;
        const online = () => { setOffline(false); refresh(); };
        const offlineNow = () => setOffline(true);
        setOffline(!navigator.onLine);
        window.addEventListener("online", online);
        window.addEventListener("offline", offlineNow);
        return () => {
            window.removeEventListener("online", online);
            window.removeEventListener("offline", offlineNow);
        };
    }, [enabled, refresh]);

    useEffect(() => {
        if (!enabled) return;
        // Give the initial handshake time. HTTP polling still works during a socket outage.
        let lost = false;
        const down = () => { lost = true; setReconnecting(true); };
        const timer = window.setTimeout(() => { if (!ws?.connected()) down(); }, 4000);
        const up = () => {
            setReconnecting(false);
            if (lost) refresh();
            lost = false;
        };
        if (ws?.connected()) up();
        ws?.on("connect", up);
        ws?.on("disconnect", down);
        return () => {
            window.clearTimeout(timer);
            ws?.off("connect", up);
            ws?.off("disconnect", down);
        };
    }, [ws, enabled, refresh]);
    useEffect(() => {
        if (!ws || !enabled) return;
        let t: ReturnType<typeof setTimeout> | null = null;
        const on = (e: { type?: string; conversationId?: string }) => {
            if (e?.type !== "conversation_read" || !e.conversationId) return;
            const id = e.conversationId;
            setCache((prev) => {
                const c = prev.get(id);
                if (!c || !(c.unread ?? 0)) return prev;
                const next = new Map(prev);
                next.set(id, { ...c, unread: 0, unread_count: 0 });
                return next;
            });
            if (t) clearTimeout(t);
            t = setTimeout(refreshSummary, 400);
        };
        ws.on("event", on);
        return () => { ws.off("event", on); if (t) clearTimeout(t); };
    }, [ws, enabled, refreshSummary]);

    const conversations = useMemo(() => [...cache.values()].sort(byRecency), [cache]);
    const visibleIds = useMemo(
        () => new Set(order.key === filterKey ? order.ids : []),
        [order, filterKey],
    );

    const listState = listStateOf(
        order.key === filterKey ? order.ids.length : 0,
        order.key === filterKey && Boolean(order.answered));

    return {
        conversations, visibleIds, filters, setFilters, summary,
        listState,
        loading, loadingMore, hasMore, freshLoaded, offline, reconnecting, pageError, badgeError, moreError,
        refresh, loadMore, setConversations, reveal, watch, markRead,
    };
}

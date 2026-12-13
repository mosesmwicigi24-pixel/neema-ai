// The open thread's list of messages: merging server pages into what is on
// screen, and retiring the "optimistic" bubble a send draws before the server
// answers.
//
// The bug this file exists for (owner, 2026-11-09): a human reply showed as
// TWO bubbles until the page was refreshed, although the customer got one.
// The send drew an optimistic bubble (id "optimistic-…"), then the real row
// arrived — by the live event and by the refetch — under its database id.
// Merging by id kept both, and nothing ever removed the optimistic one.

export interface ThreadRow {
    id: string;
    text?: string | null;
    direction?: string | null;
    created_at?: string | null;
}

export const isOptimistic = (m: { id?: unknown }): boolean =>
    String(m?.id ?? "").startsWith("optimistic-");

const words = (m: ThreadRow): string => String(m.text ?? "").trim();

/** `existing` without the optimistic bubbles that `arrived` — real rows not
 *  yet on screen — are the saved form of. One real row retires at most one
 *  optimistic bubble with the same words (so two quick identical replies stay
 *  two), oldest first. Inbound rows retire nothing. No clocks are compared:
 *  the browser's and the server's may disagree. */
export function retireOptimistic<T extends ThreadRow>(existing: T[], arrived: ThreadRow[]): T[] {
    if (!existing.some(isOptimistic)) return existing;
    const known = new Set(existing.map((m) => String(m.id)));
    const retire = new Set<string>();
    for (const real of arrived) {
        if (isOptimistic(real) || known.has(String(real.id))) continue;
        if (real.direction === "inbound") continue;
        const w = words(real);
        if (!w) continue;
        const hit = existing.find(
            (m) => isOptimistic(m) && !retire.has(String(m.id)) && words(m) === w);
        if (hit) retire.add(String(hit.id));
    }
    return retire.size ? existing.filter((m) => !retire.has(String(m.id))) : existing;
}

/** Union two thread slices by id, newest state winning, ordered by time — so
 *  a poll refresh (newest page) never throws away older pages already loaded,
 *  an older page slots in without duplicating anything, and a real row
 *  replaces the optimistic bubble drawn for it. */
export function mergeThread<T extends ThreadRow>(existing: T[], incoming: T[]): T[] {
    const byId = new Map<string, T>();
    for (const m of retireOptimistic(existing, incoming)) byId.set(String(m.id), m);
    for (const m of incoming)
        byId.set(String(m.id), { ...(byId.get(String(m.id)) ?? {}), ...m } as T);
    return [...byId.values()].sort((a, b) =>
        (a.created_at || "").localeCompare(b.created_at || ""));
}


/**
 * A thread opened again while its earlier messages are still held.
 *
 * The held messages show at once; this folds the server's first page in and
 * says whether older pages may exist beneath what is then on screen.
 *
 * `startIds` are the rows held when the read STARTED. Anything held now that
 * was not there then arrived meanwhile (a live message, a send) and is always
 * kept: the server's snapshot was taken before it. `olderIds` are rows an
 * older-page read put there: those are history, not arrivals, and are kept
 * only on the same terms as any other older row (Codex, 2026-12-13: an older
 * page landing during the read was carried across a disjoint reset).
 *
 * A page shorter than `pageSize` is the WHOLE thread as the server held it,
 * so it replaces what was held at the start (a history cleared meanwhile
 * stays cleared). A full page is the newest window of a longer thread. Older
 * rows held from before are kept beneath it only when they are known to join
 * it: every page row no newer than the newest held row is itself held. Rows
 * the page does not reach (the chat grew by more than a page while closed,
 * or messages were missed) are dropped, never used as the place to page from.
 */
export function reopenThread<T extends ThreadRow & { type?: string }>(
    held: T[], firstPage: T[], pageSize: number,
    opts: { startIds?: Iterable<string>; hadMore?: boolean; olderIds?: { has(id: string): boolean } } = {},
): { rows: T[]; hasMore: boolean } {
    const real = (m: T) => m.type !== "system_event" && !isOptimistic(m);
    const full = firstPage.filter((m) => m.type !== "system_event").length >= pageSize;
    if (!held.length) return { rows: firstPage, hasMore: full };
    const start = opts.startIds ? new Set([...opts.startIds].map(String)) : null;
    const atStart = (m: T) => !start || start.has(String(m.id));
    // A send still on its way, and whatever arrived after the read began.
    const paged = (m: T) => Boolean(opts.olderIds?.has(String(m.id)));
    const since = held.filter((m) => isOptimistic(m) || (!atStart(m) && !paged(m)));
    if (!full) return { rows: mergeThread(since, firstPage), hasMore: false };

    const known = held.filter((m) => real(m) && (atStart(m) || paged(m)));
    const knownIds = new Set(known.map((m) => String(m.id)));
    const at = (m: T) => m.created_at || "";
    const newestKnown = known.reduce((x, m) => (at(m) > x ? at(m) : x), "");
    const page = firstPage.filter(real);
    const span = page.filter((m) => at(m) <= newestKnown);
    const joins = span.length > 0 && span.every((m) => knownIds.has(String(m.id)));
    if (!joins) return { rows: mergeThread(since, firstPage), hasMore: true };
    const oldestPage = page.reduce((x, m) => (at(m) < x ? at(m) : x), at(page[0]));
    const below = known.some((m) => at(m) < oldestPage);
    // Beneath the page's own oldest row lies at least what a full page implies;
    // beneath older rows already loaded, what their own read last said.
    return { rows: mergeThread(held, firstPage), hasMore: below ? opts.hadMore ?? true : true };
}

/** The row older pages are fetched beneath: the oldest saved message held. */
export function pagingBoundary<T extends ThreadRow & { type?: string }>(rows: T[]): T | undefined {
    return rows.find((m) => m.type !== "system_event" && !isOptimistic(m));
}

/**
 * An older page arriving for the boundary it was asked beneath.
 *
 * It is put on screen only if that row is STILL the oldest held: a first-page
 * reset meanwhile (the chat had grown past what was held) moved the boundary,
 * and a page from beneath the old one would leave a hole above it and say
 * there is nothing older. Null means: drop the page, change nothing.
 */
export function commitOlderPage<T extends ThreadRow & { type?: string }>(
    held: T[], older: T[], boundaryId: string, pageSize: number,
): { rows: T[]; hasMore: boolean } | null {
    const boundary = pagingBoundary(held);
    if (!boundary || String(boundary.id) !== String(boundaryId)) return null;
    return {
        rows: older.length ? mergeThread(held, older) : held,
        hasMore: older.filter((m) => m.type !== "system_event").length >= pageSize,
    };
}

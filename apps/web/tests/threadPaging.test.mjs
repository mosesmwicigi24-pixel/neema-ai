// Codex, 2026-12-13, reproduced on 515143c1 with the real loadMessages /
// loadOlder callbacks. Synthetic messages 1..103; the cached first page is
// 3..52. An older read is asked beneath 3 (it will return 1..2). While it is
// in flight the chat grows and a foreground refresh returns the disjoint
// latest page 54..103. In EITHER completion order the thread ended up as
// 1, 2, 54..103 with "nothing older": 3..53 could never be scrolled back.
//
// `Pane` below is the component's two callbacks reduced to their order of
// operations (what is captured before the request, what is checked and
// written on return), calling the same lib functions the component calls.
import { test } from "node:test";
import assert from "node:assert/strict";
import { commitOlderPage, mergeThread, pagingBoundary, reopenThread } from "../src/lib/thread.ts";
import { ThreadEpochs } from "../src/lib/inboxLists.ts";

const PAGE = 50;
const at = (n) => String(n).padStart(4, "0");
const msg = (n, extra = {}) => ({ id: String(n), created_at: at(n), text: "m" + n, direction: "inbound", type: "message", ...extra });
const nums = (rows) => rows.map((m) => Number(m.id));
const range = (a, b) => Array.from({ length: b - a + 1 }, (_, k) => a + k);

/** A server holding messages 1..size: the newest `limit` older than `before`. */
class Server {
    constructor(size) { this.size = size; this.pending = []; }
    read(before) {
        const top = before ? Number(before) - 1 : this.size;
        const rows = range(Math.max(1, top - PAGE + 1), top).filter((n) => n >= 1).map((n) => msg(n));
        // the snapshot is taken now; it is delivered when the test says so
        return new Promise((resolve) => this.pending.push(() => resolve(rows)));
    }
    async deliver(i = 0) { this.pending.splice(i, 1)[0](); await new Promise((r) => setImmediate(r)); }
}

class Pane {
    constructor(server) { this.server = server; this.rows = []; this.hasMore = undefined; this.older = new Set(); this.epochs = new ThreadEpochs(); this.loadingOlder = false; this.anchored = 0; }
    /** loadMessages(convId) — the open / foreground refresh. */
    async open() {
        const epoch = this.epochs.of("c");
        const startIds = this.rows.map((m) => String(m.id));
        const page = await this.server.read();
        if (epoch !== this.epochs.of("c")) return;
        const folded = reopenThread(this.rows, page, PAGE, { startIds, hadMore: this.hasMore, olderIds: this.older });
        this.rows = folded.rows; this.hasMore = folded.hasMore;
    }
    /** loadOlder() — scrolling up past the loaded page. */
    async scrollUp() {
        if (this.loadingOlder || !this.hasMore) return false;
        const oldest = pagingBoundary(this.rows);
        if (!oldest) return false;
        this.loadingOlder = true;
        const epoch = this.epochs.of("c");
        try {
            const older = await this.server.read(oldest.created_at);
            if (epoch !== this.epochs.of("c")) return false;
            const done = commitOlderPage(this.rows, older, String(oldest.id), PAGE);
            if (!done) return false;                       // the boundary moved: dropped
            for (const m of older) this.older.add(String(m.id));
            this.rows = done.rows; this.hasMore = done.hasMore;
            if (older.length) this.anchored++;             // the scroll position is pinned
            return true;
        } finally { this.loadingOlder = false; }
    }
    live(m) { this.rows = [...this.rows, m]; }              // a WebSocket message / a sent reply
    clear() { this.epochs.bump("c"); this.older.clear(); this.rows = []; this.hasMore = false; }
    /** Scroll to the very top, one page at a time, as a reader would. */
    async scrollToStart() {
        const seen = [];
        while (this.hasMore) { seen.push(pagingBoundary(this.rows).id); const p = this.scrollUp(); await this.server.deliver(); await p; }
        return seen;
    }
}

async function cachedFirstPage() {
    const server = new Server(52), pane = new Pane(server);
    const p = pane.open(); await server.deliver(); await p;
    assert.deepEqual(nums(pane.rows), range(3, 52));
    assert.equal(pane.hasMore, true);
    return { server, pane };
}

async function race(order) {
    const { server, pane } = await cachedFirstPage();
    const older = pane.scrollUp();                         // asked beneath 3; will return 1..2
    server.size = 103;                                     // the chat grows past a whole page
    const refresh = pane.open();                           // foreground refresh: 54..103
    // pending[0] is the older read, pending[1] the refresh
    if (order === "refresh-first") { await server.deliver(1); await refresh; await server.deliver(0); await older; }
    else { await server.deliver(0); await older; await server.deliver(0); await refresh; }
    return { server, pane };
}

for (const order of ["refresh-first", "older-first"]) {
    test(`pagination race, ${order}: the thread is the new page and paging restarts beneath 54`, async () => {
        const { pane } = await race(order);
        assert.deepEqual(nums(pane.rows), range(54, 103));   // not 1, 2, 54..103
        assert.equal(pane.hasMore, true);                    // not "nothing older"
        assert.equal(pagingBoundary(pane.rows).id, "54");
    });

    test(`pagination race, ${order}: scrolling back shows 1..103 in order, no gaps, no duplicates`, async () => {
        const { pane } = await race(order);
        const boundaries = await pane.scrollToStart();
        assert.deepEqual(boundaries, ["54", "4"]);           // 4..53, then 1..3
        assert.deepEqual(nums(pane.rows), range(1, 103));
        assert.equal(new Set(nums(pane.rows)).size, 103);
        assert.equal(pane.hasMore, false);
        assert.equal(pane.anchored, order === "older-first" ? 3 : 2);   // every page that landed was pinned
    });
}

test("an older page still beneath the active boundary is committed (compatible overlapping pages)", async () => {
    const { server, pane } = await cachedFirstPage();
    const older = pane.scrollUp();
    server.size = 60;                                        // grew, but the new page 11..60 overlaps 3..52
    const refresh = pane.open();
    await server.deliver(1); await refresh;                  // the refresh joins: 3..60 held
    assert.deepEqual(nums(pane.rows), range(3, 60));
    await server.deliver(0); assert.equal(await older, true);   // 3 is still the boundary
    assert.deepEqual(nums(pane.rows), range(1, 60));
    assert.equal(pane.hasMore, false);
});

test("the same overlap with the older page landing first keeps it too", async () => {
    const { server, pane } = await cachedFirstPage();
    const older = pane.scrollUp();
    server.size = 60;
    const refresh = pane.open();
    await server.deliver(0); assert.equal(await older, true);
    await server.deliver(0); await refresh;
    assert.deepEqual(nums(pane.rows), range(1, 60));
    assert.equal(pane.hasMore, false);                       // the older read's own answer stands
});

test("a real live message and a sent reply survive the disjoint reset; the older page's rows do not", async () => {
    const { server, pane } = await cachedFirstPage();
    const older = pane.scrollUp();
    server.size = 103;
    const refresh = pane.open();                             // snapshot taken at 103
    await server.deliver(0); await older;                    // 1..2 land first
    pane.live(msg(104));                                     // by WebSocket, after the snapshot
    pane.live({ id: "optimistic-1", created_at: at(105), text: "on its way", direction: "outbound", type: "message" });
    await server.deliver(0); await refresh;
    assert.deepEqual(pane.rows.map((m) => m.id), [...range(54, 104).map(String), "optimistic-1"]);
    assert.equal(pane.hasMore, true);
    await pane.scrollToStart();
    assert.deepEqual(pane.rows.map((m) => m.id), [...range(1, 104).map(String), "optimistic-1"]);
});

test("a cleared history still ends an older page and a refresh begun before it", async () => {
    const { server, pane } = await cachedFirstPage();
    const older = pane.scrollUp();
    const refresh = pane.open();
    pane.clear();
    await server.deliver(0); assert.equal(await older, false);
    await server.deliver(0); await refresh;
    assert.deepEqual(pane.rows, []);
    assert.equal(pane.hasMore, false);
});

test("commitOlderPage: only beneath the row it was asked for", () => {
    const held = range(54, 103).map((n) => msg(n));
    assert.equal(commitOlderPage(held, [msg(1), msg(2)], "3", PAGE), null);
    assert.equal(commitOlderPage([], [msg(1)], "3", PAGE), null);
    const ok = commitOlderPage(held, range(4, 53).map((n) => msg(n)), "54", PAGE);
    assert.deepEqual(nums(ok.rows), range(4, 103));
    assert.equal(ok.hasMore, true);
    // an event row or a send in flight above the boundary does not hide it
    const mixed = [{ id: "ev", created_at: at(1), type: "system_event" }, ...held, { id: "optimistic-9", created_at: at(200), type: "message" }];
    assert.equal(pagingBoundary(mixed).id, "54");
    assert.ok(commitOlderPage(mixed, [msg(53)], "54", PAGE));
    assert.equal(mergeThread(held, [msg(53)]).length, 51);
});

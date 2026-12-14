// Owner, 2026-12-12: every channel filter cleared the inbox to a spinner for
// about a second, a reopened chat reloaded from nothing, and a late answer
// for one chat could change another's pane. All rows here are made up.
import { test } from "node:test";
import assert from "node:assert/strict";
import { ListMemory, ReadGate, LatestRead, ThreadEpochs, listStateOf, rowsOfChannel } from "../src/lib/inboxLists.ts";
import { reopenThread } from "../src/lib/thread.ts";

const list = (ids, cursor = null, pages = 1, revealed = []) => ({ ids, cursor, pages, revealed });

test("returning to a filter gives back exactly what the server last returned for it", () => {
    const m = new ListMemory();
    m.use("agent-1");
    m.set("whatsapp", list(["w1", "w2"], "cur-w", 2, ["w9"]));
    m.set("messenger", list(["m1"]));
    assert.deepEqual(m.get("whatsapp"), list(["w1", "w2"], "cur-w", 2, ["w9"]));
    assert.deepEqual(m.get("messenger"), list(["m1"]));
    assert.equal(m.get("instagram"), null);           // never read: a cold miss
});

test("filters are exact: a search, a tag or a tab is its own list", () => {
    const m = new ListMemory();
    m.use("agent-1");
    m.set('["all","all","all","whatsapp","all",null,""]', list(["a"]));
    assert.equal(m.get('["all","all","unread","whatsapp","all",null,""]'), null);
    assert.equal(m.get('["all","all","all","whatsapp","all",null,"mary"]'), null);
});

test("another agent on the same browser starts with nothing of the last one's", () => {
    const m = new ListMemory();
    m.use("agent-1");
    m.set("whatsapp", list(["w1"]));
    m.use("agent-1");                                   // same agent, a re-render
    assert.deepEqual(m.get("whatsapp").ids, ["w1"]);
    m.use("agent-2");
    assert.equal(m.get("whatsapp"), null);
    m.use(null);                                        // signed out
    m.set("whatsapp", list(["x"]));
    assert.equal(m.get("whatsapp"), null);
});

test("a cold miss, a confirmed empty list and rows are three different states", () => {
    assert.equal(listStateOf(0, false), "cold");
    assert.equal(listStateOf(0, true), "empty");
    assert.equal(listStateOf(3, true), "ready");
    assert.equal(listStateOf(3, false), "ready");       // a saved snapshot still shows
});

test("a channel never read before starts from that channel's rows already in hand, and only those", () => {
    const ch = { a: "whatsapp", b: "messenger", c: "whatsapp", d: "instagram" };
    const of = (id) => ch[id];
    assert.deepEqual(rowsOfChannel(["a", "b", "c", "d"], "whatsapp", of), ["a", "c"]);
    assert.deepEqual(rowsOfChannel(["a", "b", "c", "d"], "facebook", of), []);   // none loaded: a cold miss, not "empty"
    assert.deepEqual(rowsOfChannel(["a", "b"], "all", of), []);
    assert.deepEqual(rowsOfChannel(["a", "b"], undefined, of), []);
    assert.equal(listStateOf(rowsOfChannel(["a", "b"], "facebook", of).length, false), "cold");
});

test("rapid switches: each new filter cancels the read before it, only the last counts", () => {
    const g = new ReadGate();
    const a = g.begin("whatsapp"), b = g.begin("messenger"), c = g.begin("instagram");
    assert.ok(a.signal.aborted && b.signal.aborted && !c.signal.aborted);
    assert.ok(!g.current(a) && !g.current(b) && g.current(c));
    // the cancelled reads settle late and change nothing
    assert.equal(g.end(a), false);
    assert.equal(g.end(b), false);
    assert.ok(g.current(c));
    assert.equal(g.end(c), false);
});

test("out-of-order replies: an older read answering after a newer one is not current", () => {
    const g = new ReadGate();
    const first = g.begin("whatsapp");
    const second = g.begin("messenger");
    const third = g.begin("whatsapp");                  // back again before either answered
    assert.ok(g.current(third) && !g.current(first) && !g.current(second));
    assert.ok(first.signal.aborted && second.signal.aborted);
});

test("duplicate reads of the same filters become one read and one follow-up", () => {
    const g = new ReadGate();
    const t = g.begin("all");
    assert.equal(g.begin("all"), null);                 // the poll
    assert.equal(g.begin("all"), null);                 // a push event
    assert.equal(g.begin("all"), null);                 // the tab regaining focus
    assert.ok(!t.signal.aborted);
    assert.equal(g.end(t), true);                       // run once more, not three times
    const again = g.begin("all");
    assert.ok(again && g.end(again) === false);
});

test("a timed-out read ends cleanly and the next read starts fresh", () => {
    const g = new ReadGate();
    const t = g.begin("all");
    assert.equal(g.end(t), false);                      // failed: nothing queued
    const retry = g.begin("all");                       // reconnect
    assert.ok(retry && retry.seq !== t.seq && g.current(retry));
});

test("a thread's first-page read: opening another chat cancels it and its late answer is not the latest", () => {
    const r = new LatestRead();
    const chatA = r.start();
    const chatB = r.start();
    assert.ok(chatA.signal.aborted && !chatB.signal.aborted);
    assert.ok(!r.isLatest(chatA.seq) && r.isLatest(chatB.seq));
    r.cancel();                                         // the pane closed
    assert.ok(chatB.signal.aborted && !r.isLatest(chatB.seq));
});

// ── reopening a thread whose messages are still held ────────────────────────
const msg = (id, at, extra = {}) => ({ id, created_at: at, text: "t" + id, direction: "inbound", ...extra });
const run = (n, from = 1) => Array.from({ length: n }, (_, k) => msg(String(from + k), String(from + k).padStart(3, "0")));
const ids = (r) => r.rows.map(m => m.id);
const PAGE = 3;

test("reopen: a full first page keeps the older pages it joins, and their own paging answer", () => {
    const held = run(5);                                   // 1..5, loaded down to the start
    const page = [msg("4", "004"), msg("5", "005"), msg("6", "006")];
    const r = reopenThread(held, page, PAGE, { startIds: held.map(m => m.id), hadMore: false });
    assert.deepEqual(ids(r), ["1", "2", "3", "4", "5", "6"]);
    assert.equal(r.hasMore, false);
    // the same rows with older pages still to come keep saying so
    assert.equal(reopenThread(held, page, PAGE, { startIds: held.map(m => m.id), hadMore: true }).hasMore, true);
});

test("reopen: a live message received after a short first-page read began is kept (Codex, 2026-12-12)", () => {
    const old = msg("1", "001"), live = msg("2", "002");
    // the GET started with only `old` held; `live` came by WebSocket meanwhile;
    // the server's snapshot predates it
    const r = reopenThread([old, live], [old], 50, { startIds: ["1"] });
    assert.deepEqual(ids(r), ["1", "2"]);
    assert.equal(r.hasMore, false);
});

test("reopen: a reply sent after the read began is kept, saved or still on its way", () => {
    const old = msg("1", "001");
    const sent = { id: "9", created_at: "009", text: "sent", direction: "outbound" };
    const sending = { id: "optimistic-1", created_at: "010", text: "on its way", direction: "outbound" };
    const r = reopenThread([old, sent, sending], [old], 50, { startIds: ["1"] });
    assert.deepEqual(ids(r), ["1", "9", "optimistic-1"]);
    // and once the server's page has the saved row, the optimistic one retires
    const landed = { id: "10", created_at: "010", text: "on its way", direction: "outbound" };
    assert.deepEqual(ids(reopenThread([old, sending], [old, landed], 50, { startIds: ["1", "optimistic-1"] })), ["1", "10"]);
});

test("reopen: a row held at the start that a short page no longer has is gone (cleared or deleted)", () => {
    const held = run(2);
    assert.deepEqual(ids(reopenThread(held, [], PAGE, { startIds: ["1", "2"] })), []);
    const note = { id: "ev1", created_at: "009", type: "system_event" };
    assert.deepEqual(ids(reopenThread(held, [note], PAGE, { startIds: ["1", "2"] })), ["ev1"]);
    // but a message that arrived after the clear survives its own late snapshot
    const after = msg("7", "007");
    assert.deepEqual(ids(reopenThread([...held, after], [], PAGE, { startIds: ["1", "2"] })), ["7"]);
});

test("paging: a chat that fitted on one page and has grown to a full page pages again", () => {
    const held = run(2);                                   // the whole chat then: hadMore false
    const page = run(3);                                   // now exactly a page
    const r = reopenThread(held, page, PAGE, { startIds: ["1", "2"], hadMore: false });
    assert.deepEqual(ids(r), ["1", "2", "3"]);
    assert.equal(r.hasMore, true);                         // not false merely because rows were cached
});

test("paging: rows the new page does not reach are dropped, never used as the paging boundary", () => {
    const held = run(2);                                   // 1, 2 — then the chat grew by far more than a page
    const page = run(3, 10);                               // 10, 11, 12
    const r = reopenThread(held, page, PAGE, { startIds: ["1", "2"], hadMore: false });
    assert.deepEqual(ids(r), ["10", "11", "12"]);          // older paging now starts beneath 10, not beneath 1
    assert.equal(r.hasMore, true);
});

test("paging: a gap inside the held rows (messages missed while offline) is not papered over", () => {
    const held = [msg("1", "001"), msg("2", "002"), msg("6", "006")];   // 3..5 never received
    const page = [msg("4", "004"), msg("5", "005"), msg("6", "006")];
    const r = reopenThread(held, page, PAGE, { startIds: ["1", "2", "6"], hadMore: false });
    assert.deepEqual(ids(r), ["4", "5", "6"]);
    assert.equal(r.hasMore, true);
});

test("paging: a live row that arrived during the read does not make disjoint rows join", () => {
    const held = [msg("1", "001"), msg("2", "002"), msg("12", "012")];  // 12 came by WebSocket after the read began
    const page = run(3, 10);
    const r = reopenThread(held, page, PAGE, { startIds: ["1", "2"], hadMore: false });
    assert.deepEqual(ids(r), ["10", "11", "12"]);
    assert.equal(r.hasMore, true);
});

test("reopen: a chat never loaded takes the server's page as it is", () => {
    const short = [msg("1", "001")];
    assert.deepEqual(reopenThread([], short, PAGE), { rows: short, hasMore: false });
    assert.equal(reopenThread([], run(3), PAGE).hasMore, true);
});

// ── a cleared history ends the reads that began before it ───────────────────
test("clear-history: the open's read, a quiet refresh and an older page begun before it are all stale", () => {
    const e = new ThreadEpochs();
    const foreground = e.of("chat"), silent = e.of("chat"), older = e.of("chat"), other = e.of("other");
    e.bump("chat");                                        // the clear succeeded, or its live event arrived
    assert.notEqual(foreground, e.of("chat"));
    assert.notEqual(silent, e.of("chat"));
    assert.notEqual(older, e.of("chat"));
    assert.equal(other, e.of("other"));                    // another chat's reads are untouched
    const after = e.of("chat");                            // a read begun after the clear counts
    assert.equal(after, e.of("chat"));
    e.bump("chat");                                        // a second clear ends that one too
    assert.notEqual(after, e.of("chat"));
});

test("clear-history: a pre-clear snapshot that still lands cannot refill the thread", () => {
    // what the component does: clear empties the thread; the stale read is
    // dropped by its epoch; had it reached the fold anyway, a short page of
    // old rows would be the only way back in, and the epoch is what stops it
    const e = new ThreadEpochs();
    const before = e.of("chat");
    let thread = run(2);
    e.bump("chat"); thread = [];
    const snapshot = run(2);
    if (before === e.of("chat")) thread = reopenThread(thread, snapshot, PAGE).rows;
    assert.deepEqual(thread, []);
});

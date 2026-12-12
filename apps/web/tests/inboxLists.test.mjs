// Owner, 2026-12-12: every channel filter cleared the inbox to a spinner for
// about a second, a reopened chat reloaded from nothing, and a late answer
// for one chat could change another's pane. All rows here are made up.
import { test } from "node:test";
import assert from "node:assert/strict";
import { ListMemory, ReadGate, LatestRead, listStateOf, rowsOfChannel } from "../src/lib/inboxLists.ts";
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
const PAGE = 3;

test("reopen: a full first page keeps the older pages already loaded", () => {
    const held = [msg("1", "01"), msg("2", "02"), msg("3", "03"), msg("4", "04"), msg("5", "05")];
    const page = [msg("4", "04"), msg("5", "05"), msg("6", "06")];
    assert.deepEqual(reopenThread(held, page, PAGE).map(m => m.id), ["1", "2", "3", "4", "5", "6"]);
});

test("reopen: a send still on its way survives, and is retired once its real row arrives", () => {
    const sending = { id: "optimistic-1", created_at: "07", text: "on its way", direction: "outbound" };
    const held = [msg("5", "05"), msg("6", "06"), sending];
    const before = reopenThread(held, [msg("5", "05"), msg("6", "06")], PAGE);
    assert.deepEqual(before.map(m => m.id), ["5", "6", "optimistic-1"]);
    const landed = { id: "7", created_at: "07", text: "on its way", direction: "outbound" };
    const after = reopenThread(held, [msg("5", "05"), msg("6", "06"), landed], PAGE + 1);
    assert.deepEqual(after.map(m => m.id), ["5", "6", "7"]);
});

test("reopen: a history cleared meanwhile stays cleared", () => {
    const held = [msg("1", "01"), msg("2", "02")];
    assert.deepEqual(reopenThread(held, [], PAGE), []);
    const note = { id: "ev1", created_at: "09", type: "system_event" };
    assert.deepEqual(reopenThread(held, [note], PAGE).map(m => m.id), ["ev1"]);
});

test("reopen: a chat never loaded takes the server's page as it is", () => {
    const page = [msg("1", "01")];
    assert.equal(reopenThread([], page, PAGE), page);
});

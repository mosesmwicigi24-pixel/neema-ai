import assert from "node:assert/strict";
import test from "node:test";
import { callBackHistory } from "../src/lib/callHistory.ts";

const row = (id, minute, fields = {}) => ({
    id, call_id: id, channel: "whatsapp", wa_id: "254700000000",
    direction: "inbound", started_at: `2026-12-12T09:${minute}:00Z`,
    status: "missed", ...fields,
});

test("an unanswered attempt keeps the original open and uses the newest reported outcome", () => {
    const original = row("missed", "10", { follow_up_open: true });
    const first = row("first", "15", { direction: "outbound", status: "no_answer" });
    const second = row("second", "20", { direction: "outbound", status: "no_answer" });
    const callbacks = callBackHistory([second, first, original]);
    assert.deepEqual(callbacks.get("missed"), { original, attempt: second, answered: false });
    assert.equal(callbacks.has("second"), false);
});

test("a connected outbound attempt is shown as a callback after the server closes the follow-up", () => {
    const original = row("missed", "10", { follow_up_open: false });
    const returned = row("returned", "11", { direction: "outbound", status: "completed", duration: 45 });
    const callbacks = callBackHistory([returned, original]);
    assert.deepEqual(callbacks.get("returned"), { original, attempt: returned, answered: true });
    assert.equal(callbacks.get("missed"), callbacks.get("returned"));
    assert.equal(callBackHistory([returned, { ...original, follow_up_open: true }]).size, 0);
});

test("separate channels, manual completion, and intervening connections stay distinct", () => {
    const original = row("missed", "10", { follow_up_open: false });
    const returned = row("returned", "12", { direction: "outbound", status: "ended", duration: 50 });
    assert.equal(callBackHistory([original, { ...returned, channel: "messenger", external_id: original.wa_id }]).size, 0);
    assert.equal(callBackHistory([{ ...original, follow_up_done_at: returned.started_at }, returned]).size, 0);
    const inbound = row("inbound", "11", { status: "completed", duration: 30 });
    assert.equal(callBackHistory([original, inbound, returned]).size, 0);
    assert.equal(callBackHistory([original, { ...inbound, status: "answered" }, returned]).size, 0);
});

import { test } from "node:test";
import assert from "node:assert/strict";
import { journeyEntries, threadEvidence } from "../src/lib/customerJourney.ts";
import { splitEvidence } from "../src/lib/inboxEvidence.ts";

const at = "2026-12-08T10:00:00+03:00";
const claim = { person:"customer", conversation_id:"chat", reference:"BH-21", at };
const paid = { person:"customer", conversation_id:"chat", order:"BH-21", at:"2026-12-08T07:01:00Z" };

test("the thread requires both the same person and the same chat", () => {
    const rows = splitEvidence([claim, {...paid, person:"other"}, {...claim, conversation_id:"sibling"}]);
    assert.deepEqual(threadEvidence(rows,"chat","customer"), [claim]);
    assert.deepEqual(threadEvidence(rows,"other","customer"), []);
    assert.deepEqual(threadEvidence(rows,"chat",null), []);
});

test("a conversation with no linked person uses only its own fallback key", () => {
    const local = {...claim, person:"chat"};
    const rows = splitEvidence([claim, local, {...local,conversation_id:"other"}]);
    assert.deepEqual(threadEvidence(rows,"chat"), [local]);
});

test("a later report leads even if another order has been approved", () => {
    const later = {...claim,at:"2026-12-08T07:10:00Z"};
    const unrelated = {...paid, order:"BH-22",at:"2026-12-08T07:20:00Z"};
    const rows = splitEvidence([claim, paid, later, unrelated]);
    assert.deepEqual(threadEvidence(rows,"chat","customer"), [later, unrelated, paid]);
    assert.deepEqual(rows.paid,[paid, unrelated]);
});

test("a matching approval clears that claim and leaves unmatched reports in view", () => {
    const other = {...claim, reference:null};
    assert.deepEqual(threadEvidence(splitEvidence([claim,paid]),"chat","customer"),[paid]);
    assert.deepEqual(threadEvidence(splitEvidence([claim,other,paid]),"chat","customer"),[other,paid]);
});

test("timeline sorts absolute times, keeps source identities and handles unknown dates", () => {
    const rows = journeyEntries([{id:"1",created_at:at}], [
        {id:"1",at:"2026-12-08T06:55:00Z"}, {id:"missing",at:null}, {id:"bad",at:"invalid"},
    ], [paid]);
    assert.deepEqual(rows.map(e => e.key),["a:missing","a:bad","a:1","m:1","p:0"]);
});

test("notes, system dividers, unsent drafts and flag cards do not repeat in Journey", () => {
    const rows = journeyEntries([
        {id:"note",isNote:true}, {id:"system",type:"system_event"},
        {id:"optimistic-1"}, {id:"sent",created_at:at, text:"Hello"},
    ], [{id:"flag1",kind:"flag",at},{id:"steps",level:"technical",count:3,at}],[]);
    assert.deepEqual(rows.map(e => e.key),["m:sent","a:steps"]);
    assert.equal(rows[1].event.count,3);
});

test("restricted Activity shows message times and safe events even with a stale privileged response", () => {
    const messages = [{id:"m", direction:"inbound", text:"USD 4321", media_caption:"USD 4321", created_at:at}];
    const events = ["order","tool","future_kind","stage"].map(kind => ({id:kind, at, kind,
        label:"USD 4321", detail:"USD 4321", details:["USD 4321"]}));
    const rows = journeyEntries(messages, events, [{...paid, amount:"4321"}], false);
    assert.deepEqual(rows.map(r=>r.kind), ["message","activity"]);
    assert.equal(rows[1].event.label, "Lead stage updated");
    assert.doesNotMatch(JSON.stringify(rows), /4321/);
    assert.match(JSON.stringify(journeyEntries(messages, events, [paid], true)), /4321/);
});

test("only the linked reporter can see the order in another thread of the same person", () => {
    const row = {person:"a",conversation_id:"buyer",order:"BH-42",reports:[{conversation_id:"reporter"}]};
    const lists = splitEvidence([row]);
    assert.deepEqual(threadEvidence(lists,"reporter","a"), [row]);
    assert.deepEqual(threadEvidence(lists,"other","a"), []);
    assert.deepEqual(threadEvidence(lists,"reporter","b"), []);
});

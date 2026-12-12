import { test } from "node:test";
import assert from "node:assert/strict";
import { journeyEntries, threadEvidence } from "../src/lib/customerJourney.ts";
import { hubRecordHref, splitEvidence } from "../src/lib/inboxEvidence.ts";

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
    const rows = journeyEntries([
        {id:"1",at:"2026-12-08T06:55:00Z",source_conversation_id:"sibling"},
        {id:"missing",at:null}, {id:"bad",at:"invalid"},
    ], [paid]);
    assert.deepEqual(rows.map(e => e.key),["a:missing","a:bad","a:1","p:0"]);
    assert.equal(rows[2].event.source_conversation_id, "sibling");
});

test("Activity keeps decisions and skips chat flags and technical steps", () => {
    const rows = journeyEntries([
        {id:"decision",kind:"tool",level:"customer",actor:"neema",at},
        {id:"flag1",kind:"flag",at},{id:"steps",kind:"tool",level:"technical",count:3,at},
    ], []);
    assert.deepEqual(rows.map(e => e.key),["a:decision"]);
    assert.equal(rows[0].event.actor,"neema");
});

test("restricted Activity keeps only safe events even with a stale privileged response", () => {
    const events = ["order","tool","future_kind","stage"].map(kind => ({id:kind, at, kind,
        label:"USD 4321", detail:"USD 4321", details:["USD 4321"], source_conversation_id:"other"}));
    const rows = journeyEntries(events, [{...paid, amount:"4321"}], false);
    assert.deepEqual(rows.map(r=>r.kind), ["activity"]);
    assert.equal(rows[0].event.label, "Lead stage updated");
    assert.equal(rows[0].event.source_conversation_id, undefined);
    assert.doesNotMatch(JSON.stringify(rows), /4321/);
    assert.match(JSON.stringify(journeyEntries(events, [paid], true)), /4321/);
});

test("only the linked reporter can see the order in another thread of the same person", () => {
    const row = {person:"a",conversation_id:"buyer",order:"BH-42",reports:[{conversation_id:"reporter"}]};
    const lists = splitEvidence([row]);
    assert.deepEqual(threadEvidence(lists,"reporter","a"), [row]);
    assert.deepEqual(threadEvidence(lists,"other","a"), []);
    assert.deepEqual(threadEvidence(lists,"reporter","b"), []);
});

test("an enquiry stays visible to restricted staff without revealing its Hub customer link", () => {
    const enquiry = {
        id: "enquiry", kind: "website_handoff", detail: "ENQ-0123456789ABCDEF",
        label: "Website enquiry linked", at, hub_customer_id: 177,
    };
    const [restricted] = journeyEntries([enquiry], [], false);
    const [allowed] = journeyEntries([enquiry], [], true);
    assert.equal(restricted.event.detail, enquiry.detail);
    assert.equal(restricted.event.hub_customer_id, undefined);
    assert.equal(allowed.event.hub_customer_id, 177);
});

test("a Hub order of the verified customer is its own entry beside the enquiry", () => {
    const enquiry = { id:"web-handoff-1", kind:"website_handoff", label:"Website enquiry linked",
        detail:"ENQ-76EE9851E37E438D", hub_customer_id:177, at:"2026-12-10T08:00:00+00:00" };
    const order = { id:"hub-ord-692", kind:"order", label:"Order completed · paid", detail:"1 item — KES 4,500",
        hub_order_id:692, hub_order_number:"BH-1VXJ7IID", at:"2026-12-11T09:30:00+00:00" };
    const rows = journeyEntries([order, enquiry], []);
    assert.deepEqual(rows.map(r => r.key), ["a:web-handoff-1", "a:hub-ord-692"]);
    assert.equal(rows[1].event.hub_order_id, 692);
    assert.equal(hubRecordHref("order", rows[1].event.hub_order_id),
        "https://hub.bethanyhouse.co.ke/handoff/orders/692");
    assert.equal(rows[0].event.hub_order_id, undefined);
    // without order access the order entry, its number and its amount are gone
    const hidden = journeyEntries([order, enquiry], [], false);
    assert.deepEqual(hidden.map(r => r.key), ["a:web-handoff-1"]);
    assert.ok(!/692|BH-1VXJ7IID|4,500|177/.test(JSON.stringify(hidden)));
});

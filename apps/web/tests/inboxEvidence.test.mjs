import { test } from "node:test";
import assert from "node:assert/strict";
import { splitEvidence, paymentQueueRows, hubReceiptHref, hubOrderHref, hubRecordHref, knownOrderReference } from "../src/lib/inboxEvidence.ts";

const claim = {person:"one", reference:"BH-42", at:"2026-12-08T08:00:00Z"};
const paid = {person:"one", order:"BH-42", at:"2026-12-08T09:00:00Z"};

test("a known order number or its order receipt filename goes to order lookup", () => {
    const order = "WA-260001-TEST1";
    assert.equal(knownOrderReference(" wa-260001-test1 ", order), order);
    assert.equal(knownOrderReference("Receipt-WA-260001-TEST1.pdf", order), order);
    assert.equal(knownOrderReference("WA-260001-TEST2", order), null);
    assert.equal(knownOrderReference("PAYMENT-REF-02", order), null);
    assert.equal(knownOrderReference(order, undefined), null);
});

test("only a subsequent staff confirmation of the matching order clears a claim", () => {
    assert.deepEqual(splitEvidence([claim,paid]), {pending:[], paid:[paid]});
    for (const other of [{person:"two"}, {order:"BH-420"}, {at:"2026-12-08T07:59:00Z"}]) {
        assert.deepEqual(splitEvidence([claim,{...paid,...other}]).pending,[claim]);
    }
});

test("the same person can have a paid order and an unmatched claim", () => {
    const unmatched = {...claim, reference:null};
    const other = {...claim, reference:"BH-41"};
    assert.deepEqual(splitEvidence([unmatched,claim,paid,other]), {pending:[unmatched,other],paid:[paid]});
});

test("verified off-page orders retain their report links when history loads", () => {
    const first = {...paid, hub_id:42, reports:[{claim_id:"one"}]};
    assert.deepEqual(splitEvidence([first, {...paid, hub_id:42}]), {paid:[first],pending:[]});
});

test("never infer staff confirmation for offline or partial claims from an older page", () => {
    for (const review_state of ["partial","unavailable"]) {
        const row = {...claim, claim_id:"one", review_state};
        assert.deepEqual(splitEvidence([row,paid]).pending, [row]);
    }
    for (const review_state of ["cancelled","refunded"]) {
        assert.deepEqual(splitEvidence([{...claim, review_state}]), {paid:[],pending:[]});
    }
});

test("payment work moves from evidence to confirmation to an open paid order", () => {
    const unmatched = {...claim, claim_id:"missing", review_state:"receipt_needed"};
    const awaiting = {...claim, claim_id:"awaiting", hub_id:41, review_state:"awaiting"};
    const partial = {...claim, claim_id:"partial", hub_id:42, review_state:"partial"};
    const offline = {...claim, claim_id:"offline", hub_id:43, review_state:"unavailable"};
    const open = {...paid, hub_id:44, fulfillment:"Delivered"};
    const complete = {...paid, hub_id:45, fulfillment:"Completed"};
    const lists = splitEvidence([unmatched, awaiting, partial, offline, open, complete]);
    assert.deepEqual(paymentQueueRows(lists, "pending"), [unmatched, offline]);
    assert.deepEqual(paymentQueueRows(lists, "confirm"), [awaiting, partial]);
    assert.deepEqual(paymentQueueRows(lists, "paid"), [open]);
    assert.deepEqual(lists.paid, [open, complete]);
});

import { hubStatus, dispatchPriority } from "../src/lib/inboxEvidence.ts";

test("staff see independent payment and fulfilment states", () => {
    assert.equal(hubStatus({...paid, fulfillment:"Processing"}), "Fully paid");
    assert.equal(hubStatus({...claim, fulfillment:"Shipped"}), "Awaiting confirmation");
    assert.equal(hubStatus({...claim, reference:null}), "Order not linked");
    for (const [review_state, label] of Object.entries({partial:"Part paid",refunded:"Refunded",
        cancelled:"Cancelled", unavailable:"Check unavailable", awaiting:"Awaiting confirmation"})) {
        assert.equal(hubStatus({...paid, review_state}), label);
        assert.equal(dispatchPriority({...paid, review_state}), 2);
    }
    const order = ["Dispatched","Ready","Shipped","Processing","Delivered","Completed"]
        .map(fulfillment => ({...paid, fulfillment})).sort((a,b)=>dispatchPriority(a)-dispatchPriority(b));
    assert.deepEqual(order.map(r=>r.fulfillment),["Ready","Processing","Dispatched","Shipped","Delivered","Completed"]);
});

test("a till receipt opens its exact staff order regardless of basket size", () => {
    const base = (process.env.NEXT_PUBLIC_HUB_URL ?? "https://hub.bethanyhouse.co.ke").replace(/\/$/, "");
    for (const n of [0,1,20,45]) {
        const sale = {...paid, order:"POS-261208-A9", hub_id:731, products:Array(n).fill("3 × Tray")};
        assert.equal(hubReceiptHref(sale), base + "/handoff/orders/731");
        assert.equal(hubReceiptHref({...sale, hub_id:732}), base + "/handoff/orders/732");
    }
});

test("a report or an invalid Hub ID never generates a receipt link", () => {
    for (const hub_id of [undefined, null, 0, -1, 1.2, "12/other", Number.MAX_SAFE_INTEGER+1])
        assert.equal(hubReceiptHref({...paid,hub_id}), null);
    assert.equal(hubReceiptHref({...claim,hub_id:42}),null);
    assert.equal(hubReceiptHref({...paid,order:" ",hub_id:42}),null);
    for (const review_state of ["partial","awaiting","unavailable","cancelled","refunded"])
        assert.equal(hubReceiptHref({...paid,hub_id:42,review_state}),null);
});

test("verified pending orders open in Hub without implying a receipt", () => {
    for (const review_state of ["awaiting", "partial", "cancelled", "refunded"]) {
        const row = {...claim, hub_id:42, review_state};
        assert.equal(hubOrderHref(row),hubReceiptHref({...paid, hub_id:42}));
        assert.equal(hubReceiptHref(row),null);
    }
    for (const row of [{...claim,hub_id:42}, {...claim,hub_id:42,review_state:"unavailable"},
        {...claim,review_state:"partial"}, {hub_id:42,review_state:"awaiting"}])
        assert.equal(hubOrderHref(row),null);
});

test("activity links go only to the exact known Hub record", () => {
    const base = (process.env.NEXT_PUBLIC_HUB_URL ?? "https://hub.bethanyhouse.co.ke").replace(/\/$/, "");
    assert.equal(hubRecordHref("customer", 177), base + "/admin/sales/customers/177");
    assert.equal(hubRecordHref("order", 731), base + "/handoff/orders/731");
    for (const invalid of [null, undefined, -1, 1.2, "177", "177#v=token"]) {
        assert.equal(hubRecordHref("customer", invalid), null);
        assert.equal(hubRecordHref("order", invalid), null);
    }
});


test('Hub clearing work appears once in Confirm without a customer message', () => {
    const bare = {hub_id: 31, reference: 'BH-31', person: 'p31', conversation_id: 'c31',
        hub_payment_pending: true, review_state: 'awaiting', at: '2026-12-26T00:00:00Z'};
    const claim = {...bare, claim_id: 'claim31', quote: 'I paid.'};
    const other = {...bare, hub_id: 32, reference: 'BH-32', person: 'p32', conversation_id: 'c32', review_state:'partial'};
    const rows = splitEvidence([bare, claim, other, other]);
    assert.deepEqual(paymentQueueRows(rows, 'pending'), []);
    assert.deepEqual(paymentQueueRows(rows, 'paid'), []);
    assert.deepEqual(paymentQueueRows(rows, 'confirm'), [claim, other]);
    // Do not use a different person's payment to erase work, and keep a
    // missing-receipt report distinct from an actual Hub approval.
    const unlinked = {...claim, review_state: 'receipt_needed'};
    const anotherPerson = {...claim, person:'p-else'};
    const extra = splitEvidence([bare, unlinked, anotherPerson]);
    assert.deepEqual(paymentQueueRows(extra, 'pending'), [unlinked]);
    assert.deepEqual(paymentQueueRows(extra, 'confirm'), [bare, anotherPerson]);
});

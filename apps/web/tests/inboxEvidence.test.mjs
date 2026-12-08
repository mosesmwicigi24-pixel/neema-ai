import { test } from "node:test";
import assert from "node:assert/strict";
import { splitEvidence } from "../src/lib/inboxEvidence.ts";

const claim = {person:"one", reference:"BH-42", at:"2026-12-08T08:00:00Z"};
const paid = {person:"one", order:"BH-42", at:"2026-12-08T09:00:00Z"};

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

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

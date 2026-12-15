import { test } from "node:test";
import assert from "node:assert/strict";
import { teamEmailConflict } from "../src/lib/teamEmail.ts";

const sam = { id: "first", name: "Sam Example", email: "sam@example.test" };

test("Add Agent offers the saved account even when the name or capitalisation differs", () => {
    const match = teamEmailConflict([sam], "  Sam@EXAMPLE.test  ", "");
    assert.equal(match.agent, sam);
    assert.match(match.message, /Sam Example/);
    assert.equal(teamEmailConflict([sam], "other@example.test", ""), null);
    assert.equal(teamEmailConflict([sam], "", ""), null);
});

test("a 409 with a stale roster blocks only the rejected address until refresh", () => {
    const rejected = "SAM@example.test";
    const conflict = teamEmailConflict([], sam.email, rejected);
    assert.equal(conflict.agent, null);
    assert.match(conflict.message, /already in use/);
    assert.equal(teamEmailConflict([], "new@example.test", rejected), null);
    assert.equal(teamEmailConflict([sam], sam.email, rejected).agent, sam);
});

test("a legacy collision never links to an arbitrary team member", () => {
    const other = { id: "second", name: "Another", email: "SAM@example.test" };
    for (const roster of [[sam, other], [other, sam]]) {
        const conflict = teamEmailConflict(roster, sam.email, "");
        assert.equal(conflict.agent, null);
        assert.match(conflict.message, /More than one/);
    }
});

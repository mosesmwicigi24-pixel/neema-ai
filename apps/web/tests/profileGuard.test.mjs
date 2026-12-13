// Codex, 2026-12-12: the customer panel shows the inbox row while the full
// profile is on its way. The row has no tags; "Add tag" then sent only the new
// tag, and the server (which replaces the list) wrote every existing tag off
// as removed. Edits wait for the matching profile. Synthetic values only.
import { test } from "node:test";
import assert from "node:assert/strict";
import { canEditProfile, editBlockedReason, tagsWith } from "../src/lib/profileGuard.ts";

test("no edit is allowed from the row while the profile is slow, or after it failed", () => {
    assert.equal(canEditProfile("loading"), false);
    assert.equal(canEditProfile("failed"), false);
    assert.equal(canEditProfile("ready"), true);
    assert.match(editBlockedReason("loading"), /still loading/);
    assert.match(editBlockedReason("failed"), /did not load.*Retry/);
});

test("once ready, adding a tag sends the existing tags with it", () => {
    assert.deepEqual(tagsWith(["vip", "clergy"], "choir"), ["vip", "clergy", "choir"]);
    assert.deepEqual(tagsWith(["vip", "clergy"], "  choir  "), ["vip", "clergy", "choir"]);
});

test("a tag already there, or a blank one, changes nothing and drops nothing", () => {
    assert.deepEqual(tagsWith(["vip", "clergy"], "vip"), ["vip", "clergy"]);
    assert.deepEqual(tagsWith(["vip", "clergy"], "   "), ["vip", "clergy"]);
    assert.deepEqual(tagsWith(null, "first"), ["first"]);
});

test("the list that would be sent from the row alone is the bug this guards", () => {
    const rowTags = [];                         // what the row-built profile holds
    const sentFromRow = tagsWith(rowTags, "choir");
    assert.deepEqual(sentFromRow, ["choir"]);   // the server would drop vip and clergy
    assert.equal(canEditProfile("loading"), false);   // so it is never sent
});

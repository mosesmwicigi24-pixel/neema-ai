import { test } from "node:test";
import assert from "node:assert/strict";
import { chatNumber, handlingLabel, withLeadStage } from "../src/lib/customerFacts.ts";
import { inboxTimeAgo } from "../src/lib/utils.ts";

test("Inbox timestamps show elapsed hours and the remaining minutes", () => {
    const now = Date.parse("2026-12-19T10:00:00Z");
    assert.equal(inboxTimeAgo("2026-12-19T08:10:00Z", now), "1h 50m ago");
    assert.equal(inboxTimeAgo("2026-12-19T09:30:00Z", now), "30m ago");
    assert.equal(inboxTimeAgo("2026-12-19T10:00:00Z", now), "Just now");
    assert.equal(inboxTimeAgo("invalid", now), "—");
});

test("only the signed-in holder of a human conversation gets You", () => {
    const c = { intercept_mode:"human", assigned_agent_id:"a", assigned_agent_name:"Mary Jane" };
    assert.deepEqual(handlingLabel(c, "a"), { label:"You", mine:true, assigned:true });
    assert.equal(handlingLabel(c, "b").label, "Mary");
    assert.equal(handlingLabel(c).mine, false);
    assert.equal(handlingLabel({ ...c, assigned_agent_id:null }).label, "Unassigned");
    for (const [intercept_mode, label] of [["ai","Neema"], ["paused","Paused"]]) {
        const result = handlingLabel({ ...c, intercept_mode }, "a");
        assert.equal(result.label, label);
        assert.equal(result.mine, false);
    }
});

test("missing numbers and platform identifiers never become phone numbers", () => {
    const wa_id = "254700000000";
    assert.equal(chatNumber({ channel:"whatsapp", wa_id }), wa_id);
    for (const channel of ["facebook", "messenger", "instagram", "tiktok"]) {
        assert.equal(chatNumber({ channel, wa_id, external_id:wa_id }), "");
    }
    for (const value of [null, undefined, "123", "1234567890123456", "abc12345678"]) {
        assert.equal(chatNumber({ channel:"whatsapp", wa_id:value, external_id:wa_id }), "");
    }
});

test("lead stage is shared only across unambiguous linked profiles, never by name", () => {
    const row = { name:"Grace", person_id:"one", channel:"messenger", lead_stage:null };
    const linked = { ...row, channel:"whatsapp", lead_stage:"qualified" };
    const other = { ...linked, person_id:"two", lead_stage:"lost" };
    assert.equal(withLeadStage(row, [linked, other]).lead_stage, "qualified");
    assert.equal(withLeadStage(row, [other]).lead_stage, null);
    assert.equal(withLeadStage({ ...row, person_id:null }, [{ ...other, person_id:null }]).lead_stage, null);
    const conflict = { ...linked, lead_stage:"won" };
    assert.equal(withLeadStage(row, [linked, conflict]).lead_stage, "Check stage");
    assert.equal(withLeadStage(linked, [conflict]).lead_stage, "qualified");
    assert.equal(row.lead_stage, null);
});

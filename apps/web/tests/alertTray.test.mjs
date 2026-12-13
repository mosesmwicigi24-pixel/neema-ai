import { test } from "node:test";
import assert from "node:assert/strict";
import { newAlert, updateAlerts, silentAlert } from "../src/lib/alertTray.ts";

test("alerts keep a reliable time and conversation reference without extra payload", () => {
    const n = newAlert({conv_id:"first",ts:"1700000000",data:{secret:"omit"}}, "a", 1710000000000);
    assert.equal(n.convId, "first");
    assert.equal(n.at, "2023-11-14T22:13:20.000Z");
    assert.equal("data" in n,false);
    assert.equal(newAlert({ts:"bad"}, "b", 1000).at, new Date(1000).toISOString());
});
test("unread counts reflect only the retained items, read and dismiss are independent", () => {
    let items = [];
    for(let i=0;i<65;i++) items = updateAlerts(items, newAlert({}, String(i)));
    assert.equal(items.length,60);
    items = updateAlerts(items, "read", "64");
    assert.equal(items.filter(n=>!n.read).length,59);
    items = updateAlerts(items, "dismiss", "63");
    assert.equal(items.filter(n=>!n.read).length,58);
    assert.equal(updateAlerts(items, "read").filter(n=>n.read).length,59);
    assert.deepEqual(updateAlerts(items,"clear"),[]);
});
test("mute expires and never applies to incoming calls", () => {
    assert.equal(silentAlert("transfer", -1),true);
    assert.equal(silentAlert("order", 101, 100),true);
    assert.equal(silentAlert("order", 101, 101),false);
    assert.equal(silentAlert("incoming_call", -1),false);
});

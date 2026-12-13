import test from "node:test";
import assert from "node:assert/strict";
import { paymentUpdateLines, outreachBadge, templateSummary, templatePreview } from "../src/lib/messageKinds.ts";

const header = "[WhatsApp template «order_update_category» sent] first_name: Grace";
const saved = header + " · order_number: your order · status: payment received — thank you! Production begins.";
const receipt = "https://neema.bethanyhouse.co.ke/api/r/DEMA42";
const outbound = text => templateSummary(text, "outbound");

test("unmirrored templates show saved facts, never a guessed order or confirmation", () => {
    assert.deepEqual(outbound(saved), {fields:{template:"order_update_category", name:"Grace", order:"your order"}, recipient:"Grace", order:null, status:"Payment received — thank you! Production begins.", receipt:null});
    assert.equal(outbound(saved.replace("your order", "WA-261208-ABCDE")).order, "WA-261208-ABCDE");
    assert.equal(outbound(header.replace("Grace","there")).recipient, null);
    assert.equal(outbound(header).status, null);
    assert.equal(outbound(saved + " · tracking soon").status.endsWith(" · tracking soon"), true);
});

test("only exact Neema short receipts become links", () => {
    assert.equal(outbound(saved + " Receipt: " + receipt).receipt, receipt);
    assert.equal(templatePreview(saved + " Receipt: " + receipt, "outbound"), "Payment received — thank you! Production begins. · Receipt");
    for (const url of ["javascript:alert(1)", receipt + "?next=elsewhere", receipt.replace(".ke/", ".ke.example/"), receipt.replace("https:", "http:"), receipt + "/more", receipt.replace(".ke/", ".ke@evil.example/")]) {
        const result = outbound(saved + " Receipt: " + url);
        assert.equal(result.receipt, null);
        assert.ok(result.status.endsWith(url));
    }
});

test("never reinterpret customer text, normal mirrored messages or malformed records", () => {
    assert.equal(templateSummary(saved, "inbound"), null);
    assert.equal(templatePreview(saved, "inbound"), saved);
    for (const text of [null, "Hello *Grace*.", "Example " + saved, header + " · unknown: value"]) {
        assert.equal(outbound(text), null);
        assert.equal(templatePreview(text, "outbound"), text);
    }
});

test("nested, legacy and malformed template metadata cannot leak object strings", () => {
    for (const template of ["order_update_category", {kind:"template", template:"order_update_category"}, {}]) {
        assert.equal(outreachBadge({kind:"outreach", template, delivery:{status:"read"}}).label, "WhatsApp template · read");
    }
    assert.equal(outreachBadge({kind:"template", template:"invite"}).label, "WhatsApp template");
    assert.equal(outreachBadge({delivery:{status:{}}}), null);
    assert.equal(outreachBadge({kind:"outreach",class:"routine"}).label, "follow-up");
});

test("failed and unknown delivery warnings survive summary rendering", () => {
    for (const status of ["unknown","failed"]) {
        const badge = outreachBadge({template:{template:"order_update_category"},delivery:{status}, shadow:["held"]});
        assert.equal(badge.tone,"warn");
        assert.match(badge.label, status === "unknown" ? /check before resending/ : /not delivered/);
        assert.match(badge.detail, /held/);
    }
});

test("a summary keeps only the delivery label and accepts longer collision refs", () => {
    const meta = {kind:"outreach",template:{template:"order_update_category"}};
    assert.equal(outreachBadge(meta, true), null);
    assert.equal(outreachBadge({...meta,delivery:{status:"read"}}, true).label, "read");
    assert.equal(outreachBadge({...meta,delivery:{status:"failed"}}, true).tone, "warn");
    assert.equal(outbound(saved + " Receipt: " + receipt + "ABCD").receipt, receipt + "ABCD");
});

test("keep the thank-you together and give production its own line with or without a receipt", () => {
    for (const text of [saved.slice(0, -1), saved, saved + " Receipt: " + receipt]) {
        assert.deepEqual(paymentUpdateLines(outbound(text).status), ["Payment received — thank you!", "Production begins"]);
    }
    for (const value of [null, "Payment received — thank you! Production begins tomorrow.", "Shipped. Tracking: A.12", "Payment pending"]) {
        assert.equal(paymentUpdateLines(value), null);
    }
});

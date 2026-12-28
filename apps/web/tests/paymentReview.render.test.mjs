import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import path from 'node:path';
import fs from 'node:fs';
import { fileURLToPath } from 'node:url';

// Exercise the real component with fictional records without a browser or
// network. Compile the app's TypeScript and stub only its CSS module import.
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const require = createRequire(path.join(root, 'package.json'));
const Module = require('node:module');
const ts = require('typescript');
for (const ext of ['.ts', '.tsx']) {
    require.extensions[ext] = (mod, file) => {
        const source = fs.readFileSync(file, 'utf8');
        const js = ts.transpileModule(source, { fileName: file, compilerOptions: {
            module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX,
            esModuleInterop: true, target: ts.ScriptTarget.ES2020,
        } }).outputText;
        mod._compile(js, file);
    };
}
require.extensions['.css'] = mod => { mod.exports = new Proxy({}, { get: (_, key) => String(key) }); };
const resolve = Module._resolveFilename;
Module._resolveFilename = function(request, parent, ...rest) {
    return resolve.call(this, request.startsWith('@/') ? path.join(root, 'src', request.slice(2)) : request, parent, ...rest);
};
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');
const { PaymentList, PaymentReview, StaffPaymentReportAction, SunriseTabs, visibleInboxTabs } = require('./src/components/views/SunriseInbox.tsx');
function render(balance) {
    return renderToStaticMarkup(React.createElement(PaymentReview, {
        row: { claim_id: 'fictional-claim', conversation_id: 'fictional-conversation', name: 'Test Customer',
            channel: 'whatsapp', reference: 'WA-TEST-1', hub_id: 42, linked_by_staff: true,
            hub_transaction: { status: 'pending', approval: 'pending_review' }, review_state: 'awaiting',
            currency: 'KES', amount: '1000', balance },
        inline: true, open() {}, close() {}, canManage: true, refresh() {},
    }));
}
test('linked pending payment displays its remaining balance and Hub action', () => {
    const html = render('700.00');
    assert.match(html, /Awaiting confirmation/);
    assert.match(html, /Balance/);
    assert.match(html, /700/);
    assert.match(html, /Open order in Hub/);
    assert.match(html, /handoff\/orders\/42/);
    assert.match(html, /Receipt linked/);
});
test('linked pending payment keeps the highlight hidden when balance is missing or zero', () => {
    for (const value of [undefined, '0', '0.00']) {
        assert.doesNotMatch(render(value), /reviewHighlight/);
    }
});

const emptyPayments = { ready: true, pending: [], paid: [], closed: [], refresh() {} };

test('desktop keeps an empty Paid queue selected with a confirmed zero count', () => {
    const badges = visibleInboxTabs(emptyPayments, true, null, undefined, 0, true);
    const html = renderToStaticMarkup(React.createElement(SunriseTabs, {
        queue: 'paid', badges, scope: 'All channels', choose() {}
    }));
    assert.match(html, /data-view="paid" aria-pressed="true"[^>]*aria-label="Paid, 0"/);
    assert.ok(!visibleInboxTabs(emptyPayments, false, null, undefined, 0, true).some(tab => tab.key === 'paid'));
});

function renderPaid(payments) {
    return renderToStaticMarkup(React.createElement(PaymentList, {
        queue: 'paid', payments, channel: 'all', search: '', desktopPayments: true, compact: true
    }));
}

test('an empty Paid queue distinguishes verification, partial results and complete results', () => {
    const checking = renderPaid({ ...emptyPayments, refreshing: true });
    assert.match(checking, /Checking Hub/);
    assert.doesNotMatch(checking, /No open paid orders/);
    assert.match(renderPaid({ ...emptyPayments, incomplete: true }), /No open paid orders found yet/);
    assert.match(renderPaid(emptyPayments), /No open paid orders<\/strong>/);
});

test('payment report action is available only on eligible incoming customer words', () => {
    const base = {id: 'fictional-message', direction: 'inbound', sender: 'user', text: 'I paid.'};
    const renderFlag = (message, canManage = true, busy = null) => renderToStaticMarkup(
        React.createElement(StaffPaymentReportAction, {message, canManage, busy, mark() {}}));
    assert.match(renderFlag(base), /Flag payment/);
    assert.match(renderFlag({...base, staff_payment_report: true}), /Unflag payment/);
    assert.match(renderFlag(base, true, base.id), /disabled[^>]*.*Saving/);
    assert.equal(renderFlag(base, false), '');
    assert.equal(renderFlag({...base, direction: 'outbound', sender: 'ai'}), '');
    assert.equal(renderFlag({...base, media_type: 'image'}), '');
    assert.equal(renderFlag({...base, meta: {kind: 'reaction'}}), '');
    assert.equal(renderFlag({...base, meta: {kind: 'edited'}}), '');
    assert.equal(renderFlag({...base, meta: {kind: 'form'}}), '');
    assert.match(renderFlag({...base, media_type: 'audio', transcript_status: 'done'}), /Flag payment/);
});


test('Hub-only waiting payment links to its exact order without inventing a customer report', () => {
    const html = renderToStaticMarkup(React.createElement(PaymentReview, {
        row: {hub_id: 42, conversation_id: 'fictional', person:'fictional-person',
            reference:'BH-42', channel:'whatsapp', name:'Fictional customer',
            review_state:'awaiting', hub_payment_pending:true, amount:'220.00', currency:'USD',
            at:'2026-12-26T00:00:00Z'},
        inline:true, canManage:true, open(){},close(){},refresh(){}
    }));
    assert.match(html,/Awaiting confirmation/);
    assert.match(html,/Open order in Hub/);
    assert.doesNotMatch(html,/Save receipt|Customer report|Find Hub transaction/);
});

test('staff memory provision renders a distinct actionable control', () => {
    const {StaffMemoryControl} = require('./src/components/ui/StaffMemoryControl.tsx');
    const html=renderToStaticMarkup(React.createElement(StaffMemoryControl,{convId:'fictional-conversation'}));
    assert.match(html,/Update Neema memory/);
    assert.match(html,/aria-expanded="false"/);
});

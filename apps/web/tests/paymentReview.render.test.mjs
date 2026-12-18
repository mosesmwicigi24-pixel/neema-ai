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
const { PaymentReview } = require('./src/components/views/SunriseInbox.tsx');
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

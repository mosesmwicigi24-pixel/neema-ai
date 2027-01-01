import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import path from 'node:path';
import fs from 'node:fs';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const require = createRequire(path.join(root, 'package.json'));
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
require.extensions['.css'] = mod => { mod.exports = new Proxy({}, { get: (_, key) => key === '__esModule' ? false : String(key) }); };
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');
const { ActiveProductEvidence } = require('./src/components/ui/ActiveProductEvidence.tsx');
const { PrivateCommentReply } = require('./src/components/views/PrivateCommentReply.tsx');
const render = focus => renderToStaticMarkup(React.createElement(ActiveProductEvidence, { focus }));
const privateReply = status => renderToStaticMarkup(React.createElement(PrivateCommentReply, {
    reply: { status, comment_id: 'fictional-comment', messenger_conversation_id: 'fictional-thread',
        thread_url: 'https://business.facebook.com/inbox', text: 'Fictional shop reply' },
    onOpenThread: () => {},
}));

test('active product displays exact named variant, source and official product navigation', () => {
    const html = render({ name: 'Silver Communion Tray', slug: 'silver-tray', variant_label: '40 cups',
        variant_sku:'FIC-S40', source: 'explicit_option' });
    for (const phrase of ['Current product', 'Silver Communion Tray', '40 cups', 'FIC-S40', 'Customer selected this option']) {
        assert.match(html, new RegExp(phrase));
    }
    assert.match(html, /bethanyhouse\.co\.ke\/product\/silver-tray/);
    assert.doesNotMatch(html, /Paid|Confirmed purchase|Invoice/);
});

test('unselected options ask for clarification and unresolved photos never show an unrelated item', () => {
    assert.match(render({ name: 'Communion Tray', slug:'tray', variant_unselected: true }), /Confirm the product option/);
    assert.match(render({ source:'unresolved_photo' }), /Needs product clarification/);
    assert.doesNotMatch(render({ source:'unresolved_photo' }), /View product/);
});

test('untrusted product slugs cannot produce an external link', () => {
    assert.doesNotMatch(render({ name:'Fictional product', slug:'https://invalid.example/secret' }), /href=/);
});

test('private reply cards distinguish the three outcomes and only open accepted threads', () => {
    assert.match(privateReply('accepted'), /Accepted by Messenger/);
    assert.match(privateReply('accepted'), /Open thread/);
    assert.match(privateReply('failed'), /Send failed/);
    assert.match(privateReply('unknown'), /Send unconfirmed/);
    assert.doesNotMatch(privateReply('failed'), /Open thread|Open in Meta/);
    assert.doesNotMatch(privateReply('unknown'), /Open thread|Open in Meta/);
});

test('correction is offered only to the enabled staff context and unresolved state is clear', () => {
    const focus = { name:'Fictional Tray', slug:'fictional-tray', revision:'fixture-revision' };
    assert.doesNotMatch(render(focus), /Clear for clarification/);
    const editable = renderToStaticMarkup(React.createElement(ActiveProductEvidence, { focus, onClear: () => {} }));
    assert.match(editable, /Clear for clarification/);
    const unresolved = render({ source:'unresolved_customer_subject', operator_review:true });
    assert.match(unresolved, /Needs product clarification/);
    assert.match(unresolved, /Team review requested/);
    assert.doesNotMatch(unresolved, /View product|Clear for clarification/);
});

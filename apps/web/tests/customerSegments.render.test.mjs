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
const { CustomerSegments, ReportsView } = require('./src/components/views/ReportsView.tsx');
const fixture = {
    as_of: '2026-12-28T09:00:00Z', customers: 100,
    countries: [], confirmed_market: 60, inferred_market: 10, unknown_market: 30,
    languages: [], channels: [],
    basis: { market: 'Fixture', language: 'Fixture', channel: 'Fixture' }
};
test('the customer data quality report distinguishes zero counts from absent information', () => {
    const render = quality => renderToStaticMarkup(React.createElement(CustomerSegments, {
        data: { ...fixture, quality }
    }));
    const html = render({ named: 70, phone_evidence: 63, email_known: 40, multi_channel: 20,
        phone_conflicts: 0, unlinked_profiles: 5 });
    assert.match(html, /Customer data quality/);
    assert.match(html, /Named profiles/);
    assert.match(html, /Shared phone claims/);
    assert.match(html, /Profiles sharing a number/);
    assert.match(html, /70%/);
    assert.doesNotMatch(render(undefined), /Customer data quality/);
});

// The Customers report has an independent aggregate endpoint. The legacy
// conversation request must never hide its navigation or present false zeros.
test('customer navigation is available while conversation data is loading', () => {
    const html = renderToStaticMarkup(React.createElement(ReportsView, {
        agents: [], orders: [], onToast: () => {}, isMobile: true
    }));
    assert.match(html, /<button[^>]*>Customers<\/button>/);
    assert.match(html, /Loading every conversation for the report/);
    assert.match(html, /Total Conversations<\/div><div[^>]*>—<\/div>/);
    assert.doesNotMatch(html, /0 conversations/);
});

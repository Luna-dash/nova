const { test } = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');
const fs = require('node:fs');
const Module = require('node:module');
const path = require('node:path');
function load(relative) {
 const filename = path.resolve(__dirname, relative);
 const mod = new Module(filename, module);
 mod.paths = module.paths;
 const nativeRequire = mod.require.bind(mod);
 mod.require = id => (id === '../../usageHistory' || id === '../usageHistory') ? usage : nativeRequire(id);
 mod._compile(ts.transpileModule(fs.readFileSync(filename, 'utf8'), { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX } }).outputText, filename);
 return mod.exports;
}
const usage = load('../src/usageHistory.ts');
const sample = (date, prompt = 100, cached = 50) => ({ ...usage.emptyCounts(), run: 'r', date, prompt_tokens: prompt, completion_tokens: 10, total_tokens: prompt + 10, reported_steps: 1, ...(cached === null ? {} : { cached_tokens: cached, cache_input_tokens: prompt, cache_reported_steps: 1 }) });
test('2h buckets align to local even hours, filling idle buckets', () => {
 const rows = usage.bucketUsage([sample('2026-10-31T01:59:59'), sample('2026-10-31T02:00:00'), sample('2026-10-31T06:01:00')], '2h');
 assert.deepEqual(rows.map(b => new Date(b.time).getHours()), [0, 2, 4, 6]);
 assert.equal(rows[2].reported_steps, 0);
 assert.equal(usage.cacheRate(rows[2]), null);
});
test('daily and Monday-week buckets cross month and year boundaries', () => {
 const samples = [sample('2025-12-31T23:59:00'), sample('2026-01-01T00:01:00'), sample('2026-01-05T00:00:00')];
 assert.equal(usage.bucketUsage(samples, 'day').length, 6);
 const weeks = usage.bucketUsage(samples, 'week');
 assert.deepEqual(weeks.map(b => usage.localDay(new Date(b.time))), ['2025-12-29', '2026-01-05']);
 assert.equal(weeks[0].prompt_tokens, 200);
});
test('cache rate is token-weighted; unknown reports are excluded, explicit zero retained', () => {
 const totals = usage.sumUsage([sample('2026-01-01', 100, 80), sample('2026-01-01', 900, 90), sample('2026-01-01', 1000, null)]);
 assert.equal(usage.cacheRate(totals), .17);
 assert.equal(totals.cache_reported_steps, 2);
 assert.equal(usage.cacheRate(sample('2026-01-01', 100, 0)), 0);
 assert.equal(usage.cacheRate(sample('2026-01-01', 100, null)), null);
});
test('date range includes local boundaries and rejects invalid dates', () => {
 assert.equal(usage.inRange('2026-01-01T23:59:00', '2026-01-01', '2026-01-01'), true);
 assert.equal(usage.inRange('invalid', '2026-01-01', '2026-01-01'), false);
 assert.equal(usage.bucketUsage([], '2h').length, 0);
 assert.equal(usage.bucketUsage([sample('invalid')], 'day').length, 0);
});
test('SVG uses two axes and splits cache line over unknown buckets', () => {
 const original = require.extensions['.ts'];
 require.extensions['.ts'] = (mod, filename) => mod._compile(ts.transpileModule(fs.readFileSync(filename, 'utf8'), { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS } }).outputText, filename);
 try {
  const { UsageChart } = load('../src/components/sessions/UsageChart.tsx');
  const React = require('react');
  const { renderToStaticMarkup } = require('react-dom/server');
  const buckets = usage.bucketUsage([sample('2026-01-01T00:00:00', 100, 80), sample('2026-01-01T02:00:00', 100, null), sample('2026-01-01T04:00:00', 100, 0)], '2h');
  const html = renderToStaticMarkup(React.createElement(UsageChart, { buckets }));
  assert.match(html, /100%/);
  assert.match(html, /缓存命中率/);
  assert.match(html, /未报告/);
  const d = html.match(/<path d="([^"]*)"/)[1];
  assert.equal((d.match(/M/g) || []).length, 2);
  assert.equal((d.match(/L/g) || []).length, 0);
 } finally { if (original) require.extensions['.ts'] = original; else delete require.extensions['.ts']; }
});

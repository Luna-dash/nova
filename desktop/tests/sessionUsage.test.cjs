const { test } = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');
const fs = require('node:fs');
const Module = require('node:module');
const path = require('node:path');
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');
function load(filename) {
 const mod = new Module(filename, module); mod.paths = module.paths;
 const original = mod.require.bind(mod);
 mod.require = id => id.startsWith('.') ? load(path.resolve(path.dirname(filename), id + '.ts')) : original(id);
 mod._compile(ts.transpileModule(fs.readFileSync(filename, 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
 }).outputText, filename);
 return mod.exports;
}
const { SessionUsage } = load(path.resolve(__dirname, '../src/components/sessions/SessionUsage.tsx'));
const usage = extra => ({steps: 0, reported_steps: 0, prompt_tokens: 0, completion_tokens: 0, total_tokens: 0,
 cached_tokens: 0, cache_input_tokens: 0, cache_reported_steps: 0,
 input_reported_steps: 0, output_reported_steps: 0, total_reported_steps: 0, ...extra});
const render = value => renderToStaticMarkup(React.createElement(SessionUsage, {usage: value}));

test('session usage distinguishes unavailable, empty and wholly unreported usage', () => {
 assert.match(render(undefined), /用量暂不可用/);
 assert.match(render(usage()), /尚无模型请求/);
 const html = render(usage({steps: 3}));
 assert.match(html, /模型未上报用量/);
 assert.match(html, /未上报/);
 assert.doesNotMatch(html, />0<|0\.0%/);
});
test('session usage displays cumulative counts and weighted cache rate without double counting', () => {
 const html = render(usage({steps: 2, reported_steps: 2, input_reported_steps: 2, output_reported_steps: 2,
  total_reported_steps: 2, prompt_tokens: 1000, completion_tokens: 200, total_tokens: 1200,
  cached_tokens: 400, cache_input_tokens: 800, cache_reported_steps: 1}));
 assert.match(html, /1,200 Token/);
 assert.match(html, /输入（含缓存）/);
 assert.match(html, /50\.0%/);
 assert.match(html, /用量已上报 2\/2 次/);
 assert.doesNotMatch(html, /总量仅含已知部分/);
});
test('missing individual fields are not rendered as zero; explicit zero is retained', () => {
 const partial = render(usage({steps: 2, reported_steps: 1, prompt_tokens: 50, input_reported_steps: 1}));
 assert.match(partial, /总量仅含已知部分/);
 assert.doesNotMatch(partial, />0<|0\.0%/);
 const zero = render(usage({steps: 1, reported_steps: 1, input_reported_steps: 1, output_reported_steps: 1,
  total_reported_steps: 1, cache_reported_steps: 1, cache_input_tokens: 100}));
 assert.match(zero, />0</);
 assert.match(zero, /0\.0%/);
});
test('session usage is located in overview rather than main conversation', () => {
 const source = fs.readFileSync(path.resolve(__dirname, '../src/components/sessions/SessionConsole.tsx'), 'utf8');
 assert.match(source, /tab === 'overview'[\s\S]*<SessionUsage usage=\{snapshot\.usage\}/);
});

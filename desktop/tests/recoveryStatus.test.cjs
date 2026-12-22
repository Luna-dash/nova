const { test } = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');
const fs = require('node:fs');
const Module = require('node:module');
const path = require('node:path');
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');
function load(relative) {
 const filename = path.resolve(__dirname, relative);
 const mod = new Module(filename, module);
 mod.paths = module.paths;
 const original = mod.require.bind(mod);
 mod.require = id => id.startsWith('.') ? load(path.relative(__dirname, path.resolve(path.dirname(filename), id + (id.endsWith('RecoveryPanel') ? '.tsx' : '.ts')))) : original(id);
 mod._compile(ts.transpileModule(fs.readFileSync(filename, 'utf8'), { compilerOptions: {
  module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX,
 } }).outputText, filename);
 return mod.exports;
}
const { recoveryView } = load('../src/components/sessions/recoveryStatus.ts');
const { RecoveryPanel } = load('../src/components/sessions/RecoveryPanel.tsx');
const { applySync, mergeProjection } = load('../src/conversationSync.ts');
function snapshot() {
 return { session: { id: 's' }, messages: [], calls: [], runs: [], cursor: 10,
  history: { before: 5, has_more: true }, recovery: {
   latest_run: { id: 'r', status: 'completed', outcome: {source: 'runtime', status: 'partial'} },
   inputs: {accepted: 5, applied: 2, queued: 2, rejected: 1, pending: [], has_more: false},
   approvals: {count: 0, items: [], has_more: false}, unknown_calls: {count: 0, items: [], has_more: false},
   note: {version: 2, through_seq: 8, trimmed_seq: 5, newer_messages: 2, latest_event_seq: 10, live_diagnostic: null},
  } };
}
function render(s) { return renderToStaticMarkup(React.createElement(RecoveryPanel, {snapshot: s})); }
test('normal execution states render no recovery or maintenance panel', () => {
 for (const status of ['queued', 'running', 'waiting_user', 'waiting_approval', 'stopping', 'completed', 'cancelled', 'failed']) {
  const s = snapshot(); s.recovery.latest_run.status = status;
  assert.equal(recoveryView(s), null, status);
  assert.equal(render(s), '', status);
 }
 const s = snapshot(); s.recovery.latest_run = null;
 assert.equal(render(s), '');
 assert.equal(render({...s, recovery: undefined}), '');
});
test('internal maintenance, checkpoint and ledger facts are retained but never rendered', () => {
 const s = snapshot();
 s.maintenance_warning = {diagnostic: {category: 'private', stage: 'maintenance'}, published_since: false};
 s.recovery.task = {task_id: 'root', run_id: 'continued', checkpoint: {goal: 'PRIVATE_GOAL', next: 'PRIVATE_NEXT'},
  needs_refresh: true, selector: {degraded: true, deferred: 'selector_unavailable', last_failure: {seq: 9, category: 'timeout'}},
  ledger: {path: 'private-task.md', observation: null}};
 s.recovery.note.live_diagnostic = {building: true, publication: 'deferred', deferrals: 3};
 const before = JSON.stringify(s);
 assert.equal(render(s), '');
 assert.equal(JSON.stringify(s), before);
 const app = fs.readFileSync(path.resolve(__dirname, '../src/App.tsx'), 'utf8');
 assert.doesNotMatch(app, /data-maintenance-warning|snapshot\??\.maintenance_warning/);
});
test('historical unknown effects remain visible with a newer completed run', () => {
 const s = snapshot(); s.recovery.unknown_calls.count = 1;
 s.recovery.unknown_calls.items = [{id: 'PRIVATE_CALL', run_id: 'PRIVATE_RUN', tool_name: 'write_file', state: 'unknown', effect: 'unknown'}];
 s.recovery.task = {checkpoint: {goal: 'PRIVATE_GOAL'}};
 const html = render(s);
 assert.match(html, /有操作结果需要核查/);
 assert.match(html, /1 次操作/); assert.match(html, /不要直接重试/); assert.match(html, /write_file/);
 assert.match(html, /role="status"/);
 assert.doesNotMatch(html, /PRIVATE_|<details|<button|onClick|检查点|维护|事件序号/);
});
test('unknown total still warns when detail list is empty', () => {
 const s = snapshot(); s.recovery.unknown_calls.count = 4;
 assert.match(render(s), /4 次操作/);
 assert.doesNotMatch(render(s), /涉及操作/);
});
test('interrupted and review-needed tasks show a concise non-actionable warning', () => {
 const s = snapshot();
 for (const status of ['interrupted', 'needs_review']) {
  s.recovery.latest_run.status = status;
  s.recovery.latest_run.end_reason = 'PRIVATE_REASON';
  const html = render(s);
  assert.match(html, /请先检查/);
  assert.doesNotMatch(html, /PRIVATE_REASON|<button|<details|onClick/);
 }
 s.recovery.unknown_calls.count = 1;
 assert.match(render(s), /操作结果需要核查/);
});
test('sync updates facts even without timeline changes; history pages do not overwrite them', () => {
 const s = snapshot();
 const facts = {...s.recovery, inputs: {...s.recovery.inputs, queued: 4}};
 const updated = applySync(s, {...s, recovery: facts, from_cursor: 10, next_cursor: 10, has_more: false, reset: false});
 assert.equal(updated.recovery.inputs.queued, 4);
 const history = {messages: [{id: 1}], calls: [], runs: [], history: {before: 1, has_more: false}};
 assert.equal(mergeProjection(updated, history, true).recovery.inputs.queued, 4);
});

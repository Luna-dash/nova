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
 mod.require = id => {
  // Isolate rich text, images and time; keep actual Timeline and evidence parser.
  if (id === '../../api' || id === '../api') return { textOf: value => typeof value === 'string' ? value : '' };
  if (id === './Artifacts') return { ArtifactCards: () => null };
  if (id === '../sessions/ImageAttachments' || id === './ImageAttachments') return { MessageImages: () => null };
  if (id === './MessageTime') return { MessageTime: ({at}) => at ? React.createElement('time', {dateTime: at}, at) : null };
  if (id === './ArtifactDocument') return { ArtifactDocument: ({children, calls}) => React.createElement('div', {'data-document-calls': calls.map(c => c.id).join(',')}, children) };
  if (id === './StaticDocument') return { StaticDocument: ({children}) => React.createElement('div', null, children) };
  if (id.startsWith('.')) {
   const base = path.resolve(path.dirname(filename), id);
   return load(fs.existsSync(base + '.tsx') ? base + '.tsx' : base + '.ts');
  }
  return original(id);
 };
 mod._compile(ts.transpileModule(fs.readFileSync(filename, 'utf8'), { compilerOptions: {
  module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX,
 } }).outputText, filename);
 return mod.exports;
}
const { Timeline } = load(path.resolve(__dirname, '../src/components/timeline/Timeline.tsx'));
function render(call) {
 const snapshot = { session: {id: 's'}, busy: false, runs: [{id: 'r', status: 'completed'}],
  messages: [{id: 1, run: 'r', role: 'assistant', content: '交付', interrupted: false}],
  calls: [{id: 'c', run_id: 'r', message_seq: 1, ordinal: 0, tool_name: 'report_task', state: 'succeeded', effect: 'none', ...call}] };
 return renderToStaticMarkup(React.createElement(Timeline, {snapshot}));
}
test('actual timeline keeps file verification records out of the process panel', () => {
 const html = render({result_json: JSON.stringify({status: 'completed', file_verification: {files: [{status: 'observed'}, {status: 'observed'}]}})});
 assert.doesNotMatch(html, /任务状态由助手报告|文件已确认存在|文件核对记录|不代表文件内容正确|data-evidence-status/);
 assert.doesNotMatch(html, /<details|模型声明：未明确|文件未核验/);
});
test('collapsed process panel does not render tool status details', () => {
 const html = render({effect: 'unknown'});
 assert.doesNotMatch(html, /执行效果未知：请先核查|任务状态由助手报告|data-evidence-status/);
 assert.doesNotMatch(html, /<details/);
});

test('live model preview omits its status label and stays inside a scrollable process panel', () => {
 const snapshot = {session: {id: 's'}, busy: true, question: null, approval: null,
  runs: [{id: 'r', status: 'running'}], messages: [], calls: [],
  live: {run_id: 'r', phase: 'model', text: 'partial output'}};
 const html = renderToStaticMarkup(React.createElement(Timeline, {snapshot}));
 assert.doesNotMatch(html, /正在生成|临时预览/);
 assert.match(html, /partial output/);
 assert.match(html, /data-process-scroll[^>]*class="[^"]*flex-1[^"]*overflow-y-auto/);
 assert.match(html, /data-process-panel[^>]*style="[^"]*max-height:min\(240px, var\(--process-max-height, 240px\)\)/);
});

test('final answer retains same-run artifacts across user interventions and excludes other runs', () => {
 const snapshot = {session: {id: 's', workspace: '/work'}, busy: false,
  runs: [{id: 'r', status: 'completed'}, {id: 'other', status: 'completed'}],
  messages: [
   {id: 1, run: 'r', role: 'assistant', content: '生成文件'},
   {id: 2, run: 'r', role: 'user', content: '继续'},
   {id: 3, run: 'r', role: 'assistant', content: '[结果](report.html)'},
  ],
  calls: [
   {id: 'report', run_id: 'r', message_seq: 1, ordinal: 0, tool_name: 'report_task', state: 'succeeded'},
   {id: 'foreign', run_id: 'other', message_seq: null, ordinal: 0, tool_name: 'report_task', state: 'succeeded'},
  ]};
 const html = renderToStaticMarkup(React.createElement(Timeline, {snapshot}));
 assert.match(html, /data-document-calls="report"[^>]*>\[结果\]/);
 assert.doesNotMatch(html, /data-document-calls="[^"]*foreign/);
 assert.ok(html.indexOf('继续') < html.indexOf('[结果]'));
});

test('final answer has no duplicate time row while user and process times remain', () => {
 const snapshot = {session: {id: 's'}, busy: false, calls: [], runs: [{id: 'r', status: 'completed'}], messages: [
  {id: 1, run: 'r', role: 'user', content: '请求', created_at: '2026-11-16T10:00:00Z'},
  {id: 2, run: 'r', role: 'assistant', content: '结论', created_at: '2026-11-16T10:01:00Z'},
 ]};
 const html = renderToStaticMarkup(React.createElement(Timeline, {snapshot}));
 assert.match(html, /<time dateTime="2026-11-16T10:00:00Z"/);
 assert.match(html, /data-message-role="assistant"/);
 assert.doesNotMatch(html, /2026-11-16T10:01:00Z/);
 const running = {...snapshot, runs: [{id: 'r', status: 'running'}]};
 const processHtml = renderToStaticMarkup(React.createElement(Timeline, {snapshot: running}));
 assert.match(processHtml, /<time dateTime="2026-11-16T10:01:00Z"/);
});

test('runs without an assistant or call retain one terminal marker after the last input', () => {
 for (const [status, label] of [['failed', '执行失败'], ['cancelled', '已取消'], ['interrupted', '已中断'], ['needs_review', '结果待核查']]) {
  const snapshot = {session: {id: 's'}, calls: [], busy: false,
   runs: [{id: 'old', status}, {id: 'next', status: 'completed'}], messages: [
    {id: 1, run: 'old', role: 'user', content: 'initial'},
    {id: 2, run: 'old', role: 'user', content: 'adjustment'},
    {id: 3, run: 'next', role: 'user', content: 'retry'},
    {id: 4, run: 'next', role: 'assistant', content: 'result'},
   ]};
  const html = renderToStaticMarkup(React.createElement(Timeline, {snapshot}));
  assert.equal(html.split(label).length, 2, status);
  assert.ok(html.indexOf('adjustment') < html.indexOf(label) && html.indexOf(label) < html.indexOf('retry'));
  assert.doesNotMatch(html, /data-process-panel/);
 }
});

function renderIntervention({finished = false, partial = false} = {}) {
 const snapshot = {session: {id: 's'}, busy: !finished,
  runs: [{id: 'r', status: finished ? 'completed' : 'running'}],
  messages: [
   {id: 1, run: 'r', role: 'assistant', content: 'before'},
   {id: 2, run: 'r', role: 'user', content: 'new direction'},
   ...(finished ? [{id: 3, run: 'r', role: 'assistant', content: 'final answer'}] : []),
  ],
  calls: partial ? [{id: 'c', run_id: 'r', message_seq: 0, ordinal: 0, tool_name: 'file_read', state: 'succeeded'}] : [],
  run_steps: {r: [{title: 'plan A', status: 'done'}, {title: 'plan B', status: 'in_progress'}]},
  live: finished ? null : {run_id: 'r', phase: 'model', text: 'new preview'}};
 return renderToStaticMarkup(React.createElement(Timeline, {snapshot}));
}

test('live preview follows the user intervention and shares one plan with earlier blocks', () => {
 const html = renderIntervention();
 assert.match(html, /new direction[\s\S]*new preview/);
 assert.equal(html.split('plan A').length, 2);
});

test('a plan moved to the live tail still folds successful plan-only updates, not failures', () => {
 for (const state of ['succeeded', 'failed']) {
  const snapshot = {session: {id: 's'}, busy: true, runs: [{id: 'r', status: 'running'}],
   messages: [{id: 1, run: 'r', role: 'assistant', content: ''}, {id: 2, run: 'r', role: 'user', content: 'adjust'}],
   calls: [{id: 'c', run_id: 'r', message_seq: 1, ordinal: 0, tool_name: 'update_steps', state}],
   run_steps: {r: [{title: 'plan A', status: 'in_progress'}]}, live: {run_id: 'r', phase: 'model', text: 'preview'}};
  const html = renderToStaticMarkup(React.createElement(Timeline, {snapshot}));
  assert.equal(html.split('data-process-panel').length - 1, state === 'succeeded' ? 1 : 2, state);
 }
});

test('the run plan appears once after completion, including partially loaded calls', () => {
 for (const partial of [false, true]) {
  const html = renderIntervention({finished: true, partial});
  assert.equal(html.split('1/2 阶段').length, 2);
  assert.match(html, /new direction[\s\S]*1\/2 阶段[\s\S]*final answer/);
 }
});

test('branch action is icon-only, labelled, optional and disabled while busy', () => {
 const snapshot = {session:{id:'s'}, busy:false, runs:[{id:'r',status:'completed'}], calls:[], messages:[{id:1,run:'r',role:'user',content:'请求'}]};
 const renderBranch = (props={}) => renderToStaticMarkup(React.createElement(Timeline, {snapshot,onBranch:()=>{},...props}));
 const html = renderBranch();
 assert.match(html, /aria-label="从此请求创建分支"/);
 assert.match(html, /title="从此请求创建分支（不会更改工作区文件）"/);
 assert.match(html, /<svg[^>]*aria-hidden="true"/);
 assert.doesNotMatch(html, />从此请求创建分支/);
 assert.doesNotMatch(html, /<button[^>]*\sdisabled=""/);
 assert.match(renderBranch({snapshot:{...snapshot,busy:true}}), /<button[^>]*\sdisabled=""/);
 assert.doesNotMatch(renderBranch({onBranch:undefined}), /<button/);
});

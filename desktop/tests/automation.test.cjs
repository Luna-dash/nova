const { test } = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');
const fs = require('node:fs');
const Module = require('node:module');
const path = require('node:path');
function harness(initialData, { previewHandler, listHandler } = {}) {
 let data = initialData;
 const values = []; const calls = []; const effects = []; let cursor = 0; let effectCursor = 0; let refreshCount = 0;
 const filename = path.resolve(__dirname, '../src/components/tools/AutomationPanel.tsx');
 const mod = new Module(filename, module);
 mod.paths = Module._nodeModulePaths(path.dirname(filename));
 const original = mod.require.bind(mod);
 const fakeStore = {
  async refresh() { refreshCount += 1; return data; },
 };
 const fakeClient = {
  async call(op, args) {
   calls.push({ op, args });
   if (op === 'automation.list') return listHandler ? listHandler(args) : data;
   if (op === 'automation.preview') return previewHandler ? previewHandler(args) : { valid: true, next_runs: [1700000000, 1700003600, 1700007200], error: '' };
   return { ok: true };
  },
 };
 mod.require = id => id === 'react' ? {
  useState(initial) { const i = cursor++; if (!(i in values)) values[i] = typeof initial === 'function' ? initial() : initial;
   return [values[i], value => { values[i] = typeof value === 'function' ? value(values[i]) : value; }]; },
  useEffect(fn, deps) {
   const i = effectCursor++;
   const prev = effects[i];
   const changed = !prev || !deps || !prev.deps || deps.length !== prev.deps.length || deps.some((d, idx) => !Object.is(d, prev.deps[idx]));
   if (changed) {
    if (prev && typeof prev.cleanup === 'function') prev.cleanup();
    const cleanup = fn();
    effects[i] = { deps, cleanup };
   }
  },
 } : id === '../../bridge' ? {
  getBridgeClient: () => fakeClient,
  useDomainStore: () => ({ status: 'ready', view: data, error: null, stale: false }),
 } : id === '../../bridge/stores' ? {
  getAutomationStore: () => fakeStore,
 } : original(id);
 mod._compile(ts.transpileModule(fs.readFileSync(filename, 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
 }).outputText, filename);
 return {
  calls,
  get refreshCount() { return refreshCount; },
  setData(next) { data = next; },
  render(extraProps = {}) { cursor = 0; effectCursor = 0; return mod.exports.AutomationPanel({ session: 'source', ...extraProps }); },
  cleanup() { for (const eff of effects) { if (eff && typeof eff.cleanup === 'function') eff.cleanup(); } },
 };
}
function walk(node, predicate) {
 if (!node || typeof node !== 'object') return [];
 if (Array.isArray(node)) return node.flatMap(child => walk(child, predicate));
 return [...(predicate(node) ? [node] : []), ...walk(node.props?.children, predicate)];
}
const button = (tree, label) => walk(tree, n => n.type === 'button' && n.props.children === label)[0];
const flush = () => new Promise(resolve => setImmediate(resolve));
const fixture = () => ({ tasks: [{ id: 'task', source: 'source', session: 'dedicated', revision: 3,
 spec: { name: 'Watch', prompt: 'Inspect', kind: 'interval', interval: 60, enabled: false, mode: 'auto', max_steps: 5, time_budget: 30 }, due: null, error: '' }],
 instances: [{ id: 'reminder', task: 'task', status: 'reminder', session: 'dedicated', created: 100, callback: 'pending', error: '' }], error: '' });
async function mounted(data, body, opts) {
 const previous = global.window;
 const decisions = [];
 let intervalCalls = 0;
 global.window = {
  setInterval: () => { intervalCalls += 1; return 1; },
  clearInterval: () => {},
  confirm: text => { decisions.push(text); return true; },
 };
 const h = harness(data, opts); h.render(); await flush();
 try {
  assert.equal(intervalCalls, 0, 'AutomationPanel must be push-driven with zero setInterval polling');
  await body(h, decisions);
 } finally { h.cleanup(); global.window = previous; }
}
test('automation editing always saves paused with source and optimistic revision', async () => {
 await mounted(fixture(), async h => {
  button(h.render(), '编辑').props.onClick();
  walk(h.render(), n => n.type === 'form')[0].props.onSubmit({ preventDefault() {} }); await flush();
  const saved = h.calls.find(x => x.op === 'automation.save');
  assert.equal(saved.args.session, 'source'); assert.equal(saved.args.task, 'task'); assert.equal(saved.args.revision, 3);
  assert.equal(saved.args.spec.enabled, false); assert.equal(saved.args.spec.mode, 'auto');
 });
});
test('automation enable, manual start and cancel send their exact operation envelopes', async () => {
 await mounted(fixture(), async (h, confirmations) => {
  button(h.render(), '启用').props.onClick(); await flush();
  assert.deepEqual(h.calls.find(x => x.op === 'automation.enable').args, { task: 'task', revision: 3, enabled: true });
  button(h.render(), '启动这次').props.onClick(); await flush();
  assert.deepEqual(h.calls.find(x => x.op === 'automation.start').args, { instance: 'reminder' });
  button(h.render(), '取消这次').props.onClick(); await flush();
  assert.deepEqual(h.calls.find(x => x.op === 'automation.cancel').args, { instance: 'reminder' });
  assert.equal(confirmations.length, 2);
 });
});
test('callback retry requires explicit confirmation and targets only the failed instance', async () => {
 const data = fixture(); data.instances[0].status = 'completed'; data.instances[0].callback = 'failed';
 await mounted(data, async (h, confirmations) => {
  assert.equal(button(h.render(), '启动这次'), undefined);
  button(h.render(), '重试完成回调').props.onClick(); await flush();
  assert.match(confirmations[0], /副作用/);
  assert.deepEqual(h.calls.find(x => x.op === 'automation.retry_callback').args, { instance: 'reminder' });
 });
});
test('automation delete requires confirmation and sends task id and revision', async () => {
 await mounted(fixture(), async (h, confirmations) => {
  button(h.render(), '删除').props.onClick(); await flush();
  assert.equal(confirmations.length, 1);
  assert.match(confirmations[0], /删除自动化任务/);
  assert.deepEqual(h.calls.find(x => x.op === 'automation.delete').args, { task: 'task', revision: 3 });
 });
});
function flattenText(node) {
 if (node === null || node === undefined || typeof node === 'boolean') return '';
 if (typeof node === 'string' || typeof node === 'number') return String(node);
 if (Array.isArray(node)) return node.map(flattenText).join('');
 return flattenText(node.props?.children);
}
test('stale reminder displays snapshot title, old-version warning, prompt summary and confirmation details', async () => {
 const data = {
  tasks: [{ id: 'task', source: 'source', session: 'dedicated', revision: 2,
   spec: { name: 'NEW', prompt: 'new content', kind: 'interval', interval: 60, enabled: false, mode: 'remind', max_steps: 12, time_budget: 90 }, due: null, error: '' }],
  instances: [],
  actionable: [{
   id: 'rem_old', task: 'task', revision: 1, task_revision: 2, stale: true, status: 'reminder',
   session: 'dedicated', created: 100, callback: 'pending', error: '',
   snapshot: { name: 'OLD', prompt: 'old content', kind: 'interval', mode: 'remind', max_steps: 4, time_budget: 25 },
  }],
  actionable_total: 1,
  history: [],
  history_has_more: false,
  error: '',
 };
 await mounted(data, async (h, confirmations) => {
  const tree = h.render();
  const staleBadges = walk(tree, n => n.props && 'data-stale-instance' in n.props);
  assert.equal(staleBadges.length, 1);
  const promptNodes = walk(tree, n => n.props && 'data-instance-prompt' in n.props);
  assert.equal(promptNodes[0].props.children, 'old content');
  const card = walk(tree, n => n.props && n.props['data-automation-instance'] === 'rem_old')[0];
  const cardText = flattenText(card);
  assert.match(cardText, /OLD/);
  assert.match(cardText, /4 步 \/ 25 秒/);
  button(tree, '启动这次').props.onClick(); await flush();
  assert.equal(confirmations.length, 1);
  assert.match(confirmations[0], /OLD/);
  assert.match(confirmations[0], /旧版本快照/);
  assert.match(confirmations[0], /old content/);
  assert.match(confirmations[0], /4 步 \/ 25 秒/);
  assert.deepEqual(h.calls.find(x => x.op === 'automation.start').args, { instance: 'rem_old' });
 });
});
test('actionable and history sections separate pending items, support dismiss_callback, stop running, open session and history pagination', async () => {
 const opened = [];
 const data = {
  tasks: [{ id: 'task', source: 'source', session: 'dedicated', revision: 1,
   spec: { name: 'Watch', prompt: 'Inspect', kind: 'script', interval: 60, enabled: true, mode: 'auto', max_steps: 5, time_budget: 30 }, due: 200, error: '' }],
  instances: [],
  actionable: [
   { id: 'wait1', task: 'task', revision: 1, status: 'waiting_approval', session: 'sess_wait', created: 300, callback: 'pending', error: '',
     snapshot: { name: 'Watch', prompt: 'Approve me', kind: 'script', mode: 'auto', max_steps: 5, time_budget: 30 } },
   { id: 'failcb', task: 'task', revision: 1, status: 'completed', session: 'sess_cb', created: 10, callback: 'failed', error: 'cb err',
     snapshot: { name: 'Watch', prompt: 'Done', kind: 'script', mode: 'auto', max_steps: 5, time_budget: 30 } },
  ],
  actionable_total: 2,
  history: [
   { id: 'hist1', task: 'task', revision: 1, status: 'completed', session: 'dedicated', created: 250, callback: 'done', error: '',
     snapshot: { name: 'Watch', prompt: 'Past', kind: 'script', mode: 'auto', max_steps: 5, time_budget: 30 } },
  ],
  history_has_more: true,
  error: '',
 };
 await mounted(data, async (h, confirmations) => {
  const tree = h.render({ onOpenSession: sid => opened.push(sid) });
  const actionableSection = walk(tree, n => n.props && 'data-automation-actionable' in n.props)[0];
  const historySection = walk(tree, n => n.props && 'data-automation-history' in n.props)[0];
  assert.equal(walk(actionableSection, n => n.props && 'data-automation-instance' in n.props).length, 2);
  assert.equal(walk(historySection, n => n.props && 'data-automation-instance' in n.props).length, 1);

  button(tree, '前往处理').props.onClick();
  assert.deepEqual(opened, ['sess_wait']);

  button(tree, '停止这次').props.onClick(); await flush();
  assert.deepEqual(h.calls.find(x => x.op === 'automation.cancel').args, { instance: 'wait1' });

  button(tree, '忽略回调').props.onClick(); await flush();
  assert.deepEqual(h.calls.find(x => x.op === 'automation.dismiss_callback').args, { instance: 'failcb' });

  button(tree, '加载更早历史').props.onClick(); await flush();
  const pageCall = h.calls.find(x => x.op === 'automation.list');
  assert.deepEqual(pageCall.args, { history_before: 250, history_before_id: 'hist1', history_limit: 100, actionable_limit: 1 });
  assert.ok(confirmations.length >= 2);
 });
});
test('run_now button confirms and dispatches manual test run, and manual badge renders on instance', async () => {
 const data = {
  tasks: [{
   id: 'task1', source: 'source', session: 'dedicated', revision: 1,
   spec: { name: 'Digest', prompt: 'Summarize', kind: 'weekly', weekdays: [0, 1, 2, 3, 4], weekday: 0, time: '09:00', timezone: 'UTC', enabled: false, mode: 'remind', max_steps: 8, time_budget: 60 },
   effective_model: { profile: 'fast', effort: 'low' },
   target_valid: true,
   due: null, error: '',
  }],
  instances: [],
  actionable: [{
   id: 'man1', task: 'task1', revision: 1, status: 'queued', session: 'dedicated', created: 200, callback: 'pending', error: '',
   snapshot: { name: 'Digest', prompt: 'Summarize', kind: 'weekly', mode: 'remind', max_steps: 8, time_budget: 60, trigger: 'manual' },
  }],
  actionable_total: 1,
  history: [],
  history_has_more: false,
  max_concurrent: 2,
  error: '',
 };
 await mounted(data, async (h, confirmations) => {
  const tree = h.render();
  assert.equal(walk(tree, n => n.props && 'data-manual-instance' in n.props).length, 1);
  const taskCard = walk(tree, n => n.props && n.props['data-automation-task'] === 'task1')[0];
  const cardText = flattenText(taskCard);
  assert.match(cardText, /工作日 09:00/);
  assert.match(cardText, /模型 fast \(low\)/);
  button(tree, '立即试跑').props.onClick(); await flush();
  assert.equal(confirmations.length, 1);
  assert.match(confirmations[0], /不会改动原有定时计划/);
  assert.deepEqual(h.calls.find(x => x.op === 'automation.run_now').args, { task: 'task1', revision: 1 });
 });
});
test('multi-weekday picker, cron presets, model selection, preview and invalid target disabling work together', async () => {
 const catalog = {
  default_profile: 'fast',
  session_models: ['fast', 'smart'],
  models: [
   { id: 'fast', model: 'fast-1', channel: 'ch1', protocol: 'openai', efforts: [], default_effort: null },
   { id: 'smart', model: 'smart-1', channel: 'ch1', protocol: 'openai', efforts: ['low', 'high'], default_effort: 'low' },
  ],
 };
 const data = {
  tasks: [{
   id: 'broken', source: 'source', session: 'deleted_sess', revision: 2,
   spec: { name: 'Broken', prompt: 'Check', kind: 'cron', cron: '0 9 * * 1-5', timezone: 'UTC', enabled: false, mode: 'auto', max_steps: 5, time_budget: 30 },
   target_valid: false,
   target_issue: '目标已失效：专用会话已被删除，任务已自动暂停',
   due: null, error: '目标已失效：专用会话已被删除，任务已自动暂停',
  }],
  instances: [], actionable: [], actionable_total: 0, history: [], history_has_more: false, error: '',
 };
 await mounted(data, async h => {
  let tree = h.render({ catalog });
  // Broken target disables Run Now and Enable buttons and shows invalid badge
  assert.equal(walk(tree, n => n.props && 'data-target-invalid' in n.props).length, 1);
  assert.equal(button(tree, '立即试跑').props.disabled, true);
  assert.equal(button(tree, '启用').props.disabled, true);

  // Switch trigger kind to weekly, select 工作日 preset, select smart model + high effort, and save
  const selects = walk(tree, n => n.type === 'select');
  selects[0].props.onChange({ target: { value: 'weekly' } });
  tree = h.render({ catalog });
  button(tree, '工作日').props.onClick();
  tree = h.render({ catalog });
  const modelSelect = walk(tree, n => n.props && 'data-task-model-select' in n.props)[0];
  modelSelect.props.onChange({ target: { value: 'smart' } });
  tree = h.render({ catalog });
  const effortSelect = walk(tree, n => n.props && 'data-task-effort-select' in n.props)[0];
  effortSelect.props.onChange({ target: { value: 'high' } });
  tree = h.render({ catalog });

  // Wait for debounced preview call
  await new Promise(resolve => setTimeout(resolve, 200));
  tree = h.render({ catalog });
  assert.ok(h.calls.some(x => x.op === 'automation.preview'));
  const previewEl = walk(tree, n => n.props && 'data-schedule-preview' in n.props)[0];
  assert.ok(previewEl);
  assert.match(flattenText(previewEl), /预计接下来 3 次触发/);

  walk(tree, n => n.type === 'form')[0].props.onSubmit({ preventDefault() {} });
  await flush();
  const saved = h.calls.find(x => x.op === 'automation.save');
  assert.deepEqual(saved.args.spec.weekdays, [0, 1, 2, 3, 4]);
  assert.equal(saved.args.spec.weekday, 0);
  assert.equal(saved.args.spec.model_profile, 'smart');
  assert.equal(saved.args.spec.model_effort, 'high');
 });
});
test('tier-2 session policy, permission profile, notifications, result summary, observability and mark_seen', async () => {
 const data = {
  tasks: [{
   id: 't2', source: 'source', session: 'anchor', revision: 1,
   spec: {
    name: 'Monitor', prompt: 'Check health', kind: 'interval', interval: 60, enabled: true, mode: 'auto',
    max_steps: 6, time_budget: 60, session_policy: 'fresh', keep_sessions: 3, permission_profile: 'readonly',
    notify_on: 'always', notify_desktop: true, notify_webhook: 'https://example.com/hook',
   },
   target_valid: true, last_skipped_at: 180, last_skip_reason: 'overlap', missed_count: 4, last_missed_at: 190,
   due: 300, error: '',
  }],
  instances: [],
  actionable: [],
  actionable_total: 0,
  history: [{
   id: 'h_unseen', task: 't2', revision: 1, status: 'completed', session: 'fresh_s1', created: 200,
   callback: 'done', error: '', summary: '检查完成，所有服务正常。', duration_s: 3.4,
   usage: { steps: 2, reported_steps: 2, prompt_tokens: 800, completion_tokens: 200, total_tokens: 1000 },
   seen: false,
   snapshot: { name: 'Monitor', prompt: 'Check health', kind: 'interval', mode: 'auto', max_steps: 6, time_budget: 60, session_policy: 'fresh', permission_profile: 'readonly', coalesced_missed: 4 },
  }],
  history_has_more: false,
  unseen_count: 1,
  error: '',
 };
 await mounted(data, async h => {
  let tree = h.render();
  const taskCard = walk(tree, n => n.props && n.props['data-automation-task'] === 't2')[0];
  const taskText = flattenText(taskCard);
  assert.match(taskText, /每次新会话（留 3）/);
  assert.match(taskText, /只读分析/);
  assert.match(taskText, /全部通知\(桌面\+Webhook\)/);
  const obs = walk(taskCard, n => n.props && 'data-task-observability' in n.props)[0];
  assert.match(flattenText(obs), /最近忙时跳过/);
  assert.match(flattenText(obs), /累计合并错过 4 次离线周期/);

  // Result summary card, unseen badge, coalesced badge, and mark_seen actions
  assert.equal(walk(tree, n => n.props && 'data-unseen-count' in n.props).length, 1);
  assert.equal(walk(tree, n => n.props && 'data-unseen-instance' in n.props).length, 1);
  assert.equal(walk(tree, n => n.props && 'data-coalesced-missed' in n.props).length, 1);
  const summaryBox = walk(tree, n => n.props && 'data-instance-summary' in n.props)[0];
  assert.match(flattenText(summaryBox), /检查完成，所有服务正常/);
  assert.match(flattenText(summaryBox), /3\.4s/);
  assert.match(flattenText(summaryBox), /1,000 tokens/);

  button(tree, '标为已读').props.onClick(); await flush();
  assert.deepEqual(h.calls.find(x => x.op === 'automation.mark_seen').args, { instance: 'h_unseen' });

  button(tree, '全部标为已读').props.onClick(); await flush();
  const markCalls = h.calls.filter(x => x.op === 'automation.mark_seen');
  assert.deepEqual(markCalls[markCalls.length - 1].args, {});

  // Configure Tier-2 options in form and verify save payload
  walk(tree, n => n.props && 'data-session-policy-select' in n.props)[0].props.onChange({ target: { value: 'fresh' } });
  tree = h.render();
  walk(tree, n => n.props && 'data-keep-sessions-input' in n.props)[0].props.onChange({ target: { value: '3' } });
  tree = h.render();
  walk(tree, n => n.props && 'data-permission-profile-select' in n.props)[0].props.onChange({ target: { value: 'readonly' } });
  tree = h.render();
  walk(tree, n => n.props && 'data-notify-on-select' in n.props)[0].props.onChange({ target: { value: 'failed' } });
  tree = h.render();
  walk(tree, n => n.props && 'data-notify-webhook-input' in n.props)[0].props.onChange({ target: { value: 'https://example.com/alert' } });
  tree = h.render();
  walk(tree, n => n.type === 'form')[0].props.onSubmit({ preventDefault() {} }); await flush();
  const saved = h.calls.find(x => x.op === 'automation.save');
  assert.equal(saved.args.spec.session_policy, 'fresh');
  assert.equal(saved.args.spec.keep_sessions, 3);
  assert.equal(saved.args.spec.permission_profile, 'readonly');
  assert.equal(saved.args.spec.notify_on, 'failed');
  assert.equal(saved.args.spec.notify_desktop, true);
  assert.equal(saved.args.spec.notify_webhook, 'https://example.com/alert');
 });
});
test('staged delivery retry confirmation and actionable cursor load-more pagination', async () => {
 const data = {
  tasks: [{
   id: 't1', source: 'source', session: 'dedicated', revision: 1,
   spec: { name: 'Hooked', prompt: 'Check', kind: 'script', path: 'obs.py', trusted_script: true, interval: 60, enabled: true, mode: 'auto', max_steps: 5, time_budget: 30, notify_on: 'always', notify_desktop: true, notify_webhook: 'https://hook.test/ok' },
   due: 200, error: '',
  }],
  instances: [],
  actionable: [
   {
    id: 'act_2', task: 't1', revision: 1, status: 'completed', session: 'dedicated', created: 500,
    callback: 'failed', error: 'webhook: HTTP 503',
    delivery: {
     script: { status: 'done', error: '' },
     webhook: { status: 'failed', error: 'HTTP 503' },
     desktop: { status: 'done', error: '' },
    },
    snapshot: { name: 'Hooked', prompt: 'Check', kind: 'script', mode: 'auto', max_steps: 5, time_budget: 30 },
   },
   {
    id: 'act_1', task: 't1', revision: 1, status: 'reminder', session: 'dedicated', created: 500,
    callback: 'pending', error: '',
    snapshot: { name: 'Hooked', prompt: 'Older reminder', kind: 'script', mode: 'remind', max_steps: 5, time_budget: 30 },
   },
  ],
  actionable_total: 3,
  actionable_has_more: true,
  history: [],
  history_has_more: false,
  error: '',
 };
 await mounted(data, async (h, confirmations) => {
  const tree = h.render();
  const statusEl = walk(tree, n => n.props && 'data-delivery-status' in n.props)[0];
  assert.ok(statusEl);
  const statusText = flattenText(statusEl);
  assert.match(statusText, /脚本回调（已成功）/);
  assert.match(statusText, /Webhook 推送（失败）/);

  button(tree, '重试完成回调').props.onClick(); await flush();
  assert.equal(confirmations.length, 1);
  assert.match(confirmations[0], /仅重试未完成的交付渠道：Webhook 推送/);
  assert.match(confirmations[0], /已完成的渠道（脚本回调、桌面通知）不会重复执行/);
  assert.deepEqual(h.calls.find(x => x.op === 'automation.retry_callback').args, { instance: 'act_2' });

  button(tree, '加载更多待处理').props.onClick(); await flush();
  const listCall = h.calls.find(x => x.op === 'automation.list');
  assert.deepEqual(listCall.args, {
   actionable_before: 500,
   actionable_before_id: 'act_1',
   actionable_limit: 200,
   history_limit: 1,
  });
 });
});
function makeInst(id, created, status = 'reminder') {
 return {
  id, task: 't1', revision: 1, status, session: 'dedicated', created,
  callback: status === 'reminder' ? 'pending' : 'done', error: '',
  snapshot: { name: 'Burst', prompt: `Item ${id}`, kind: 'interval', mode: 'remind', max_steps: 5, time_budget: 30 },
 };
}
test('background store refresh invalidates stale actionable and history extra pages and restores load-more', async () => {
 let actionableRows = [makeInst('a5', 500), makeInst('a4', 400), makeInst('a3', 300), makeInst('a2', 200), makeInst('a1', 100)];
 let historyRows = [makeInst('h5', 500, 'completed'), makeInst('h4', 400, 'completed'), makeInst('h3', 300, 'completed'), makeInst('h2', 200, 'completed'), makeInst('h1', 100, 'completed')];
 const sliceAfter = (rows, beforeCreated, beforeId, limit) => {
  const filtered = beforeCreated === undefined
   ? rows
   : rows.filter(r => r.created < beforeCreated || (r.created === beforeCreated && r.id < beforeId));
  return { rows: filtered.slice(0, limit), hasMore: filtered.length > limit };
 };
 const makeView = () => ({
  tasks: [],
  instances: [],
  actionable: actionableRows.slice(0, 3),
  actionable_total: actionableRows.length,
  actionable_has_more: actionableRows.length > 3,
  history: historyRows.slice(0, 3),
  history_has_more: historyRows.length > 3,
  error: '',
 });
 const listHandler = args => {
  const act = sliceAfter(actionableRows, args.actionable_before, args.actionable_before_id, 3);
  const hist = sliceAfter(historyRows, args.history_before, args.history_before_id, 3);
  return {
   tasks: [], instances: [],
   actionable: act.rows, actionable_total: actionableRows.length, actionable_has_more: act.hasMore,
   history: hist.rows, history_has_more: hist.hasMore,
   error: '',
  };
 };
 const idsIn = (tree, attr) => {
  const sec = walk(tree, n => n.props && attr in n.props)[0];
  return walk(sec, n => n.props && 'data-automation-instance' in n.props).map(n => n.props['data-automation-instance']);
 };
 await mounted(makeView(), async h => {
  let tree = h.render();
  assert.deepEqual(idsIn(tree, 'data-automation-actionable'), ['a5', 'a4', 'a3']);
  assert.deepEqual(idsIn(tree, 'data-automation-history'), ['h5', 'h4', 'h3']);

  // Expand both lists completely
  button(tree, '加载更多待处理').props.onClick(); await flush();
  tree = h.render();
  button(tree, '加载更早历史').props.onClick(); await flush();
  tree = h.render();
  assert.deepEqual(idsIn(tree, 'data-automation-actionable'), ['a5', 'a4', 'a3', 'a2', 'a1']);
  assert.deepEqual(idsIn(tree, 'data-automation-history'), ['h5', 'h4', 'h3', 'h2', 'h1']);
  assert.equal(button(tree, '加载更多待处理'), undefined);
  assert.equal(button(tree, '加载更早历史'), undefined);

  // Background push inserts a6 and h6, shifting page 1 right so a3/h3 leave page 1
  actionableRows = [makeInst('a6', 600), ...actionableRows];
  historyRows = [makeInst('h6', 600, 'completed'), ...historyRows];
  h.setData(makeView());
  tree = h.render();

  // Stale page-2 caches must invalidate immediately (no gap missing a3/h3) and buttons must reappear
  assert.deepEqual(idsIn(tree, 'data-automation-actionable'), ['a6', 'a5', 'a4']);
  assert.deepEqual(idsIn(tree, 'data-automation-history'), ['h6', 'h5', 'h4']);
  assert.ok(button(tree, '加载更多待处理'));
  assert.ok(button(tree, '加载更早历史'));

  // Loading more again recovers a3/h3 and reaches all 6 records with zero skips
  button(tree, '加载更多待处理').props.onClick(); await flush();
  tree = h.render();
  button(tree, '加载更早历史').props.onClick(); await flush();
  tree = h.render();
  assert.deepEqual(idsIn(tree, 'data-automation-actionable'), ['a6', 'a5', 'a4', 'a3', 'a2', 'a1']);
  assert.deepEqual(idsIn(tree, 'data-automation-history'), ['h6', 'h5', 'h4', 'h3', 'h2', 'h1']);
  assert.equal(button(tree, '加载更多待处理'), undefined);
  assert.equal(button(tree, '加载更早历史'), undefined);
 }, { listHandler });
});
test('stale in-flight pagination response is discarded after background refresh', async () => {
 let resolvePending = null;
 const page1 = {
  tasks: [], instances: [],
  actionable: [makeInst('a5', 500), makeInst('a4', 400), makeInst('a3', 300)],
  actionable_total: 5, actionable_has_more: true,
  history: [], history_has_more: false, error: '',
 };
 const page1AfterPush = {
  tasks: [], instances: [],
  actionable: [makeInst('a6', 600), makeInst('a5', 500), makeInst('a4', 400)],
  actionable_total: 6, actionable_has_more: true,
  history: [], history_has_more: false, error: '',
 };
 const listHandler = () => new Promise(resolve => { resolvePending = resolve; });
 await mounted(page1, async h => {
  let tree = h.render();
  button(tree, '加载更多待处理').props.onClick();
  assert.equal(typeof resolvePending, 'function');

  // Background refresh lands while the older page-2 request is still in flight
  h.setData(page1AfterPush);
  tree = h.render();

  // Now the stale page-2 response resolves; it must NOT overwrite state or hide the load-more button
  resolvePending({
   tasks: [], instances: [],
   actionable: [makeInst('a2', 200), makeInst('a1', 100)],
   actionable_total: 5, actionable_has_more: false,
   history: [], history_has_more: false, error: '',
  });
  await flush();
  tree = h.render();

  const sec = walk(tree, n => n.props && 'data-automation-actionable' in n.props)[0];
  const ids = walk(sec, n => n.props && 'data-automation-instance' in n.props).map(n => n.props['data-automation-instance']);
  assert.deepEqual(ids, ['a6', 'a5', 'a4']);
  const loadMoreBtn = button(tree, '加载更多待处理');
  assert.ok(loadMoreBtn);
  assert.equal(loadMoreBtn.props.disabled, false);
 }, { listHandler });
});

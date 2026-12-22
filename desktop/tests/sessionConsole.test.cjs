const { test } = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');
const fs = require('node:fs');
const Module = require('node:module');
const path = require('node:path');

function loadTs(relPath, cache = new Map()) {
 const filename = path.resolve(__dirname, relPath);
 if (cache.has(filename)) return cache.get(filename).exports;
 const mod = new Module(filename, module);
 mod.paths = Module._nodeModulePaths(path.dirname(filename));
 const original = mod.require.bind(mod);
 mod.require = id => {
  if (id.startsWith('.')) {
   const target = path.resolve(path.dirname(filename), id.endsWith('.ts') ? id : `${id}.ts`);
   if (fs.existsSync(target)) return loadTs(target, cache);
  }
  return original(id);
 };
 cache.set(filename, mod);
 mod._compile(ts.transpileModule(fs.readFileSync(filename, 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS },
 }).outputText, filename);
 return mod.exports;
}

const { sessionStatusSummary, sessionArtifacts } = loadTs('../src/components/sessions/sessionConsoleModel.ts');

function baseSnapshot(overrides = {}) {
 return {
  session: { id: 's1', workspace: 'C:/projects/NOVA', created_at: '2026-11-13T10:00:00Z', status: 'completed', approval_mode: 'trusted' },
  messages: [],
  calls: [],
  runs: [],
  busy: false,
  live: null,
  question: null,
  approval: null,
  queued_count: 0,
  recovery: null,
  subagents: { mode: 'auto', selection: null, children: [] },
  ...overrides,
 };
}

test('sessionStatusSummary prioritizes disconnected, approval, question, subagent pending, busy, failure, and recovery', () => {
 assert.equal(sessionStatusSummary(baseSnapshot(), true).label, '本地引擎未连接');
 assert.equal(sessionStatusSummary(baseSnapshot(), true).tone, 'danger');

 const withApproval = baseSnapshot({ approval: { id: 'a1', call_id: 'c1', tool_name: 'shell', summary: 'rm' } });
 assert.equal(sessionStatusSummary(withApproval, false).label, '等待操作授权');
 assert.equal(sessionStatusSummary(withApproval, false).tone, 'attention');

 const withQuestion = baseSnapshot({ question: { id: 'q1', prompt: '确认方案？' } });
 assert.equal(sessionStatusSummary(withQuestion, false).label, '等待你的回答');

 const withSubagentPending = baseSnapshot({
  subagents: {
   mode: 'auto',
   selection: null,
   children: [{ id: 'sub1', title: '前端检查', status: 'waiting_approval', active: true, approval: { id: 'sa1' }, questions: [] }],
  },
 });
 const subSummary = sessionStatusSummary(withSubagentPending, false);
 assert.equal(subSummary.subagentPending, 1);
 assert.equal(subSummary.label, '子代理待处理 1');

 const busySnap = baseSnapshot({ busy: true, live: { label: '正在编译', text: 'tsc --noEmit' } });
 const busySummary = sessionStatusSummary(busySnap, false);
 assert.equal(busySummary.spinning, true);
 assert.equal(busySummary.label, '正在编译');
 assert.equal(busySummary.detail, 'tsc --noEmit');

 const failedSnap = baseSnapshot({
  session: { id: 's1', workspace: 'C:/projects/NOVA', created_at: '2026-11-13T10:00:00Z', status: 'failed' },
  runs: [{ id: 'r1', status: 'failed', end_reason: JSON.stringify({ type: 'model_error', category: 'rate_limit' }) }],
 });
 const failedSummary = sessionStatusSummary(failedSnap, false);
 assert.equal(failedSummary.tone, 'danger');
 assert.equal(failedSummary.canContinueFailed, true);
 assert.match(failedSummary.detail, /供应商限流/);
});

test('sessionArtifacts extracts deliverable and evidence artifacts from settled report_task calls', () => {
 const snap = baseSnapshot({
  calls: [
   {
    id: 'c1',
    tool_name: 'report_task',
    state: 'succeeded',
    result_json: JSON.stringify({
     artifacts: [
      { path: 'docs/IA_DESIGN.md', title: '架构方案', role: 'deliverable' },
      { path: 'logs/build.txt', role: 'evidence' },
     ],
    }),
   },
  ],
 });
 const items = sessionArtifacts(snap);
 assert.equal(items.length, 2);
 assert.equal(items[0].title, '架构方案');
 assert.equal(items[0].role, 'deliverable');
 assert.equal(items[1].role, 'evidence');
});

const { sessionWorkflow } = loadTs('../src/components/sessions/sessionWorkflow.ts');
test('handoff offers continue only for safely settled unfinished runs', () => {
 for (const status of ['failed', 'cancelled', 'interrupted']) {
  const snap = baseSnapshot({ runs: [{ id: 'r1', status }] });
  assert.equal(sessionWorkflow(snap).canContinue, true, status);
  for (const override of [{busy:true}, {question:{id:'q'}}, {approval:{id:'a'}}, {queued_count:2}]) {
   assert.equal(sessionWorkflow({...snap, ...override}).canContinue, false);
  }
  assert.equal(sessionWorkflow(snap, true).visible, false);
  assert.equal(sessionWorkflow(snap, true).canContinue, false);
 }
 assert.equal(sessionWorkflow(baseSnapshot({runs:[{id:'r1',status:'completed'}]})).canContinue, false);
 assert.equal(sessionWorkflow(null).visible, false);
});
test('unknown operations and review runs block both continue and queue resume', () => {
 for (const extra of [
  {runs:[{id:'r1',status:'needs_review'}]},
  {recovery:{unknown_calls:{count:1,items:[{tool_name:'shell'}]}}},
  {recovery:{unknown_calls:{count:0,items:[]},latest_run:{status:'needs_review'}}},
 ]) {
  const snap = baseSnapshot({runs:[{id:'r1',status:'failed'}],...extra});
  for (const queued_count of [0, 2]) {
   const flow = sessionWorkflow({...snap,queued_count});
   assert.equal(flow.review, true);
   assert.equal(flow.visible, true);
   assert.equal(flow.canContinue, false);
   assert.equal(flow.canResumeQueue, false);
  }
 }
});
test('queue resume is explicit and mutually exclusive with continue', () => {
 const snap = baseSnapshot({runs:[{id:'r1',status:'failed'}],queued_count:2});
 assert.equal(sessionWorkflow(snap).canResumeQueue, true);
 assert.equal(sessionWorkflow(snap).canContinue, false);
 assert.equal(sessionWorkflow({...snap,busy:true}).canResumeQueue, false);
 assert.equal(sessionWorkflow(snap,true).canResumeQueue, false);
});
test('normal completion stays quiet while deliverables remain available in the inspector', () => {
 const call = (id, run_id, role) => ({id,run_id,tool_name:'report_task',state:'succeeded',result_json:JSON.stringify({artifacts:[{path:id+'.md',role}]})});
 const snap = baseSnapshot({runs:[{id:'old',status:'completed'},{id:'new',status:'completed'}],calls:[call('old-file','old','deliverable'),call('new-file','new','deliverable'),call('proof','new','evidence')]});
 assert.deepEqual(sessionWorkflow(snap).artifacts.map(a=>a.path), ['new-file.md']);
 assert.equal(sessionWorkflow(snap).visible, false);
 assert.equal(sessionWorkflow({...snap,calls:[]}).visible, false);
 assert.equal(sessionWorkflow({...snap,busy:true}).visible, false);
 assert.equal(sessionStatusSummary(snap).label, '已完成');
 assert.deepEqual(sessionArtifacts(snap).map(a=>a.path), ['old-file.md','new-file.md','proof.md']);
});
test('completed runs still surface actionable exceptions without showing a routine completion card', () => {
 const snap = baseSnapshot({runs:[{id:'r1',status:'completed'}]});
 for (const extra of [
  {queued_count:2},
  {error:'engine failure'},
  {recovery:{unknown_calls:{count:1,items:[{tool_name:'shell'}]}}},
 ]) {
  const state = {...snap,...extra};
  assert.equal(sessionWorkflow(state).visible, true);
  for (const block of [{busy:true},{question:{id:'q'}},{approval:{id:'a'}},{subagents:{children:[{active:true,questions:[{id:'q'}]}]}}]) {
   assert.equal(sessionWorkflow({...state,...block}).visible, false);
  }
  assert.equal(sessionWorkflow(state,true).visible, false);
 }
 for (const status of ['failed','cancelled','interrupted']) {
  assert.equal(sessionWorkflow({...snap,runs:[{id:'r1',status}]}).visible, true);
 }
});

const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');

function loadTsx(filename, cache = new Map()) {
 const resolved = path.resolve(filename);
 if (cache.has(resolved)) return cache.get(resolved).exports;
 const mod = new Module(resolved, module);
 mod.paths = Module._nodeModulePaths(path.dirname(resolved));
 const original = mod.require.bind(mod);
 mod.require = id => {
  if (id === '../../api' || id === '../api' || id === './api') {
   return { api: async () => ({}), pickDirectory: async () => null, textOf: v => (typeof v === 'string' ? v : '') };
  }
  if (id === '../../bridge' || id === '../bridge') {
   return { getBridgeClient: () => ({ call: async () => ({}) }) };
  }
  if (id === '../timeline/Artifacts' || id === './Artifacts') return { useArtifactSelection: () => () => {} };
  if (id === './ModelChip') return { ModelChip: () => null };
  if (id === '../projects/ProjectCodeGraph' || id === './ProjectCodeGraph') return { ProjectCodeGraph: () => null };
  if (id === '../projects/ProjectPanel' || id === './ProjectPanel') return { ProjectPanel: () => null };
  if (id === './RecoveryPanel') return { RecoveryPanel: () => null };
  if (id === './SessionUsage') return { SessionUsage: () => null };
  if (id === './Subagents') return { Subagents: () => null };
  if (id.startsWith('.')) {
   const base = path.resolve(path.dirname(resolved), id);
   if (fs.existsSync(base + '.tsx')) return loadTsx(base + '.tsx', cache);
   if (fs.existsSync(base + '.ts')) return loadTsx(base + '.ts', cache);
   if (fs.existsSync(path.join(base, 'index.ts'))) return loadTsx(path.join(base, 'index.ts'), cache);
   if (fs.existsSync(path.join(base, 'index.tsx'))) return loadTsx(path.join(base, 'index.tsx'), cache);
  }
  return original(id);
 };
 cache.set(resolved, mod);
 mod._compile(ts.transpileModule(fs.readFileSync(resolved, 'utf8'), {
  compilerOptions: {
   module: ts.ModuleKind.CommonJS,
   target: ts.ScriptTarget.ES2022,
   jsx: ts.JsxEmit.ReactJSX,
  },
 }).outputText, resolved);
 return mod.exports;
}

const {
 createSessionActionLock,
 setSessionActionError,
 clearSessionActionError,
 selectVisibleAppError,
 sessionActionKey,
} = loadTs('../src/navigationModel.ts');

test('6B P2-1: late action errors stay attributed to initiating session without bleeding into or overwriting other sessions', () => {
 let errors = {};

 // Session A starts stop/continue/resume/approval action, user switches to B, A fails late.
 errors = setSessionActionError(errors, 'A', '没有正在执行的任务');

 // Active session B sees no error from A.
 assert.equal(selectVisibleAppError({ selected: 'B', sessionErrors: errors, globalError: '' }), null);

 // If B has its own error, another late failure from A never overwrites B.
 errors = setSessionActionError(errors, 'B', '会话 B 自身失败');
 errors = setSessionActionError(errors, 'A', '会话 A 再次失败');
 assert.deepEqual(selectVisibleAppError({ selected: 'B', sessionErrors: errors, globalError: '' }), {
  scope: 'session',
  sessionKey: 'B',
  message: '会话 B 自身失败',
 });

 // Switching back to A still surfaces A's error so the user can inspect and retry.
 assert.deepEqual(selectVisibleAppError({ selected: 'A', sessionErrors: errors, globalError: '' }), {
  scope: 'session',
  sessionKey: 'A',
  message: '会话 A 再次失败',
 });

 // Retrying or deleting A clears only A's error, leaving B intact.
 errors = clearSessionActionError(errors, 'A');
 assert.equal(selectVisibleAppError({ selected: 'A', sessionErrors: errors, globalError: '' }), null);
 assert.deepEqual(selectVisibleAppError({ selected: 'B', sessionErrors: errors, globalError: '' }), {
  scope: 'session',
  sessionKey: 'B',
  message: '会话 B 自身失败',
 });

 // Truly global boot errors still surface when active session has no local error.
 assert.deepEqual(selectVisibleAppError({ selected: 'A', sessionErrors: errors, globalError: 'sessions.list failed' }), {
  scope: 'global',
  sessionKey: '',
  message: 'sessions.list failed',
 });
});

test('6B P2-2: per-session action lock prevents same-session re-entrancy, allows cross-session control, and transfers __new__ to created session', () => {
 const snapshots = [];
 const lock = createSessionActionLock(keys => snapshots.push([...keys].sort()));

 // Session A starts an in-flight stop; same-session double click is blocked.
 const lockA = lock.begin('A');
 assert.ok(lockA);
 assert.equal(lock.isPending('A'), true);
 assert.equal(lock.begin('A'), null);

 // Switching to session B: B is not locked by A and can execute independently.
 assert.equal(lock.isPending('B'), false);
 const lockB = lock.begin('B');
 assert.ok(lockB);
 assert.equal(lock.isPending('B'), true);
 assert.equal(lock.begin('B'), null);

 // Releasing A keeps B locked; double release is idempotent.
 lockA.release();
 lockA.release();
 assert.equal(lock.isPending('A'), false);
 assert.equal(lock.isPending('B'), true);
 lockB.release();
 assert.equal(lock.isPending('B'), false);

 // New-session send locks __new__, then atomically transfers lock to created session A1.
 const lockNew = lock.begin('');
 assert.ok(lockNew);
 assert.equal(lock.isPending(''), true);
 assert.equal(lockNew.currentKey(), sessionActionKey(''));
 assert.equal(lock.begin(''), null);

 lockNew.transfer('A1');
 assert.equal(lock.isPending(''), false);
 assert.equal(lock.isPending('A1'), true);
 assert.equal(lock.begin('A1'), null);

 // After transfer, __new__ can start another new draft while A1 stays locked until its send settles.
 const lockNew2 = lock.begin('');
 assert.ok(lockNew2);
 assert.equal(lock.isPending(''), true);

 lockNew.release();
 assert.equal(lock.isPending('A1'), false);
 assert.equal(lock.isPending(''), true);
 lockNew2.release();
 assert.equal(lock.isPending(''), false);
 assert.deepEqual(snapshots.at(-1), []);
});

test('6B P2-2: SessionConsole and SessionHandoff disable continue, resume-queue, and approval controls in lockstep when pending', () => {
 const { SessionConsole } = loadTsx(path.resolve(__dirname, '../src/components/sessions/SessionConsole.tsx'));
 const { SessionHandoff } = loadTsx(path.resolve(__dirname, '../src/components/sessions/SessionHandoff.tsx'));

 const consoleProps = (snapshot, extra = {}) => ({
  snapshot,
  width: 320,
  overlay: false,
  close: () => {},
  tab: 'overview',
  onTabChange: () => {},
  disconnected: false,
  catalog: null,
  model: 'main',
  effort: '',
  modelLocked: false,
  onChangeModel: () => {},
  onChangeEffort: () => {},
  onSelectApprovalMode: () => {},
  onContinue: () => {},
  onResumeQueue: () => {},
  refresh: async () => {},
  ...extra,
 });

 const buttonTagFor = (html, textPattern) => {
  const buttons = [...html.matchAll(/<button\b([^>]*)>([\s\S]*?)<\/button>/g)];
  const hit = buttons.find(([, , inner]) => textPattern.test(inner));
  assert.ok(hit, `expected button matching ${textPattern}`);
  return hit[1];
 };
 const isDisabledAttr = attrs => /\sdisabled(?:=""|\b)(?!:)/.test(attrs);

 // 1) Unfinished run (canContinue): enabled when pending=false, disabled in both entries when pending=true.
 const continueSnap = baseSnapshot({ runs: [{ id: 'r1', status: 'cancelled' }], queued_count: 0 });
 const consoleContinueReady = renderToStaticMarkup(React.createElement(SessionConsole, consoleProps(continueSnap, { pending: false })));
 const handoffContinueReady = renderToStaticMarkup(React.createElement(SessionHandoff, {
  snapshot: continueSnap, disconnected: false, pending: false,
  onContinue: () => {}, onResumeQueue: () => {}, onReview: () => {}, onArtifacts: () => {}, onFollowUp: () => {},
 }));
 assert.equal(isDisabledAttr(buttonTagFor(consoleContinueReady, /继续未完步骤/)), false);
 assert.equal(isDisabledAttr(buttonTagFor(handoffContinueReady, /继续未完任务/)), false);

 const consoleContinueLocked = renderToStaticMarkup(React.createElement(SessionConsole, consoleProps(continueSnap, { pending: true })));
 const handoffContinueLocked = renderToStaticMarkup(React.createElement(SessionHandoff, {
  snapshot: continueSnap, disconnected: false, pending: true,
  onContinue: () => {}, onResumeQueue: () => {}, onReview: () => {}, onArtifacts: () => {}, onFollowUp: () => {},
 }));
 assert.equal(isDisabledAttr(buttonTagFor(consoleContinueLocked, /继续未完步骤/)), true);
 assert.equal(isDisabledAttr(buttonTagFor(handoffContinueLocked, /继续未完任务/)), true);

 // 2) Queued tasks (canResumeQueue): enabled when pending=false, disabled in both entries when pending=true.
 const queueSnap = baseSnapshot({ runs: [{ id: 'r1', status: 'cancelled' }], queued_count: 2 });
 const consoleQueueReady = renderToStaticMarkup(React.createElement(SessionConsole, consoleProps(queueSnap, { pending: false })));
 const handoffQueueReady = renderToStaticMarkup(React.createElement(SessionHandoff, {
  snapshot: queueSnap, disconnected: false, pending: false,
  onContinue: () => {}, onResumeQueue: () => {}, onReview: () => {}, onArtifacts: () => {}, onFollowUp: () => {},
 }));
 assert.equal(isDisabledAttr(buttonTagFor(consoleQueueReady, /运行排队任务 \(2\)/)), false);
 assert.equal(isDisabledAttr(buttonTagFor(handoffQueueReady, /运行排队任务 \(2\)/)), false);

 const consoleQueueLocked = renderToStaticMarkup(React.createElement(SessionConsole, consoleProps(queueSnap, { pending: true })));
 const handoffQueueLocked = renderToStaticMarkup(React.createElement(SessionHandoff, {
  snapshot: queueSnap, disconnected: false, pending: true,
  onContinue: () => {}, onResumeQueue: () => {}, onReview: () => {}, onArtifacts: () => {}, onFollowUp: () => {},
 }));
 assert.equal(isDisabledAttr(buttonTagFor(consoleQueueLocked, /运行排队任务 \(2\)/)), true);
 assert.equal(isDisabledAttr(buttonTagFor(handoffQueueLocked, /运行排队任务 \(2\)/)), true);

 // 3) Approval mode radios in config tab also respect pending lock.
 const configReady = renderToStaticMarkup(React.createElement(SessionConsole, consoleProps(continueSnap, { tab: 'config', pending: false })));
 const configLocked = renderToStaticMarkup(React.createElement(SessionConsole, consoleProps(continueSnap, { tab: 'config', pending: true })));
 assert.equal(isDisabledAttr(buttonTagFor(configReady, /护栏放权/)), false);
 assert.equal(isDisabledAttr(buttonTagFor(configReady, /完全放权/)), false);
 assert.equal(isDisabledAttr(buttonTagFor(configLocked, /护栏放权/)), true);
 assert.equal(isDisabledAttr(buttonTagFor(configLocked, /完全放权/)), true);
});

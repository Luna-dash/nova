const { test } = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');
const fs = require('node:fs');
const Module = require('node:module');
const path = require('node:path');
function harness() {
 const values = []; let cursor = 0; let effects = []; let childStart = 0;
 const filename = path.resolve(__dirname, '../src/components/sessions/Subagents.tsx');
 const mod = new Module(filename, module);
 mod.paths = Module._nodeModulePaths(path.dirname(filename));
 const original = mod.require.bind(mod);
 mod.require = id => id === 'react' ? { useState(initial) {
  const index = cursor++;
  if (!(index in values)) values[index] = typeof initial === 'function' ? initial() : initial;
  return [values[index], value => { values[index] = typeof value === 'function' ? value(values[index]) : value; }];
 }, useRef(initial) { const index = cursor++; return values[index] ??= { current: initial }; },
 useEffect(effect) { effects.push(effect); } } : original(id);
 mod._compile(ts.transpileModule(fs.readFileSync(filename, 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
 }).outputText, filename);
 return { render(props) { cursor = 0; effects = []; let root = mod.exports.Subagents(props); effects.forEach(effect => effect()); cursor = 0; effects = []; root = mod.exports.Subagents(props); childStart = cursor; return root; },
  child(element) { cursor = childStart; return element.type(element.props); } };
}
function walk(node, predicate) {
 if (node == null || typeof node !== 'object') return [];
 if (Array.isArray(node)) return node.flatMap(child => walk(child, predicate));
 return [...(predicate(node) ? [node] : []), ...walk(node.props?.children, predicate)];
}
function props() {
 return { state: { mode: 'off', selection: null, children: [] },
  catalog: { models: [{ id: 'main', model: 'test-model' }] }, locked: false,
  disconnected: false, onMode: async () => {}, onSelect: async () => {}, onMessage: async () => {}, onAnswer: async () => {}, onStop: async () => {}, onFollowUp: () => {} };
}
const flush = () => new Promise(resolve => setImmediate(resolve));
test('selection defaults off, chooses profile and locks during task or disconnect', async () => {
 const h = harness(); const p = props(); const selected = [];
 p.onSelect = async value => selected.push(value);
 let tree = h.render(p);
 let select = walk(tree, n => n.type === 'select')[0];
 assert.equal(select.props.value, '');
 await select.props.onChange({ target: { value: 'main' } }); await flush();
 assert.deepEqual(selected, ['main']);
 for (const flags of [{ locked: true }, { disconnected: true }]) {
  tree = h.render({ ...p, ...flags });
  assert.equal(walk(tree, n => n.type === 'select')[0].props.disabled, true);
 }
});
test('mode switch preserves model, serializes settings and reports failure', async () => {
 const h = harness(); const p = props();
 let tree = h.render(p);
 let mode = walk(tree, n => n.type === 'select' && n.props['aria-label'] === '委派模式')[0];
 assert.equal(mode.props.value, 'off');
 assert.equal(walk(mode, n => n.type === 'option' && n.props.value === 'auto')[0].props.disabled, undefined);
 p.state.selection = { profile: 'main', model: 'test-model' };
 p.state.mode = 'auto';
 let finish; const calls = [];
 p.onMode = value => { calls.push(value); return new Promise(resolve => { finish = resolve; }); };
 tree = h.render(p);
 mode = walk(tree, n => n.type === 'select' && n.props['aria-label'] === '委派模式')[0];
 assert.deepEqual(walk(mode, n => n.type === 'option').map(o => o.props.value), ['auto', 'off']);
 mode.props.onChange({ target: { value: 'off' } });
 mode.props.onChange({ target: { value: 'auto' } });
 assert.deepEqual(calls, ['off']);
 tree = h.render(p);
 assert.ok(walk(tree, n => n.type === 'select').every(n => n.props.disabled));
 finish(); await flush();
 assert.equal(p.state.selection.profile, 'main');
 p.onMode = async () => { throw new Error('mode unavailable'); };
 tree = h.render(p);
 mode = walk(tree, n => n.type === 'select' && n.props['aria-label'] === '委派模式')[0];
 mode.props.onChange({ target: { value: 'off' } }); await flush();
 tree = h.render(p);
 assert.ok(JSON.stringify(walk(tree, n => n.props?.role === 'alert')).includes('mode unavailable'));
 for (const flags of [{ locked: true }, { disconnected: true }]) {
  tree = h.render({ ...p, ...flags });
  assert.ok(walk(tree, n => n.type === 'select').every(n => n.props.disabled));
 }
});
test('historical reports are rendered as unverified text without live actions', () => {
 const h = harness(); const p = props();
 p.state.children = [{ id: 'old', task: 'inspect', status: 'completed', active: false,
  report: '<script>untrusted</script>' }];
 const tree = h.render(p);
 assert.equal(walk(tree, n => typeof n.type === 'function').length, 0);
 assert.equal(walk(tree, n => n.type === 'pre')[0].props.children, '<script>untrusted</script>');
 assert.equal(walk(tree, n => n.props?.dangerouslySetInnerHTML).length, 0);
});
test('historical report is quoted for manual follow-up without sending or starting a task', () => {
 const h = harness(); const p = props(); const drafts = [];
 p.onFollowUp = text => drafts.push(text);
 p.onMessage = () => assert.fail('historical follow-up must not message a worker');
 p.state.children = [{ id: 'old', task: 'inspect', status: 'completed', active: false, report: 'untrusted report' }];
 let tree = h.render(p);
 const button = t => walk(t, n => n.type === 'button' && n.props.children === '引用报告到输入框')[0];
 button(tree).props.onClick();
 assert.equal(drafts.length, 1);
 assert.match(drafts[0], /未经验证/); assert.match(drafts[0], /inspect/); assert.match(drafts[0], /untrusted report/);
 p.disconnected = true; tree = h.render(p); assert.equal(button(tree).props.disabled, true);
 p.state.children[0].active = true; tree = h.render(p); assert.equal(button(tree), undefined);
});
test('failed send preserves dedup key; successful send clears input and shows queued receipt', async () => {
 const h = harness(); const p = props(); const sends = []; let fail = true; let stopped = 0;
 p.onMessage = async (...args) => { sends.push(args); if (fail) throw Error('offline'); };
 p.onStop = async () => { stopped++; };
 p.state.children = [{ id: 'live', task: 'inspect', status: 'running', active: true, report: null }];
 const render = () => h.child(walk(h.render(p), n => typeof n.type === 'function')[0]);
 const input = t => walk(t, n => n.type === 'input')[0];
 const button = (t, label) => walk(t, n => n.type === 'button' && n.props.children === label)[0];
 let tree = render(); input(tree).props.onChange({ target: { value: 'check file' } });
 tree = render(); button(tree, '发消息').props.onClick(); await flush();
 tree = render(); assert.equal(input(tree).props.value, 'check file');
 assert.equal(walk(tree, n => n.props?.role === 'status').length, 0);
 fail = false; button(tree, '发消息').props.onClick(); await flush();
 tree = render(); assert.equal(sends.length, 2); assert.equal(sends[0][2], sends[1][2]);
 assert.equal(input(tree).props.value, '');
 assert.match(walk(tree, n => n.props?.role === 'status')[0].props.children, /已排队/);
 button(tree, '停止子任务').props.onClick(); await flush(); assert.equal(stopped, 1);
 p.disconnected = true; tree = render();
 assert.equal(input(tree).props.disabled, true); assert.equal(button(tree, '停止子任务').props.disabled, true);
});


test('child question candidate is submitted by id and retries with the same key', async () => {
 let answers = []; let fail = true;
 const p = props(); p.onAnswer = async (...args) => { answers.push(args); if (fail) throw Error('answer failed'); };
 p.state.children = [{ id: 'd1', task: 'inspect', status: 'waiting_user', active: true, report: null,
  questions: [{ id: 'q1', envelope_id: 'env1', text: 'Which target?', options: [{ id: '1', label: 'Alpha' }, { id: '2', label: 'Beta' }] }] }];
 const h = harness();
 const render = () => { const root = h.render(p); const answer = walk(root, n => typeof n.type === 'function' && n.props.answer)[0]; return [root, answer ? h.child(answer) : null]; };
 const option = (t, label) => walk(t, n => n.type === 'button' && n.props.children === label)[0];
 let tree = render();
 option(tree, 'Beta').props.onClick(); await flush(); tree = render();
 assert.deepEqual(answers[0].slice(0, 3), ['d1', 'env1', { optionId: '2' }]);
 assert.match(walk(tree, n => n.props?.role === 'alert')[0].props.children, /answer failed/);
 fail = false; option(tree, 'Beta').props.onClick(); await flush(); tree = render();
 assert.equal(answers[0][3], answers[1][3]);
 p.disconnected = true; tree = render(); assert.equal(option(tree, 'Beta').props.disabled, true);
 p.state.children[0].active = false; tree = render(); assert.equal(option(tree, 'Beta'), undefined);
});
test('child question routes exact envelope, retains answer on failure and disables stale controls', async () => {
 let answers = []; let fail = true;
 const p = props(); p.onAnswer = async (...args) => { answers.push(args); if (fail) throw Error('answer failed'); };
 p.state.children = [{ id: 'd1', task: 'inspect', status: 'waiting_user', active: true, report: null, questions: [{ id: 'q1', envelope_id: 'env1', text: 'Which file?', options: [] }] }];
 const h = harness();
 const render = () => {
  const root = h.render(p);
  const answer = walk(root, n => typeof n.type === 'function' && n.props.answer)[0];
  return [root, answer ? h.child(answer) : null];
 };
 let tree = render();
 assert.equal(tree[0].props.open, true);
 const answerInput = t => walk(t, n => n.type === 'input' && n.props['aria-label'] === '回答子代理问题')[0];
 const button = (t, label) => walk(t, n => n.type === 'button' && n.props.children === label)[0];
 assert.equal(answerInput(tree).props.maxLength, 16000);
 answerInput(tree).props.onChange({ target: { value: 'README' } }); tree = render();
 button(tree, '回答此问题').props.onClick(); await flush(); tree = render();
 assert.deepEqual(answers[0].slice(0, 3), ['d1', 'env1', { text: 'README' }]);
 assert.equal(answerInput(tree).props.value, 'README');
 assert.match(walk(tree, n => n.props?.role === 'alert')[0].props.children, /answer failed/);
 fail = false; button(tree, '回答此问题').props.onClick(); await flush(); tree = render();
 assert.equal(answers[0][3], answers[1][3]); assert.equal(answerInput(tree).props.value, '');
 p.disconnected = true; tree = render(); assert.equal(answerInput(tree).props.disabled, true);
 p.state.children[0].active = false; tree = render(); assert.equal(answerInput(tree), undefined);
});


test('32 children retain active count, question and queued stop controls beyond 20 rows', async () => {
 const h = harness(), answers = [], stopped = [];
 const p = props();
 p.state.children = Array.from({ length: 32 }, (_, i) => ({
  id: 'child-' + i, task: 'inspect ' + i, status: i < 30 ? 'completed' : 'queued',
  active: i >= 30, questions: [], report: i < 30 ? 'done' : null,
 }));
 p.state.children[31].status = 'waiting';
 p.state.children[31].questions = [{ id: 'q31', envelope_id: 'env31', text: 'Which target?', options: [] }];
 p.onAnswer = async (...args) => answers.push(args);
 p.onStop = async id => stopped.push(id);
 const answer = () => h.child(walk(h.render(p), n => typeof n.type === 'function' && n.props.answer)[0]);
 let root = h.render(p);
 assert.match(JSON.stringify(root), /2 个进行中/); assert.equal(root.props.open, true);
 let tree = answer();
 walk(tree, n => n.type === 'input')[0].props.onChange({ target: { value: 'target B' } });
 tree = answer();
 walk(tree, n => n.type === 'button' && n.props.children === '回答此问题')[0].props.onClick();
 await flush();
 assert.deepEqual(answers[0].slice(0, 3), ['child-31', 'env31', { text: 'target B' }]);
 const message = walk(h.render(p), n => typeof n.type === 'function' && n.props.stop)[0];
 tree = h.child(message);
 walk(tree, n => n.type === 'button' && n.props.children === '停止子任务')[0].props.onClick();
 await flush(); assert.equal(stopped[0], 'child-30');
 p.state.children[31].active = false; p.state.children[31].questions = []; p.state.children[31].status = 'completed';
 root = h.render(p); assert.match(JSON.stringify(root), /1 个进行中/);
 assert.equal(walk(root, n => typeof n.type === 'function' && n.props.answer).length, 0);
});


test('pending operations isolate children and allow stop while answer waits; duplicate handlers submit once', async () => {
 const h = harness(), p = props(), answers = [], stops = [], messages = [];
 let finishAnswer, finishStop;
 p.state.children = [0, 1].map(i => ({ id: `child-${i}`, task: `Task ${i}`, status: 'waiting_user', active: true,
  questions: [{ envelope_id: `env${i}`, text: 'Question', options: [] }] }));
 p.onAnswer = async (...args) => { answers.push(args); await new Promise(resolve => { finishAnswer = resolve; }); };
 p.onStop = async id => { stops.push(id); await new Promise(resolve => { finishStop = resolve; }); };
 p.onMessage = async (...args) => { messages.push(args); };
 let root = h.render(p);
 const answerElements = t => walk(t, n => typeof n.type === 'function' && n.props.answer);
 const actionElements = t => walk(t, n => typeof n.type === 'function' && n.props.send);
 const submit = answerElements(root)[0].props.answer;
 const first = submit({ text: 'A' }, 'key');
 assert.equal(await submit({ text: 'A' }, 'key'), false);
 assert.equal(answers.length, 1);
 root = h.render(p);
 assert.equal(answerElements(root)[0].props.disabled, true);
 assert.equal(answerElements(root)[1].props.disabled, false);
 assert.equal(actionElements(root)[0].props.stopping, false);
 assert.equal(actionElements(root)[1].props.stopping, false);
 const stop = actionElements(root)[0].props.stop;
 stop(); stop(); assert.deepEqual(stops, ['child-0']);
 assert.equal(await actionElements(root)[1].props.send('B', 'msg'), true);
 assert.deepEqual(messages, [['child-1', 'B', 'msg']]);
 finishAnswer(); assert.equal(await first, true);
 root = h.render(p);
 assert.equal(answerElements(root)[0].props.disabled, false);
 assert.equal(actionElements(root)[0].props.stopping, true);
 finishStop(); await flush();
 assert.equal(actionElements(h.render(p))[0].props.stopping, false);
});

test('panel retains expansion after final answer, respects manual close and opens for a new question', () => {
 const h = harness(), p = props();
 const child = { id: 'c', task: 'inspect', active: true, questions: [{ envelope_id: 'q1', text: 'Q', options: [] }] };
 p.state.children = [child];
 assert.equal(h.render(p).props.open, true);
 child.questions = [];
 let root = h.render(p); assert.equal(root.props.open, true);
 root.props.onToggle({ currentTarget: { open: false } });
 assert.equal(h.render(p).props.open, false);
 child.questions = [{ envelope_id: 'q2', text: 'New Q', options: [] }];
 root = h.render(p); assert.equal(root.props.open, true);
 root.props.onToggle({ currentTarget: { open: false } });
 assert.equal(h.render(p).props.open, false);
});

test('rapid duplicate answer failure preserves its original retry identity', async () => {
 const h = harness(), p = props(), answers = []; let reject;
 p.state.children = [{ id: 'c', task: 'inspect', active: true, questions: [{ envelope_id: 'q', text: 'Q', options: [{ id: 'yes', label: 'Yes' }, { id: 'no', label: 'No' }] }] }];
 p.onAnswer = async (...args) => { answers.push(args); await new Promise((_, fail) => { reject = fail; }); };
 const render = () => h.child(walk(h.render(p), n => typeof n.type === 'function' && n.props.answer)[0]);
 const option = root => walk(root, n => n.type === 'button' && n.props.children === 'Yes')[0];
 const initial = render();
 const handler = option(initial).props.onClick;
 handler(); handler(); walk(initial, n => n.type === 'button' && n.props.children === 'No')[0].props.onClick(); assert.equal(answers.length, 1);
 reject(Error('lost receipt')); await flush();
 option(render()).props.onClick(); assert.equal(answers.length, 2);
 assert.equal(answers[0][3], answers[1][3]);
 reject(Error('lost again')); await flush();
});

function deferred() {
 let resolve, reject;
 const promise = new Promise((ok, fail) => { resolve = ok; reject = fail; });
 return { promise, resolve, reject };
}
const alerts = tree => walk(tree, n => n.props?.role === 'alert').map(n => n.props.children);
const article = (tree, id) => walk(tree, n => n.props?.['data-subagent'] === id)[0];
const actions = tree => walk(tree, n => typeof n.type === 'function' && n.props.stop)[0];

test('concurrent failures retain task ownership in either completion order; retry clears only its target', async () => {
 for (const order of [['a', 'b'], ['b', 'a']]) {
  const h = harness(), p = props();
  p.state.children = ['a', 'b'].map(id => ({ id, task: id, active: true, questions: [] }));
  const waiting = { a: deferred(), b: deferred() };
  p.onStop = id => waiting[id].promise;
  let tree = h.render(p);
  actions(article(tree, 'a')).props.stop(); actions(article(tree, 'b')).props.stop();
  for (const id of order) { waiting[id].reject(Error(id + ' failed')); await flush(); }
  tree = h.render(p);
  assert.match(alerts(article(tree, 'a'))[0], /停止失败.*a failed/);
  assert.match(alerts(article(tree, 'b'))[0], /停止失败.*b failed/);
  waiting.b = deferred(); actions(article(tree, 'b')).props.stop();
  tree = h.render(p);
  assert.equal(alerts(article(tree, 'a')).length, 1);
  assert.equal(alerts(article(tree, 'b')).length, 0);
  waiting.b.resolve(); await flush();
  assert.equal(alerts(article(h.render(p), 'a')).length, 1);
 }
});

test('message, stop, individual questions and model selection retain separate errors', async () => {
 const h = harness(), p = props();
 p.state.children = [{ id: 'a', task: 'A', active: true, questions: ['q1', 'q2'].map(id => ({ envelope_id: id, text: id, options: [] })) }];
 p.onMessage = async () => { throw Error('message failed'); };
 p.onStop = async () => { throw Error('stop failed'); };
 p.onAnswer = async (_, q) => { throw Error(q + ' failed'); };
 p.onSelect = async () => { throw Error('select failed'); };
 let tree = h.render(p);
 await actions(tree).props.send('draft', 'key'); actions(tree).props.stop();
 const answers = walk(tree, n => typeof n.type === 'function' && n.props.answer);
 await answers[0].props.answer({ text: 'one' }, 'key1');
 await answers[1].props.answer({ text: 'two' }, 'key2');
 walk(tree, n => n.type === 'select')[0].props.onChange({ target: { value: 'main' } });
 await flush(); tree = h.render(p);
 assert.equal(alerts(tree).length, 5);
 const taskAlerts = alerts(article(tree, 'a'));
 assert.ok(taskAlerts.some(text => /发消息失败.*message failed/.test(text)));
 assert.ok(taskAlerts.some(text => /停止失败.*stop failed/.test(text)));
 const groups = walk(tree, n => n.props?.role === 'group');
 assert.match(alerts(groups[0])[0], /回答失败.*q1 failed/);
 assert.match(alerts(groups[1])[0], /回答失败.*q2 failed/);
 p.onAnswer = async () => {};
 tree = h.render(p);
 await walk(tree, n => typeof n.type === 'function' && n.props.answer)[0].props.answer({ text: 'retry' }, 'key1');
 tree = h.render(p);
 assert.equal(alerts(tree).length, 4);
 assert.match(alerts(walk(tree, n => n.props?.role === 'group')[1])[0], /q2 failed/);
});

test('late failure from an unmounted session does not populate a fresh session', async () => {
 const old = harness(), fresh = harness(), p = props(), waiting = deferred();
 p.state.children = [{ id: 'same-id', task: 'A', active: true, questions: [] }];
 p.onStop = () => waiting.promise;
 actions(old.render(p)).props.stop();
 assert.equal(alerts(fresh.render(p)).length, 0);
 waiting.reject(Error('old session failure')); await flush();
 assert.equal(alerts(fresh.render(p)).length, 0);
 assert.match(alerts(old.render(p))[0], /old session failure/);
});

test('renders follow-main default, role badge, live telemetry and D2 session approval', async () => {
 const h = harness(), p = props(), approvals = [];
 p.onApprove = async (...args) => approvals.push(args);
 p.state.mode = 'auto';
 p.state.children = [{
  id: 'w1', task: 'Run targeted tests', summary: '运行定向测试', role: 'general',
  scenario: 'scoped_delivery', scenario_name: '独立实施交付',
  status: 'waiting_approval', active: true, attempts: 2, steps: 4, elapsed_seconds: 12.4,
  usage: { input_tokens: 800, output_tokens: 400, total_tokens: 1200 },
  live: { phase: 'approval', tool: 'code_run', text: '正在准备 pytest' },
  approval: {
   id: 'ap1',
   snapshot: { tool: 'code_run', args: { type: 'python', script: 'print(1)' } },
   assessment: { summary: '低风险脚本', reason: '项目内测试' },
   session_grant_key: 'code_run:python',
   session_grant_label: '本会话放行 Python 脚本',
  },
 }];
 const tree = h.render(p);
 const serialized = JSON.stringify(tree);
 assert.match(serialized, /跟随当前主模型（默认）/);
 assert.match(serialized, /独立实施交付/);
 assert.match(serialized, /全能/);
 assert.match(serialized, /运行定向测试/);
 assert.match(serialized, /第 4 步/);
 assert.match(serialized, /续聊 ×2/);
 assert.match(serialized, /12s/);
 assert.match(serialized, /1\.2k tok/);
 assert.match(serialized, /正在准备 pytest/);
 const sessionBtn = walk(tree, n => n.type === 'button' && n.props.children === '本会话放行 Python 脚本')[0];
 assert.ok(sessionBtn);
 sessionBtn.props.onClick(); await flush();
 assert.deepEqual(approvals, [['ap1', 'session']]);
});

test('formatElapsed avoids 60s/1m60s boundaries and displays global default_model clearly', () => {
 const h = harness(), p = props();
 p.state.mode = 'auto';
 p.state.default_model = 'fast';
 p.state.children = [
  { id: 'c1', task: 't1', status: 'completed', active: false, elapsed_seconds: 59.6, report: null },
  { id: 'c2', task: 't2', status: 'completed', active: false, elapsed_seconds: 119.6, report: null },
 ];
 const serialized = JSON.stringify(h.render(p));
 assert.match(serialized, /fast（全局默认）/);
 assert.match(serialized, /1m/);
 assert.match(serialized, /2m/);
 assert.doesNotMatch(serialized, /60s/);
});

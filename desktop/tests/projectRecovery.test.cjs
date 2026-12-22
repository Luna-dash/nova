const { test } = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');
const fs = require('node:fs');
const Module = require('node:module');
const path = require('node:path');
const filename = path.resolve(__dirname, '../src/components/projects/ProjectPanel.tsx');
function view(active_attempts, extra = {}) {
 const mod = new Module(filename, module);
 mod.paths = Module._nodeModulePaths(path.dirname(filename));
 const original = mod.require.bind(mod);
 let stateIndex = 0;
 const calls = [];
 const stateValues = [true, extra.goal ?? '', extra.criteria ?? '', [], false, ''];
 mod.require = id => id === 'react' ? {useState: initial => [stateValues[stateIndex++] ?? initial, () => {}]} : id === '../../bridge' ? {getBridgeClient: () => ({ call: (name, args) => { calls.push({name, args}); return Promise.resolve({}); } })} : id === './ProjectDeliveryStatus' ? {ProjectDeliveryStatus: () => null} : id === './ProjectCodeGraph' ? {ProjectCodeGraph: () => null} : original(id);
 mod._compile(ts.transpileModule(fs.readFileSync(filename, 'utf8'), {
  compilerOptions: {module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX},
 }).outputText, filename);
 const tree = mod.exports.ProjectPanel({snapshot: {session:{id:'s'}, project: {
  project: {id:'p', goal:'Goal', control: extra.control || 'active', version:1, criteria:[]},
  completed:[], awaiting_review:[], unfinished: extra.unfinished || ['i'], ready:[],
  active_attempts, blocked:[], reviews:[], next_actions:[],
 }, recovery: extra.unknown ? {unknown_calls:{count:1}} : undefined,
 busy: !!extra.busy, queued_count: extra.queued || 0}, disconnected: !!extra.disconnected, refresh: async () => {}});
 return {tree, calls};
}
function walk(node, predicate) {
 if (!node || typeof node !== 'object') return [];
 if (Array.isArray(node)) return node.flatMap(n => walk(n, predicate));
 return [...(predicate(node) ? [node] : []), ...walk(node.props?.children, predicate)];
}
function continuation(tree) {
 return walk(tree, n => n.type === 'button' && n.props.children === '继续同一项目')[0];
}
test('only positively settled active assignments allow explicit recovery', () => {
 for (const execution_settled of [undefined, false]) {
  assert.equal(continuation(view([{state:'active', execution_settled}]).tree).props.disabled, true);
 }
 assert.equal(continuation(view([{state:'active', execution_settled:true}]).tree).props.disabled, false);
 assert.equal(continuation(view([{state:'awaiting_review'}]).tree).props.disabled, false);
});
test('blocked continuation explains why it is unavailable', () => {
 for (const [extra, reason] of [[{busy:true}, '当前会话仍在运行'], [{disconnected:true}, '连接已断开'], [{queued:1}, '排队任务'], [{unknown:true}, '操作结果尚未确认']]) {
  const tree = view([{state:'active', execution_settled:true}], extra).tree;
  assert.equal(continuation(tree).props.disabled, true);
  assert.ok(walk(tree, n => n.props?.role === 'status').some(n => JSON.stringify(n.props.children).includes(reason)));
 }
});
test('paused projects and unsettled attempts explain blocked continuation', () => {
 const paused = view([], {control:'paused'}).tree;
 assert.equal(continuation(paused).props.disabled, true);
 assert.ok(walk(paused, n => n.props?.role === 'status').some(n => JSON.stringify(n.props.children).includes('项目已暂停或取消')));
 const tree = view([{state:'active', execution_settled:false}]).tree;
 assert.ok(walk(tree, n => n.props?.role === 'status').some(n => JSON.stringify(n.props.children).includes('执行结果尚未确认')));
});

test('creation requires a goal and nonblank criteria, then submits normalized criteria', async () => {
 const button = tree => walk(tree, n => n.type === 'button' && n.props.children === '创建并关联')[0];
 const blank = view([], {goal:' Goal ', criteria:'  \n\t\n '});
 assert.equal(button(blank.tree).props.disabled, true);
 const ready = view([], {goal:' Goal ', criteria:' first  \n\n second\t'});
 assert.equal(button(ready.tree).props.disabled, false);
 await button(ready.tree).props.onClick();
 assert.deepEqual(ready.calls[0], {name:'projects.create', args:{session:'s', goal:'Goal', criteria:['first','second']}});
});

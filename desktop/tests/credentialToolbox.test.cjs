const { test } = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');
const fs = require('node:fs');
const Module = require('node:module');
const path = require('node:path');
function harness(status, callHandler) {
 const values = []; let cursor = 0;
 let currentView = status;
 const filename = path.resolve(__dirname, '../src/components/settings/CredentialToolbox.tsx');
 const mod = new Module(filename, module); mod.filename = filename; mod.paths = module.paths;
 const original = mod.require.bind(mod);
 const fakeStore = {
  acceptView(next) { currentView = next; },
  refresh: async () => currentView,
 };
 const fakeClient = {
  call: (op, args) => callHandler(op, args),
 };
 mod.require = id => {
  if (id === 'react') {
   return {
    useState(initial) {
     const i = cursor++;
     if (!(i in values)) values[i] = typeof initial === 'function' ? initial() : initial;
     return [values[i], value => { values[i] = typeof value === 'function' ? value(values[i]) : value; }];
    },
    useEffect() {},
   };
  }
  if (id === '../../bridge') {
   return {
    getBridgeClient: () => fakeClient,
    useDomainStore: () => ({ status: currentView ? 'ready' : 'idle', view: currentView, error: null, refreshing: false, generation: 1, refresh: async () => currentView }),
   };
  }
  if (id === '../../bridge/stores') {
   return { getCredentialsStore: () => fakeStore };
  }
  if (id === '../ui/icons.ts' || id === '../ui/icons') {
   return { Plus: 'Plus', ShieldCheck: 'ShieldCheck', ICON_STROKE_WIDTH: 1.75 };
  }
  if (id === '../layout/HelpHint') return { HelpHint: 'help-hint' };
  if (id === '../../api') return { api: callHandler };
  return original(id);
 };
 mod._compile(ts.transpileModule(fs.readFileSync(filename, 'utf8'), { compilerOptions: {
  module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX,
 } }).outputText, filename);
 return () => { cursor = 0; return mod.exports.CredentialToolbox(); };
}
function walk(node, predicate) {
 if (node == null || typeof node !== 'object') return [];
 if (Array.isArray(node)) return node.flatMap(child => walk(child, predicate));
 return [...(predicate(node) ? [node] : []), ...walk(node.props?.children, predicate)];
}
const flush = () => new Promise(resolve => setImmediate(resolve));
const button = (tree, label) => walk(tree, n => n.type === 'button' && n.props.children === label)[0];
const unlocked = { initialized: true, locked: false, idle_seconds: 900, presets: ['api_key'], cards: [] };
test('master password mismatch stays local; submission clears both password inputs on failure', async () => {
 const calls = [];
 const render = harness({...unlocked, initialized: false, locked: true}, async (...args) => { calls.push(args); throw 'Denied'; });
 let inputs = walk(render(), n => n.type === 'input');
 inputs[0].props.onChange({target: {value: 'synthetic-master'}});
 inputs[1].props.onChange({target: {value: 'different'}});
 walk(render(), n => n.type === 'form')[0].props.onSubmit({preventDefault() {}});
 await flush(); assert.equal(calls.length, 0);
 inputs = walk(render(), n => n.type === 'input');
 inputs[1].props.onChange({target: {value: 'synthetic-master'}});
 walk(render(), n => n.type === 'form')[0].props.onSubmit({preventDefault() {}});
 await flush(); assert.equal(calls[0][0], 'credentials.unlock');
 assert.ok(walk(render(), n => n.type === 'input').every(n => n.props.value === ''));
});
test('failed save clears secret draft; locking discards the editor', async () => {
 const calls = [];
 const render = harness(unlocked, async (op, args) => {
  calls.push([op, args]); if (op === 'credentials.save') throw 'Save failed';
  return {...unlocked, locked: true};
 });
 button(render(), '添加凭证').props.onClick();
 let secret = walk(render(), n => n.props?.['aria-label'] === '字段值 1')[0];
 assert.equal(secret.props.type, 'password');
 secret.props.onChange({target: {value: 'synthetic-token'}});
 walk(render(), n => n.type === 'form')[0].props.onSubmit({preventDefault() {}});
 await flush(); assert.equal(calls[0][1].card.fields[0].value, 'synthetic-token');
 assert.equal(walk(render(), n => n.props?.['aria-label'] === '字段值 1')[0].props.value, '');
 button(render(), '立即锁定').props.onClick(); await flush();
 assert.equal(walk(render(), n => n.props?.['aria-label'] === '字段值 1').length, 0);
 assert.equal(calls[1][0], 'credentials.lock');
});

test('simple editor defaults to login, templates are preset and use settings are folded', () => {
 const render = harness(unlocked, async () => unlocked);
 button(render(), '添加凭证').props.onClick();
 assert.equal(walk(render(), n => n.props?.['aria-label']?.startsWith('字段值')).length, 2);
 assert.equal(walk(render(), n => n.type === 'details')[0].props.open, undefined);
 const select = () => walk(render(), n => n.type === 'select')[0];
 select().props.onChange({target: {value: 'api_key'}});
 assert.equal(walk(render(), n => n.props?.['aria-label']?.startsWith('字段值')).length, 1);
 select().props.onChange({target: {value: 'key_pair'}});
 assert.equal(walk(render(), n => n.props?.['aria-label']?.startsWith('字段值')).length, 2);
 select().props.onChange({target: {value: 'custom'}});
 assert.equal(walk(render(), n => n.props?.['aria-label']?.startsWith('字段名称')).length, 1);
 walk(render(), n => n.type === 'button' && walk(n.props.children, c => c?.props?.children === '添加其他字段').length > 0)[0].props.onClick();
 assert.equal(walk(render(), n => n.props?.['aria-label']?.startsWith('字段值')).length, 2);
});
test('new entry sends no endpoint or authority and delegates unique reference to vault', async () => {
 let saved;
 const render = harness(unlocked, async (op, args) => { saved = args.card; return unlocked; });
 button(render(), '添加凭证').props.onClick();
 const inputs = walk(render(), n => n.type === 'input');
 inputs[0].props.onChange({target: {value: '论坛'}});
 walk(render(), n => n.type === 'form')[0].props.onSubmit({preventDefault() {}});
 await flush();
 assert.equal(saved.title, '论坛'); assert.equal(saved.name, '');
 assert.equal(saved.endpoint, ''); assert.equal(saved.enabled, false);
 assert.deepEqual(saved.fields.map(f => f.name), ['username', 'password']);
});
test('legacy edit keeps reference, values blank and advanced request mapping intact', async () => {
 const legacy = {name: 'legacy', title: 'Old site', endpoint: 'https://example.com/action', method: 'POST', enabled: true,
  fields: [{name: 'api_key', header: 'Authorization', prefix: 'Bearer ', reference: 'credential://legacy/api_key'}]};
 let saved;
 const render = harness({...unlocked, cards: [legacy]}, async (op, args) => {saved = args.card; return unlocked;});
 walk(render(), n => n.props?.['aria-label'] === '编辑 Old site')[0].props.onClick();
 assert.equal(walk(render(), n => n.type === 'select')[0].props.disabled, true);
 assert.equal(walk(render(), n => n.props?.['aria-label'] === '字段值 1')[0].props.value, '');
 walk(render(), n => n.type === 'form')[0].props.onSubmit({preventDefault() {}}); await flush();
 assert.equal(saved.name, 'legacy'); assert.equal(saved.website, legacy.endpoint);
 assert.equal(saved.endpoint, legacy.endpoint); assert.equal(saved.enabled, true);
 assert.equal(saved.fields[0].reference, legacy.fields[0].reference);
 assert.equal(saved.fields[0].prefix, 'Bearer ');
});
test('supports remembered unlock, idle configuration, custom slugs, tags, env_var and bare website normalization', async () => {
 const calls = [];
 const lockedRemembered = { initialized: true, locked: true, idle_seconds: 3600, remember_supported: true, remembered: true, presets: ['api_key'], cards: [] };
 const renderLocked = harness(lockedRemembered, async (op, args) => {
  calls.push([op, args]);
  return { ...lockedRemembered, locked: false };
 });
 button(renderLocked(), '使用本机记忆解锁').props.onClick();
 await flush();
 assert.deepEqual(calls[0], ['credentials.unlock', { use_remembered: true }]);

 let saved;
 const unlockedOpt = { ...unlocked, remember_supported: true, remembered: true };
 const render = harness(unlockedOpt, async (op, args) => {
  calls.push([op, args]);
  if (op === 'credentials.save') saved = args.card;
  return unlockedOpt;
 });
 button(render(), '运行期间不锁').props.onClick();
 await flush();
 assert.deepEqual(calls[1], ['credentials.configure', { idle_seconds: 0 }]);

 button(render(), '添加凭证').props.onClick();
 const tree = render();
 const inputs = walk(tree, n => n.type === 'input');
 inputs[0].props.onChange({target: {value: '腾讯云 EdgeOne'}});
 inputs[1].props.onChange({target: {value: 'console.cloud.tencent.com'}});
 inputs[2].props.onChange({target: {value: 'edgeone'}});
 inputs[3].props.onChange({target: {value: 'teo, cdn'}});
 inputs[4].props.onChange({target: {value: 'DNS 与 L7 规则'}});
 walk(render(), n => n.props?.['aria-label'] === '建议环境变量 1')[0].props.onChange({target: {value: 'TENCENTCLOUD_SECRET_ID'}});
 walk(render(), n => n.type === 'form')[0].props.onSubmit({preventDefault() {}});
 await flush();
 assert.equal(saved.name, 'edgeone');
 assert.equal(saved.website, 'https://console.cloud.tencent.com');
 assert.deepEqual(saved.tags, ['teo', 'cdn']);
 assert.equal(saved.notes, 'DNS 与 L7 规则');
 assert.equal(saved.fields[0].env_var, 'TENCENTCLOUD_SECRET_ID');
});

test('supports encrypted backup export, audit log toggle, and field version rollback', async () => {
 const calls = [];
 const cardWithHistory = {
  name: 'edgeone', title: '腾讯云 EdgeOne', website: 'https://console.cloud.tencent.com',
  kind: 'api_key', tags: ['teo'], notes: '', endpoint: '', method: 'GET', enabled: false,
  fields: [{
   name: 'api_key', label: 'API Key', header: '', prefix: '', env_var: 'EDGEONE_KEY',
   sensitive: true, reference: 'credential://edgeone/api_key', version: 2,
   updated_at: '2026-12-08T01:00:00Z',
   history: [{ version: 1, saved_at: '2026-12-07T01:00:00Z', replaced_at: '2026-12-08T01:00:00Z' }],
  }],
 };
 const initial = { ...unlocked, cards: [cardWithHistory] };
 const render = harness(initial, async (op, args) => {
  calls.push([op, args]);
  if (op === 'credentials.backup') {
   return { filename: 'credentials-20261208.vault', size: 128, sha256: 'abcdef1234567890', format: 'NOVA-VAULT-1', path: '/tmp/backups/credentials-20261208.vault' };
  }
  if (op === 'credentials.audit') {
   return { entries: [{ ts: '2026-12-08T01:00:00Z', action: 'code_run_bind', outcome: 'ok', actor: 'code_run', service: 'edgeone', references: ['credential://edgeone/api_key'], session_id: 's1', run_id: 'r1', call_id: 'c1', detail: 'vars:1' }] };
  }
  if (op === 'credentials.rollback') {
   return { ...unlocked, cards: [{ ...cardWithHistory, fields: [{ ...cardWithHistory.fields[0], version: 3 }] }] };
  }
  return initial;
 });

 button(render(), '导出加密备份').props.onClick();
 await flush();
 assert.deepEqual(calls[0], ['credentials.backup', { save_local: true }]);

 button(render(), '访问审计').props.onClick();
 await flush();
 assert.deepEqual(calls[1], ['credentials.audit', { limit: 50 }]);
 const auditPanel = walk(render(), n => n.props?.['aria-label'] === '凭证访问审计');
 assert.equal(auditPanel.length, 1);

 button(render(), '历史版本').props.onClick();
 button(render(), '回滚到 v1').props.onClick();
 await flush();
 assert.deepEqual(calls[2], ['credentials.rollback', { name: 'edgeone', field: 'api_key', version: 1 }]);
});

const { test } = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');
const fs = require('node:fs');
const Module = require('node:module');
const path = require('node:path');

function harness(handlers) {
 const values = [];
 const calls = [];
 let cursor = 0;
 const filename = path.resolve(__dirname, '../src/components/sessions/FileHistory.tsx');
 const mod = new Module(filename, module);
 mod.paths = Module._nodeModulePaths(path.dirname(filename));
 const original = mod.require.bind(mod);
 const fakeClient = {
  async call(op, args) {
   calls.push({ op, args });
   if (handlers[op]) return handlers[op](args);
   return { ok: true };
  },
 };
 mod.require = id => id === 'react' ? {
  useState(initial) {
   const i = cursor++;
   if (!(i in values)) values[i] = typeof initial === 'function' ? initial() : initial;
   return [values[i], value => { values[i] = typeof value === 'function' ? value(values[i]) : value; }];
  },
  useRef(initial) {
   const i = cursor++;
   if (!(i in values)) values[i] = { current: initial };
   return values[i];
  },
  useLayoutEffect() {},
 } : id === '../../bridge' ? {
  getBridgeClient: () => fakeClient,
 } : id === '../ui' ? {
  Button: props => ({ type: 'button', props }),
  Checkbox: props => ({ type: 'checkbox', props }),
  Notice: props => ({ type: 'notice', props }),
  PopoverPanel: props => (props.open ? { type: 'popover', props } : null),
 } : original(id);
 mod._compile(ts.transpileModule(fs.readFileSync(filename, 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
 }).outputText, filename);
 return {
  calls,
  render(extra = {}) {
   cursor = 0;
   return mod.exports.FileHistory({ session: 's1', busy: false, refresh: () => {}, ...extra });
  },
 };
}

function walk(node, predicate) {
 if (!node || typeof node !== 'object') return [];
 if (Array.isArray(node)) return node.flatMap(child => walk(child, predicate));
 const rendered = typeof node.type === 'function' ? node.type(node.props || {}) : node;
 if (!rendered || typeof rendered !== 'object') return [];
 if (Array.isArray(rendered)) return rendered.flatMap(child => walk(child, predicate));
 return [...(predicate(rendered) ? [rendered] : []), ...walk(rendered.props?.children, predicate)];
}

function flattenText(node) {
 if (node === null || node === undefined || typeof node === 'boolean') return '';
 if (typeof node === 'string' || typeof node === 'number') return String(node);
 if (Array.isArray(node)) return node.map(flattenText).join('');
 return flattenText(node.props?.children);
}

const flush = () => new Promise(resolve => setImmediate(resolve));

test('FileHistory renders skipped_large paths in restore preview and disables confirm when only oversized files were skipped', async () => {
 let previewPayload = {
  id: 'plan1',
  target: 'cp1',
  changes: [],
  skipped_large: ['models/weights.bin', 'data/archive.tar'],
 };
 const h = harness({
  'sessions.file_checkpoints': async () => ({
   enabled: true,
   scope: '工作区内普通文件（单个 ≤8MB）',
   checkpoints: [{ id: 'cp1', run: 'r1', phase: 'start', complete: true, created_at: '2026-12-17' }],
  }),
  'sessions.file_restore_preview': async () => previewPayload,
 });

 // Open popover and load checkpoints
 let tree = h.render();
 const openBtn = walk(tree, n => n.type === 'button' && n.props.children === '文件历史')[0];
 openBtn.props.onClick();
 await flush();
 tree = h.render();

 // Preview with only skipped_large files: notice renders and confirm button stays disabled
 const previewBtn = walk(tree, n => n.type === 'button' && n.props.children === '预览恢复')[0];
 previewBtn.props.onClick();
 await flush();
 tree = h.render();

 const skippedNotice = walk(tree, n => n.props && 'data-skipped-large' in n.props)[0];
 assert.ok(skippedNotice);
 const noticeText = flattenText(skippedNotice);
 assert.match(noticeText, /已跳过 2 个超限文件/);
 assert.match(noticeText, /models\/weights\.bin/);
 assert.match(noticeText, /data\/archive\.tar/);
 const confirmBtn = walk(tree, n => n.type === 'button' && n.props.children === '确认恢复文件')[0];
 assert.equal(confirmBtn.props.disabled, true);

 // Preview with an in-scope file change alongside skipped_large: confirm button enables
 previewPayload = {
  id: 'plan2',
  target: 'cp1',
  changes: [{ path: 'app.py', action: 'overwrite', conflict: false, diff: '-v2\n+v1\n' }],
  skipped_large: ['models/weights.bin'],
 };
 previewBtn.props.onClick();
 await flush();
 tree = h.render();
 const confirmBtn2 = walk(tree, n => n.type === 'button' && n.props.children === '确认恢复文件')[0];
 assert.equal(confirmBtn2.props.disabled, false);
});

const { test } = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');
const fs = require('node:fs');
const Module = require('node:module');
const path = require('node:path');
function load() {
 let state = false;
 const filename = path.resolve(__dirname, '../src/components/sessions/ModelChip.tsx');
 const mod = new Module(filename, module);
 mod.paths = Module._nodeModulePaths(path.dirname(filename));
 const original = mod.require.bind(mod);
 mod.require = id => {
  if (id === 'react') return { useState: () => [state, value => { state = typeof value === 'function' ? value(state) : value; }] };
  if (id === '../layout/SearchableSelect') return { SearchableSelect: () => null };
  if (id === './ComposerControls') return { STATUS_SEGMENT_CLASS: '', STATUS_SEGMENT_ICON_CLASS: '', STATUS_SEGMENT_SET: '' };
  return original(id);
 };
 mod._compile(ts.transpileModule(fs.readFileSync(filename, 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
 }).outputText, filename);
 return mod.exports.ModelChip;
}
function walk(node, predicate) {
 if (node == null || typeof node !== 'object') return [];
 if (Array.isArray(node)) return node.flatMap(child => walk(child, predicate));
 return [...(predicate(node) ? [node] : []), ...walk(node.props?.children, predicate)];
}
test('effort choices remain accessible without a selected/default effort', () => {
 const ModelChip = load(); const changes = [];
 const tree = ModelChip({ catalog: { default_profile: 'main', models: [
  { id: 'main', model: 'glm-5.3', channel: 'test', efforts: ['minimal', 'low', 'high', 'max'] },
 ] }, model: 'main', effort: '', disabled: false,
 onChangeModel: () => {}, onChangeEffort: level => changes.push(level) });
 const select = tree.props.children;
 assert.equal(select.props.triggerSuffix.props.children, '默认');
 const radios = walk(select.props.panelFooter, node => node.props?.role === 'radio');
 assert.deepEqual(radios.map(node => node.props['data-effort']), ['minimal', 'low', 'high', 'max']);
 assert.ok(radios.every(node => node.props['aria-checked'] === false));
 radios[1].props.onClick();
 assert.deepEqual(changes, ['low']);
});
test('effort controls use catalog capabilities and remain locked when disabled', () => {
 const ModelChip = load();
 const tree = ModelChip({ catalog: { default_profile: 'main', models: [
  { id: 'main', model: 'glm-5.3', channel: 'test', efforts: ['low', 'high', 'max'] },
 ] }, model: 'main', effort: 'low', disabled: true,
 onChangeModel: () => {}, onChangeEffort: () => {} });
 const radios = walk(tree.props.children.props.panelFooter, node => node.props?.role === 'radio');
 assert.ok(radios.every(node => node.props.disabled));
 assert.equal(radios[0].props['aria-checked'], true);
 assert.ok(radios.every(node => node.props['data-effort'] !== 'none'));
});

test('common pool retains the current model and can temporarily reveal all', () => {
 const ModelChip = load();
 const props = { catalog: { default_profile: 'a', session_models: ['a'], models:
  ['a','b','c'].map(id => ({id, model:id, channel:'test', efforts:[]})) },
  model:'b', effort:'', disabled:false, onChangeModel:()=>{}, onChangeEffort:()=>{} };
 const render = () => ModelChip(props).props.children.props;
 let select = render();
 assert.deepEqual(select.options.map(x=>x.value), ['a','b']);
 let toggle = walk(select.panelFooter, n=>n.type==='button')[0];
 assert.equal(toggle.props.children, '临时显示全部模型');
 toggle.props.onClick(); select = render();
 assert.deepEqual(select.options.map(x=>x.value), ['a','b','c']);
 toggle = walk(select.panelFooter, n=>n.type==='button')[0];
 assert.equal(toggle.props.children, '仅显示常用模型');
 toggle.props.onClick();
 assert.deepEqual(render().options.map(x=>x.value), ['a','b']);
});

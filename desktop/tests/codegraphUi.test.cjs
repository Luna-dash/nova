const { test } = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');
const fs = require('node:fs');
const Module = require('node:module');
const path = require('node:path');

const filename = path.resolve(__dirname, '../src/components/projects/ProjectCodeGraph.tsx');
const mod = new Module(filename, module);
mod.paths = Module._nodeModulePaths(path.dirname(filename));
const originalRequire = mod.require.bind(mod);
mod.require = id => {
 if (id === '../../bridge') {
  return { getBridgeClient: () => ({ call: async () => ({ status: null }), subscribe: () => () => {} }) };
 }
 return originalRequire(id);
};
mod._compile(ts.transpileModule(fs.readFileSync(filename, 'utf8'), {
 compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
}).outputText, filename);

const { shouldShowCodeGraph, codeGraphInitLabel } = mod.exports;

test('shouldShowCodeGraph hides null, non_code, and small workspaces without existing index', () => {
 assert.equal(shouldShowCodeGraph(null), false);
 assert.equal(shouldShowCodeGraph({
  enabled: false,
  state: 'off',
  has_index: false,
  eligibility: { tier: 'non_code', source_files: 0, source_files_capped: false, languages: [], recommended: false, allowed: false, min_source_files: 50, reason: '' },
 }), false);
 assert.equal(shouldShowCodeGraph({
  enabled: false,
  state: 'off',
  has_index: false,
  eligibility: { tier: 'small', source_files: 12, source_files_capped: false, languages: ['py'], recommended: false, allowed: false, min_source_files: 50, reason: '' },
 }), false);
});

test('shouldShowCodeGraph shows recommended, large, enabled, or pre-existing indexed workspaces', () => {
 assert.equal(shouldShowCodeGraph({
  enabled: false,
  state: 'off',
  has_index: false,
  eligibility: { tier: 'recommended', source_files: 120, source_files_capped: false, languages: ['py', 'ts'], recommended: true, allowed: true, min_source_files: 50, reason: '' },
 }), true);
 assert.equal(shouldShowCodeGraph({
  enabled: false,
  state: 'off',
  has_index: false,
  eligibility: { tier: 'large', source_files: 2000, source_files_capped: true, languages: ['ts'], recommended: true, allowed: true, min_source_files: 50, reason: '' },
 }), true);
 assert.equal(shouldShowCodeGraph({
  enabled: false,
  state: 'off',
  has_index: true,
  eligibility: { tier: 'small', source_files: 10, source_files_capped: false, languages: ['py'], recommended: false, allowed: false, min_source_files: 50, reason: '' },
 }), true);
 assert.equal(shouldShowCodeGraph({
  enabled: true,
  state: 'ready',
  has_index: true,
 }), true);
});

test('codeGraphInitLabel distinguishes recommended init, large confirmation, and disable', () => {
 assert.equal(codeGraphInitLabel({
  enabled: false,
  state: 'off',
  eligibility: { tier: 'recommended', source_files: 80, source_files_capped: false, languages: ['py'], recommended: true, allowed: true, min_source_files: 50, reason: '' },
 }), '手动初始化索引');
 assert.equal(codeGraphInitLabel({
  enabled: false,
  state: 'off',
  eligibility: { tier: 'large', source_files: 2000, source_files_capped: true, languages: ['ts'], recommended: true, allowed: true, min_source_files: 50, reason: '' },
 }), '确认初始化索引');
 assert.equal(codeGraphInitLabel({ enabled: true, state: 'ready' }), '关闭索引');
});

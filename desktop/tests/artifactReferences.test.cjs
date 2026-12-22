const { test } = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');
const fs = require('node:fs');
const Module = require('node:module');
const path = require('node:path');
const filename = path.resolve(__dirname, '../src/components/timeline/artifactReferences.ts');
const mod = new Module(filename, module);
mod._compile(ts.transpileModule(fs.readFileSync(filename, 'utf8'), {compilerOptions: {module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022}}).outputText, filename);
const { artifactReferences } = mod.exports;
const call = (artifacts, extra = {}) => ({id: 'c', tool_name: 'report_task', state: 'succeeded', effect: 'none', result_json: JSON.stringify({artifacts}), ...extra});
test('artifact references preserve original report indices and support legacy paths', () => {
 const refs = artifactReferences('s', [call(['a.md', 'not a path', {path: 'folder', title: 'Output', role: 'evidence'}])]);
 assert.deepEqual(refs.map(r => [r.index, r.title, r.role]), [[0, 'a.md', 'deliverable'], [2, 'Output', 'evidence']]);
 assert.ok(refs.every(r => r.session === 's' && r.call === 'c'));
});
test('only settled successful reports produce cards; no inferred verified inputs', () => {
 for (const extra of [{state: 'failed'}, {effect: 'unknown'}, {tool_name: 'read_file'}, {result_json: 'bad json'}, {result_json: JSON.stringify({file_verification: {files: [{path: 'input.md'}]}})}]) {
  assert.deepEqual(artifactReferences('s', [call(['a.md'], extra)]), []);
 }
});
test('artifact reference bounds and malformed entries are handled', () => {
 assert.equal(artifactReferences('s', [call(Array(25).fill('a.md'))]).length, 20);
 assert.deepEqual(artifactReferences('s', [call([null, 4, {}, {path: ''}, 'a'.repeat(513)])]), []);
});

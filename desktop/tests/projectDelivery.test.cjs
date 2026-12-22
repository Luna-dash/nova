const { test } = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');
const fs = require('node:fs');
const Module = require('node:module');
const path = require('node:path');
const { renderToStaticMarkup } = require('react-dom/server');
const filename = path.resolve(__dirname, '../src/components/projects/ProjectDeliveryStatus.tsx');
const mod = new Module(filename, module);
mod.paths = Module._nodeModulePaths(path.dirname(filename));
mod._compile(ts.transpileModule(fs.readFileSync(filename, 'utf8'), {
 compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
}).outputText, filename);
const view = delivery => renderToStaticMarkup(mod.exports.ProjectDeliveryStatus({delivery}));
const baseline = {missing_artifacts: [], pending_reviews: [], rework: [], stale_acceptance: [], validation_current: false, ready_to_deliver: false, next_actions: []};
test('unqueried optional review does not block delivery', () => {
 assert.match(view(), /未查询；不影响普通任务交付/);
 assert.doesNotMatch(view(), /交付门禁已通过/);
});
test('optional review displays every evidence category without imposing delivery gate', () => {
 const html = view({...baseline, missing_artifacts: ['a'], pending_reviews: ['b','c'], rework: ['d'], stale_acceptance: ['e'], next_actions: [{item:'task-1',next_step:'project_review: verify <criteria>'}, {item:null,next_step:'Run integration validation'}]});
 for (const label of ['独立审查条件尚未满足', '缺少成果：1', '待评审：2', '返工：1', '验收过期：1', '缺失或已过期', 'task-1', 'Run integration validation']) assert.ok(html.includes(label), label);
 assert.ok(html.includes('&lt;criteria&gt;'));
 assert.match(html, /不是通用交付门禁/);
 assert.doesNotMatch(html, /交付门禁已通过/);
});
test('only server current-version evidence displays review readiness', () => {
 const html = view({...baseline, ready_to_deliver:true, validation_current:true});
 assert.match(html, /独立审查条件已满足/);
 assert.match(html, /当前版本集成验证：有效/);
 assert.match(html, /任务完成不等于独立审查通过/);
});

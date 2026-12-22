const { test } = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');
const fs = require('node:fs');
const Module = require('node:module');
const path = require('node:path');
const filename = path.resolve(__dirname, '../src/components/timeline/evidenceStatus.ts');
const mod = new Module(filename, module);
mod.paths = module.paths;
mod._compile(ts.transpileModule(fs.readFileSync(filename, 'utf8'), { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS } }).outputText, filename);
const { deliveryStatus, deliveryEvidence, failureText } = mod.exports;
// Store persists ToolResult.content directly, not a {content: ...} envelope.
const report = content => ({ tool_name: 'report_task', state: 'succeeded', effect: 'none', result_json: JSON.stringify(content) });
test('flat persisted report is read and acceptance explanation stays out of summary', () => {
 const call = report({status: 'completed', file_verification: {files: [{status:'observed'}, {status:'observed'}]}});
 assert.equal(deliveryStatus(call), '任务报告：完成 · 文件已确认存在 2 个');
 assert.doesNotMatch(deliveryStatus(call), /未明确|未核验|验收/);
 assert.match(deliveryEvidence(call).detail, /当时.*字节.*不代表.*内容.*任务验收/);
});
test('declaration without observations is never verified', () => {
 assert.equal(deliveryStatus(report({status: 'completed'})), '任务报告：完成 · 无文件核对记录');
 for (const result_json of ['broken', 'null', '[]']) {
  assert.equal(deliveryStatus({...report({}), result_json}), '任务状态未说明 · 无文件核对记录');
 }
 assert.equal(deliveryStatus(report({status: 'partial'})), '任务报告：部分完成 · 无文件核对记录');
 assert.equal(deliveryStatus(report({status: 'blocked'})), '任务报告：受阻 · 无文件核对记录');
});
test('missing and unverified files stay visible without certifying content', () => {
 const call = report({status: 'completed', file_verification: {files: [{status:'observed'}, {status:'missing'}, {status:'error'}]}});
 assert.equal(deliveryStatus(call), '任务报告：完成 · 文件已确认存在 1/3 个 · 2 个缺失或未确认');
 assert.match(deliveryEvidence(call).detail, /不代表.*任务验收/);
});
test('unknown effects override success labels and unsuccessful reports stay explicit', () => {
 assert.match(deliveryStatus({...report({status:'completed'}), effect:'unknown'}), /效果未知/);
 assert.match(deliveryStatus({...report({status:'completed'}), state:'unknown'}), /效果未知/);
 assert.equal(deliveryStatus({...report({}), tool_name:'read_file'}), null);
 assert.match(deliveryStatus({...report({}), state:'failed'}), /未成功记录/);
});
test('provider category is readable without exposing diagnostics', () => {
 for (const [category, label] of [['rate_limit','供应商限流'], ['authentication','认证失败'], ['timeout','请求超时']]) {
  const text = failureText(JSON.stringify({type:'model_error', category, private:'secret'}));
  assert.ok(text.includes(label)); assert.ok(!text.includes('secret'));
 }
 assert.match(failureText(JSON.stringify({type:'model_error',category:'rate_limit',recovery_event_failure:'ValueError'})), /限流.*记录失败/);
 assert.equal(failureText('ordinary failure'), 'ordinary failure');
});

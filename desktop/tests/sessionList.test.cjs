const { test } = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');
const fs = require('node:fs');
const Module = require('node:module');
const path = require('node:path');
const filename = path.resolve(__dirname, '../src/components/sessions/sessionListModel.ts');
const mod = new Module(filename, module);
mod._compile(ts.transpileModule(fs.readFileSync(filename, 'utf8'), {
 compilerOptions: { module: ts.ModuleKind.CommonJS }
}).outputText, filename);
const { sessionGroups, sessionLabel } = mod.exports;
const now = new Date(2026, 9, 30, 12);
const row = (id, day, extra = {}) => ({ id, workspace: 'D:/projects/NOVA', created_at: new Date(2026, 9, day, 9).toISOString(), ...extra });
test('local calendar buckets, sorted by activity, no mutation', () => {
 const rows = [row('old', 1), row('yesterday', 29), row('week', 24), row('today', 30), row('month', 2)];
 assert.deepEqual(sessionGroups(rows, '', now).map(g => [g.label, g.sessions.map(s => s.id)]), [
  ['今天', ['today']], ['昨天', ['yesterday']], ['近 7 天', ['week']], ['近 30 天', ['month', 'old']]
 ]);
 assert.equal(rows[0].id, 'old');
 assert.equal(sessionGroups([row('x', -2)], '', now)[0].label, '更早');
 assert.equal(sessionGroups([row('x', 1, { updated_at: now.toISOString() })], '', now)[0].label, '今天');
});
test('search title, path, first task and id; trimmed case-insensitive', () => {
 const rows = [row('abc', 30, { title: '迁移界面', task_preview: 'Fix Bridge' })];
 for (const query of ['迁移', ' nova ', 'bridge', 'ABC']) assert.equal(sessionGroups(rows, query, now)[0].sessions.length, 1);
 assert.deepEqual(sessionGroups(rows, 'missing', now), []);
 assert.equal(sessionLabel(rows[0]), '迁移界面');
 assert.equal(sessionLabel(row('x', 30)), 'NOVA');
});
test('empty/invalid dates and midnight boundaries', () => {
 assert.deepEqual(sessionGroups([], '', now), []);
 assert.equal(sessionGroups([row('x', 1, { created_at: 'invalid' })], '', now)[0].label, '更早');
 const midnight = new Date(2026, 9, 30);
 assert.equal(sessionGroups([row('x', 1, { updated_at: midnight.toISOString() })], '', midnight)[0].label, '今天');
 assert.equal(sessionGroups([row('x', 1, { updated_at: new Date(+midnight - 1).toISOString() })], '', midnight)[0].label, '昨天');
});

test('status labels cover durable and live states', () => {
 const { sessionStatus } = mod.exports;
 for (const status of ['queued', 'running', 'stopping', 'waiting_user', 'waiting_approval', 'needs_review', 'failed', 'interrupted', 'cancelled', 'completed']) {
  assert.notEqual(sessionStatus(status).label, '未开始');
 }
 assert.equal(sessionStatus().label, '未开始');
 assert.equal(sessionStatus('waiting_approval').label, '等待批准');
 assert.equal(sessionStatus('running').spinning, true);
 assert.equal(sessionStatus('failed').tone, 'text-danger');
});

test('sessionSections pins actionable sessions to attention and deduplicates from time groups', () => {
 const { sessionSections, sessionNeedsAttention } = mod.exports;
 const rows = [
  row('done', 30, { status: 'completed' }),
  row('ask', 29, { status: 'waiting_user' }),
  row('approve', 10, { status: 'waiting_approval' }),
  row('review', 5, { status: 'needs_review' }),
 ];
 assert.equal(sessionNeedsAttention('completed'), false);
 assert.equal(sessionNeedsAttention('waiting_user'), true);
 assert.equal(sessionNeedsAttention('needs_review'), true);
 const sections = sessionSections(rows, '', now);
 assert.deepEqual(sections.attention.map(s => s.id), ['ask', 'approve', 'review']);
 assert.deepEqual(sections.pinned, []);
 assert.deepEqual(sections.groups.map(g => [g.label, g.sessions.map(s => s.id)]), [
  ['今天', ['done']],
 ]);
});

test('sessionSections groups pinned sessions separately ordered by pinned_at desc while keeping attention priority', () => {
 const { sessionSections } = mod.exports;
 const rows = [
  row('normal', 30, { status: 'completed' }),
  row('pin-old', 1, { status: 'completed', pinned_at: new Date(2026, 9, 20, 9).toISOString() }),
  row('pin-new', 2, { status: 'completed', pinned_at: new Date(2026, 9, 28, 9).toISOString() }),
  row('pin-ask', 5, { status: 'waiting_user', pinned_at: new Date(2026, 9, 29, 9).toISOString() }),
 ];
 const sections = sessionSections(rows, '', now);
 assert.deepEqual(sections.attention.map(s => s.id), ['pin-ask']);
 assert.deepEqual(sections.pinned.map(s => s.id), ['pin-new', 'pin-old']);
 assert.deepEqual(sections.groups.map(g => [g.label, g.sessions.map(s => s.id)]), [
  ['今天', ['normal']],
 ]);
});

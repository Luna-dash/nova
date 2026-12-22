const { test } = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');
const fs = require('node:fs');
const Module = require('node:module');
const path = require('node:path');
const filename = path.resolve(__dirname, '../src/conversationSync.ts');
const mod = new Module(filename, module);
mod._compile(ts.transpileModule(fs.readFileSync(filename, 'utf8'), {
 compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }
}).outputText, filename);
const { ConversationSync, mergeProjection, applySync } = mod.exports;
const message = id => ({ id, run: 'r', role: 'user', content: String(id), interrupted: false });
const snapshot = (cursor = 10) => ({ session: { id: 's' }, messages: [message(8), message(10)],
 runs: [{ id: 'r', status: 'running' }], calls: [], cursor,
 history: { before: 8, has_more: true }, busy: true, question: null, approval: null, error: null });
const page = (from, to, more = false, extra = {}) => ({ ...snapshot(to), messages: [], runs: [], calls: [],
 reset: false, from_cursor: from, next_cursor: to, has_more: more, ...extra });
const deferred = () => { let resolve; const promise = new Promise(r => { resolve = r; }); return { promise, resolve }; };
const tick = () => new Promise(r => setImmediate(r));

test('session usage is replaced on sync and preserved when older messages load', () => {
 const state = {...snapshot(), usage: {total_tokens: 100}};
 const next = applySync(state, page(10, 10, false, {usage: {total_tokens: 200}}));
 assert.equal(next.usage.total_tokens, 200);
 const older = mergeProjection(next, {messages: [message(1)], runs: [], calls: []}, true);
 assert.equal(older.usage.total_tokens, 200);
});

test('entity patches deduplicate, sort and reject stale/mismatched cursors', () => {
 let state = applySync(snapshot(), page(10, 12, false, { messages: [message(12), message(11), message(10)] }));
 assert.deepEqual(state.messages.map(m => m.id), [8, 10, 11, 12]);
 assert.equal(state.cursor, 12);
 assert.deepEqual(state.history, { before: 8, has_more: true });
 for (const bad of [page(10, 12), page(12, 11), page(12, 12, true), { reset: true },
  page(12, 13, false, { session: { id: 'other' } })]) assert.throws(() => applySync(state, bad));
 state = applySync(state, page(12, 12, false, { busy: false, error: 'ended' }));
 assert.equal(state.busy, false); assert.equal(state.error, 'ended');
});

test('older pages never overwrite live entities and prepend historical runs', () => {
 const state = { ...snapshot(), calls: [{ id: 'c', state: 'succeeded', message_seq: 8, ordinal: 0 }] };
 const result = mergeProjection(state, { messages: [message(1), { ...message(8), content: 'stale' }],
  runs: [{ id: 'old', status: 'completed' }, { id: 'r', status: 'running' }],
  calls: [{ id: 'c', state: 'planned', message_seq: 8, ordinal: 0 }] }, true);
 assert.deepEqual(result.runs.map(r => r.id), ['old', 'r']);
 assert.equal(result.calls[0].state, 'succeeded'); assert.equal(result.messages[1].content, '8');
 assert.equal(result.cursor, 10);
});

test('coalesces notifications and serializes history behind an in-flight refresh', async () => {
 const gate = deferred(); const requests = []; const seen = [];
 let calls = 0, inFlight = 0, maximum = 0;
 const request = async (name, value) => { requests.push(name); maximum = Math.max(maximum, ++inFlight);
  try { return await value; } finally { --inFlight; } };
 const lane = new ConversationSync({ snapshot: () => request('snapshot', snapshot()),
  sync: cursor => request(`sync:${cursor}`, ++calls === 1 ? gate.promise : page(11, 12)),
  history: before => request(`history:${before}`, { messages: [message(1)], runs: [], calls: [], history: { before: 1, has_more: false } })
 }, state => seen.push(state));
 await lane.refresh(); const first = lane.refresh(); await tick();
 assert.equal(lane.refresh(), first); const older = lane.older();
 gate.resolve(page(10, 11, true, { messages: [message(11)] }));
 await Promise.all([first, older]);
 assert.equal(maximum, 1);
 assert.deepEqual(requests, ['snapshot', 'sync:10', 'sync:11', 'history:8']);
 assert.deepEqual(seen.at(-1).messages.map(m => m.id), [1, 8, 10, 11]);
});

test('transport failure reconciles on next refresh without replaying actions', async () => {
 let snaps = 0, fail = true; const seen = [];
 const lane = new ConversationSync({ snapshot: async () => snapshot(++snaps === 1 ? 10 : 20),
  sync: async cursor => { if (fail) { fail = false; throw new Error('offline'); } return page(cursor, cursor); },
  history: async () => { throw new Error('unused'); }
 }, state => seen.push(state));
 await lane.refresh(); await assert.rejects(lane.refresh(), /offline/);
 assert.equal(seen.at(-1).cursor, 10);
 await lane.refresh(); assert.equal(snaps, 2); assert.equal(seen.at(-1).cursor, 20);
 await lane.refresh(); assert.equal(snaps, 2);
});

test('server reset reconciles; late responses after session switch are ignored', async () => {
 let snaps = 0; const seen = []; const gate = deferred();
 const lane = new ConversationSync({ snapshot: async () => snapshot(++snaps * 10),
  sync: async () => ({ reset: true }), history: async () => gate.promise }, s => seen.push(s));
 await lane.refresh(); await lane.refresh(); assert.equal(snaps, 2); assert.equal(seen.at(-1).cursor, 20);
 const older = lane.older(); await tick(); lane.stop();
 gate.resolve({ messages: [message(1)], runs: [], calls: [], history: { before: 1, has_more: false } });
 await older; assert.equal(seen.length, 2);
 const slow = deferred(); const switched = new ConversationSync({ snapshot: () => slow.promise }, () => assert.fail('late publish'));
 const pending = switched.refresh(); await tick(); switched.stop(); slow.resolve(snapshot()); await pending;
});

test('catch-up bursts exceeding 8 pages reschedule automatically without starving older()', async () => {
 const order = []; const seen = [];
 const totalPages = 10;
 const lane = new ConversationSync({
  snapshot: async () => snapshot(0),
  sync: async cursor => {
   order.push(`sync:${cursor}`);
   const next = cursor + 1;
   return page(cursor, next, next < totalPages, { messages: [message(next)] });
  },
  history: async before => {
   order.push(`history:${before}`);
   return { messages: [message(0)], runs: [], calls: [], history: { before: 0, has_more: false } };
  },
 }, s => seen.push(s));
 await lane.refresh();
 const burst = lane.refresh();
 const older = lane.older();
 await Promise.all([burst, older]);
 // Wait for the rescheduled setTimeout(0) tail catch-up to drain pages 8..10.
 await new Promise(r => setTimeout(r, 20));
 assert.equal(seen.at(-1).cursor, totalPages);
 const histIdx = order.indexOf('history:8');
 assert.ok(histIdx > 0 && histIdx < order.length - 1, `expected older() between batches, got ${order.join(',')}`);
});

test('sync failure clears dirty without spurious retry; tail batch respects stop() and forwards errors', async () => {
 // 1. Error while a coalesced refresh marked dirty must NOT fire a spurious immediate retry.
 let syncCalls = 0;
 let snapCalls = 0;
 const failGate = deferred();
 const failLane = new ConversationSync({
  snapshot: async () => snapshot(++snapCalls),
  sync: async () => { syncCalls++; await failGate.promise; throw new Error('session_deleted: 会话已删除'); },
  history: async () => ({ messages: [], runs: [], calls: [], history: { before: null, has_more: false } }),
 }, () => {});
 await failLane.refresh();
 assert.equal(snapCalls, 1);
 const p1 = failLane.refresh();
 failLane.refresh(); // sets dirty = true while p1 is in flight
 failGate.resolve();
 await assert.rejects(p1, /session_deleted/);
 await new Promise(r => setTimeout(r, 20));
 assert.equal(syncCalls, 1);
 assert.equal(snapCalls, 1);

 // 2. stop() cancels a pending tail-batch reschedule timer.
 let tailSyncs = 0;
 const stopLane = new ConversationSync({
  snapshot: async () => snapshot(0),
  sync: async cursor => { tailSyncs++; return page(cursor, cursor + 1, cursor + 1 < 12); },
  history: async () => ({ messages: [], runs: [], calls: [], history: { before: null, has_more: false } }),
 }, () => {});
 await stopLane.refresh();
 await stopLane.refresh();
 assert.equal(tailSyncs, 8);
 stopLane.stop();
 await new Promise(r => setTimeout(r, 20));
 assert.equal(tailSyncs, 8);

 // 3. Errors thrown during the rescheduled tail batch (pages 9+) invoke onError instead of being swallowed.
 const reported = [];
 const errLane = new ConversationSync({
  snapshot: async () => snapshot(0),
  sync: async cursor => {
   if (cursor >= 8) throw new Error('session_deleted: 会话已删除');
   return page(cursor, cursor + 1, true);
  },
  history: async () => ({ messages: [], runs: [], calls: [], history: { before: null, has_more: false } }),
 }, () => {}, err => reported.push(String(err)));
 await errLane.refresh();
 await errLane.refresh();
 await new Promise(r => setTimeout(r, 20));
 assert.equal(reported.length, 1);
 assert.match(reported[0], /session_deleted/);
});

test('publish metadata distinguishes authoritative refresh from older history pagination', async () => {
 const events = [];
 const lane = new ConversationSync({
  snapshot: async () => snapshot(10),
  sync: async cursor => page(cursor, cursor + 1, false, { messages: [message(cursor + 1)], live: null, busy: false }),
  history: async before => ({
   messages: [message(before - 1)],
   runs: [],
   calls: [],
   history: { before: before - 1, has_more: before > 2 },
  }),
 }, (state, meta) => events.push({ kind: meta.kind, cursor: state.cursor, ids: state.messages.map(m => m.id) }));

 await lane.refresh();
 await lane.older();
 await lane.older();
 await lane.refresh();

 assert.deepEqual(events.map(e => e.kind), ['refresh', 'history', 'history', 'refresh']);
 assert.deepEqual(events[1].ids, [7, 8, 10]);
 assert.deepEqual(events[2].ids, [6, 7, 8, 10]);
 assert.deepEqual(events[3].ids, [6, 7, 8, 10, 11]);
});

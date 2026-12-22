const { test, beforeEach } = require('node:test');
beforeEach(() => {
 const values = new Map();
 global.localStorage = { getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, value), removeItem: key => values.delete(key) };
 global.crypto = require('node:crypto').webcrypto;
});
const assert = require('node:assert/strict');
const ts = require('typescript');
const fs = require('node:fs');
const Module = require('node:module');
const path = require('node:path');
function load(relative, react) {
 const filename = path.resolve(__dirname, relative);
 const mod = new Module(filename, module);
 mod.filename = filename; mod.paths = Module._nodeModulePaths(path.dirname(filename));
 const original = mod.require.bind(mod);
 mod.require = name => name === 'react' && react ? react : original(name);
 mod._compile(ts.transpileModule(fs.readFileSync(filename, 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
 }).outputText, filename);
 return mod.exports;
}
const { composerDraftReducer: reduce, readStoredDrafts } = load('../src/composerDrafts.ts');
const { sendMessage, clearPendingSubmission, listUncertainPendingSubmissions, subscribePendingSubmissions, SendDeliveryError } = load('../src/sendMessage.ts');
const {
 createSessionNavigationTracker,
 createNewSessionAdoptedHandler,
 selectUncertainDeliveryNotice,
 selectSendErrorNotice,
 setSessionSendError,
 clearSessionSendError,
 setSessionDeliveryStatus,
 clearSessionDeliveryStatus,
 transferSessionDeliveryStatus,
 selectSessionDeliveryStatus,
} = load('../src/navigationModel.ts');
const image = key => ({ key, name: `${key}.png`, url: 'data:image/png;base64,YQ==' });
const empty = () => ({ drafts: {}, images: {} });
// Minimal hook scheduler: persistent slots and deferred effects, exercising the
// production hook without adding a DOM dependency. Native UI is a separate gate.
function harness() {
 const slots = []; let cursor = 0; let effects = [];
 const react = {
  useState(initial) { const i = cursor++; if (!(i in slots)) slots[i] = typeof initial === 'function' ? initial() : initial; return [slots[i], value => { slots[i] = value; }]; },
  useRef(initial) { const i = cursor++; if (!(i in slots)) slots[i] = { current: initial }; return slots[i]; },
  useEffect(fn) { effects.push(fn); },
 };
 const { useComposerDrafts } = load('../src/composerDrafts.ts', react);
 return session => { cursor = 0; effects = []; const hook = useComposerDrafts(session); effects.forEach(fn => fn()); return hook; };
}
const request = (overrides = {}) => ({ session: '', workspace: ' C:/work ', selection: { profile: 'chosen', effort: 'high' }, text: 'hello', images: [image('one')], mode: 'send', ...overrides });

test('migration moves text and images atomically without mutating the source', () => {
 const state = { drafts: { __new__: 'hello', other: 'keep' }, images: { __new__: [image('one')] } };
 const next = reduce(state, { type: 'move', from: '__new__', to: 'created' });
 assert.equal(next.drafts.created, 'hello'); assert.deepEqual(next.images.created, [image('one')]);
 assert.equal(next.drafts.__new__, undefined); assert.equal(next.images.__new__, undefined);
 assert.equal(next.drafts.other, 'keep'); assert.equal(state.drafts.__new__, 'hello');
 assert.throws(() => reduce(next, { type: 'move', from: 'created', to: 'other' }), /已有草稿/);
});

test('accepted cleanup preserves later text, images and unrelated sessions', () => {
 const state = { drafts: { s: 'edited', other: 'keep' }, images: { s: [image('one'), image('later')] } };
 const next = reduce(state, { type: 'sent', key: 's', text: 'hello', imageKeys: ['one'] });
 assert.equal(next.drafts.s, 'edited'); assert.equal(next.drafts.other, 'keep');
 assert.deepEqual(next.images.s.map(i => i.key), ['later']);
 assert.equal(reduce(next, { type: 'sent', key: 's', text: 'edited', imageKeys: [] }).drafts.s, '');
});

test('stored draft parsing tolerates corrupt data and rejects non-string entries', () => {
 const previous = global.localStorage;
 try {
  for (const value of ['null', '[]', '42', '{broken']) {
   global.localStorage = { getItem: () => value }; assert.deepEqual(readStoredDrafts(), {});
  }
  global.localStorage = { getItem: () => '{"s":"keep","bad":12}' };
  assert.deepEqual(readStoredDrafts(), { s: 'keep' });
  global.localStorage = { getItem() { throw Error('denied'); } }; assert.deepEqual(readStoredDrafts(), {});
 } finally { if (previous === undefined) delete global.localStorage; else global.localStorage = previous; }
});

test('late picker/clipboard callbacks follow migration, not the next new draft', () => {
 const render = harness(); const initial = render(''); initial.setText('hello');
 const beforeCreate = render(''); const target = beforeCreate.captureTarget();
 beforeCreate.move('created', target);
 const nextNew = render(''); nextNew.setText('next draft');
 // Picker callback may only invoke captureTarget after its await has completed.
 beforeCreate.addImages([image('late')], beforeCreate.captureTarget());
 assert.equal(render('created').text, 'hello');
 assert.deepEqual(render('created').images.map(i => i.key), ['late']);
 assert.equal(render('').text, 'next draft'); assert.equal(render('').images.length, 0);
});

test('same-tick attachment completions use latest limit and failures are atomic', () => {
 const render = harness(); const hook = render('s'); const target = hook.captureTarget();
 hook.addImages(Array.from({ length: 7 }, (_, i) => image(String(i))), target);
 hook.addImages([image('eighth')], target);
 assert.throws(() => hook.addImages([image('ninth')], target), /最多8个附件/);
 assert.equal(render('s').images.length, 8);
 assert.equal(render('other').images.length, 0);
 hook.removeImage('eighth'); assert.equal(render('s').images.length, 7);
});

for (const failure of ['sessions.create', 'list', 'sessions.attach', 'sessions.send', 'rejected']) {
 test(`${failure} failure retains draft at the correct owner and retry uses existing session`, async () => {
  const render = harness(); let hook = render(''); hook.setText('hello');
  hook.addImages([image('one')], hook.captureTarget()); hook = render('');
  let selected = ''; const calls = [];
  const bridge = {
   async call(command) {
    calls.push(command);
    if (command === failure) throw Error(`failed ${command}`);
    if (command === 'bridge.receipt') return { found: false, result: null };
    if (command === 'sessions.create') return { session: { id: 'created' } };
    if (command === 'sessions.attach') { assert.equal(selected, 'created'); assert.equal(render(selected).text, 'hello'); return { id: 'attachment' }; }
    return { accepted: failure !== 'rejected' };
   },
  };
  const target = hook.captureTarget();
  await assert.rejects(sendMessage(request(), bridge,
   async id => { hook.move(id, target); selected = id; if (failure === 'list') throw Error('failed list'); },
   () => hook.sent('hello', ['one'], target)));
  assert.equal(selected, failure === 'sessions.create' ? '' : 'created');
  assert.equal(render(selected).text, 'hello'); assert.equal(render(selected).images.length, 1);
  const retryCalls = [];
  await sendMessage(request({ session: selected }), {
   async call(command) {
    retryCalls.push(command);
    if (command === 'bridge.receipt') return { found: false, result: null };
    return command === 'sessions.create' ? { session: { id: 'retry' } } : command === 'sessions.attach' ? { id: 'attachment' } : { accepted: true };
   },
  }, id => { hook.move(id, target); selected = id; }, () => hook.sent('hello', ['one'], target));
  assert.equal(retryCalls.includes('sessions.create'), failure === 'sessions.create');
  assert.equal(render(selected).text, ''); assert.equal(render(selected).images.length, 0);
 });
}

for (const mode of ['send', 'queue', 'steer']) {
 test(`${mode} preserves request fields and reference-vs-clipboard attachment semantics`, async () => {
  const calls = []; let accepted = 0;
  const local = { ...image('local'), path: 'C:/image.png', sha256: 'digest' };
  const id = await sendMessage(request({ mode, images: [local, image('clipboard')] }), {
   async call(command, args, opts) {
    calls.push([command, args, opts]);
    return command === 'sessions.create' ? { session: { id: 'created' } } : command === 'sessions.attach' ? { id: `a${calls.length}` } : { accepted: true };
   },
  }, id => calls.push(['moved', id]), () => accepted++);
  assert.equal(id, 'created'); assert.equal(accepted, 1);
  const normalized = [];
  for (const [command, args, opts] of calls) {
   if (command !== 'moved') {
    assert.equal(typeof opts?.idempotencyKey, 'string');
    normalized.push([command, args]);
   } else {
    normalized.push([command, args]);
   }
  }
  assert.deepEqual(normalized, [
   ['sessions.create', { workspace: 'C:/work', profile: 'chosen', effort: 'high' }], ['moved', 'created'],
   ['sessions.attach', { session: 'created', path: 'C:/image.png', sha256: 'digest' }],
   ['sessions.attach', { session: 'created', name: 'clipboard.png', data: 'YQ==' }],
   ['sessions.send', { session: 'created', text: 'hello', mode, attachments: ['a3', 'a4'] }],
  ]);
 });
}

test('branched session document draft reuses existing artifact_id without re-uploading bytes', async () => {
 const calls = [];
 const doc = { key: 'branched-doc', artifact_id: 'att_0123456789abcdef0123456789abcdef', name: 'spec.pdf', kind: 'document', url: '' };
 await sendMessage(request({ session: 'child', images: [doc] }), {
  async call(command, args) {
   calls.push([command, args]);
   return { accepted: true };
  },
 }, () => assert.fail('must not create'), () => {});
 assert.equal(calls.length, 1);
 assert.equal(calls[0][0], 'sessions.send');
 assert.deepEqual(calls[0][1].attachments, ['att_0123456789abcdef0123456789abcdef']);
});

test('editing and adding images during send survives successful acceptance and session switch', async () => {
 const render = harness(); let hook = render('s'); hook.setText('hello'); hook.addImages([image('one')], hook.captureTarget()); hook = render('s');
 let resolve; const gate = new Promise(r => { resolve = r; }); const target = hook.captureTarget();
 const sending = sendMessage(request({ session: 's' }), {
  async call(command) { return command === 'sessions.attach' ? { id: 'attachment' } : gate; },
 }, () => assert.fail('must not create'), () => hook.sent('hello', ['one'], target));
 hook.setText('later'); hook.addImages([image('later')], target);
 render('other').setText('other'); resolve({ accepted: true }); await sending;
 assert.equal(render('s').text, 'later'); assert.deepEqual(render('s').images.map(i => i.key), ['later']);
 assert.equal(render('other').text, 'other');
});

for (const lost of ['sessions.create', 'sessions.attach', 'sessions.send']) {
 test(`lost ${lost} reply is resolved from durable receipt without replay`, async () => {
  const receipts = new Map(); const calls = []; const statuses = []; let accepted = 0;
  await sendMessage(request(), {
   async call(op, args, opts) {
    calls.push(op);
    if (op === 'bridge.receipt') return { found: receipts.has(args.idempotency_key), result: receipts.get(args.idempotency_key) };
    const result = op === 'sessions.create' ? { session: { id: 's' } } : op === 'sessions.attach' ? { id: 'a' } : { accepted: true };
    receipts.set(opts.idempotencyKey, result);
    if (op === lost) throw Error('reply lost');
    return result;
   },
  }, () => {}, () => accepted++, message => statuses.push(message));
  assert.equal(accepted, 1);
  assert.equal(calls.filter(op => op === lost).length, 1);
  assert.ok(statuses.includes('正在确认是否送达…'));
  assert.deepEqual(JSON.parse(localStorage.getItem('nova-pending-submissions-v1')), {});
 });
}

test('unreachable receipt stays pending across reload; changed draft is not sent or cleared', async () => {
 let sends = 0; const receipts = new Map();
 const req = request({ session: 's', images: [] });
 await assert.rejects(sendMessage(req, {
  async call(op, _args, opts) {
   if (op === 'sessions.send') { sends++; receipts.set(opts.idempotencyKey, { accepted: true }); }
   throw Error('offline');
  },
 }, () => {}, () => assert.fail('unknown acceptance')), /无法确认/);
 const { sendMessage: reloaded } = load('../src/sendMessage.ts');
 let cleared;
 const id = await reloaded({ ...req, text: 'new edit' }, {
  async call(op, args) {
   assert.equal(op, 'bridge.receipt'); return { found: true, result: receipts.get(args.idempotency_key) };
  },
 }, () => {}, (text, keys) => { cleared = [text, keys]; });
 assert.equal(id, 's'); assert.equal(sends, 1); assert.deepEqual(cleared, ['hello', []]);
});

test('confirmed absent receipt retries with the original submission id', async () => {
 const ids = []; const req = request({ session: 's', images: [] });
 await assert.rejects(sendMessage(req, {
  async call(op, _args, opts) {
   if (op === 'bridge.receipt') return { found: false };
   ids.push(opts.idempotencyKey); throw Error('not sent');
  },
 }, () => {}, () => {}), /not sent/);
 await sendMessage(req, {
  async call(op, _args, opts) {
   if (op === 'bridge.receipt') return { found: false };
   ids.push(opts.idempotencyKey); return { accepted: true };
  },
 }, () => {}, () => {});
 assert.equal(ids.length, 2); assert.equal(ids[0], ids[1]);
});

test('journal persistence failure prevents transport', async () => {
 localStorage.setItem = () => { throw Error('storage full'); };
 await assert.rejects(sendMessage(request(), { call: () => assert.fail('must not send') }, () => {}, () => {}), /storage full/);
});

test('edit revision protects ABA text edits during async send acknowledgement and survives move', () => {
 const render = harness();
 let hook = render('');
 hook.setText('A');
 hook = render('');
 const target = hook.captureTarget();
 const revAtSend = hook.revision;
 // Migrate __new__ -> created while send is in flight.
 hook.move('created', target);
 // User edits A -> B -> A before ACK arrives.
 hook = render('created');
 hook.setText('B');
 hook = render('created');
 hook.setText('A');
 hook = render('created');
 assert.notEqual(hook.revision, revAtSend);
 // Old ACK arrives with revAtSend: MUST NOT clear the newly re-typed 'A'!
 hook.sent('A', [], target, revAtSend);
 assert.equal(render('created').text, 'A');
 // Sending again without edits (matching revision) clears cleanly.
 const currentHook = render('created');
 currentHook.sent('A', [], target, currentHook.revision);
 assert.equal(render('created').text, '');
});

test('6A-01: list refresh failure decouples from draft migration and frees __new__ across workspaces and reload', async () => {
 const render = harness();
 let selected = '';
 const nav = createSessionNavigationTracker('', next => { selected = next; });
 const receipts = new Map();
 const sentBySession = new Map();
 let createCount = 0;
 let failSendOnce = true;

 const bridge = {
  async call(op, args, opts) {
   if (op === 'bridge.receipt') {
    const found = receipts.has(args.idempotency_key);
    return { found, result: found ? receipts.get(args.idempotency_key) : null };
   }
   if (op === 'sessions.snapshot') return { session: { id: args.session } };
   if (op === 'sessions.create') {
    if (receipts.has(opts.idempotencyKey)) return receipts.get(opts.idempotencyKey);
    const id = `sess-${++createCount}`;
    const snap = { session: { id, workspace: args.workspace } };
    receipts.set(opts.idempotencyKey, snap);
    return snap;
   }
   if (op === 'sessions.attach') return { id: `att-${args.session}` };
   if (op === 'sessions.send') {
    if (failSendOnce) {
     failSendOnce = false;
     throw Error('transient send failure');
    }
    sentBySession.set(args.session, (sentBySession.get(args.session) ?? 0) + 1);
    const res = { accepted: true };
    receipts.set(opts.idempotencyKey, res);
    return res;
   }
   throw Error(`unexpected op ${op}`);
  },
 };

 // 1. Start new session in work-a; list refresh fails AND send fails so sess-1 keeps its draft & pending record.
 let hook = render('');
 hook.setText('task-a');
 hook.addImages([image('img-a')], hook.captureTarget());
 hook = render('');
 const targetA = hook.captureTarget();
 const revA = hook.revision;
 const startEpochA = nav.epoch();
 let settledA = 0;

 await assert.rejects(sendMessage(
  request({ session: '', workspace: 'C:/work-a', text: 'task-a', images: hook.images }),
  bridge,
  createNewSessionAdoptedHandler({
   moveDraft: id => hook.move(id, targetA),
   navigation: nav,
   startEpoch: startEpochA,
   refreshSessions: async () => { throw Error('list refresh failed'); },
   onCreateSettled: () => { settledA += 1; },
  }),
  (text, keys) => hook.sent(text, keys, targetA, revA),
 ), /transient send failure/);

 // List failure did NOT block migration, settlement, navigation, or __new__ release.
 assert.equal(settledA, 1);
 assert.equal(selected, 'sess-1');
 assert.equal(render('sess-1').text, 'task-a');
 assert.equal(render('sess-1').images.length, 1);
 assert.equal(render('').text, '');
 const journalAfterA = JSON.parse(localStorage.getItem('nova-pending-submissions-v1'));
 assert.equal('__new__' in journalAfterA, false);
 assert.equal(journalAfterA['sess-1'].session, 'sess-1');

 // 2. Click New Session and submit in a different workspace while sess-1 still has its draft.
 nav.navigate('');
 let hookB = render('');
 hookB.setText('task-b');
 hookB = render('');
 const targetB = hookB.captureTarget();
 const revB = hookB.revision;
 const startEpochB = nav.epoch();

 const idB = await sendMessage(
  request({ session: '', workspace: 'C:/work-b', text: 'task-b', images: [] }),
  bridge,
  createNewSessionAdoptedHandler({
   moveDraft: id => hookB.move(id, targetB),
   navigation: nav,
   startEpoch: startEpochB,
   refreshSessions: async () => { throw Error('list still failing'); },
  }),
  (text, keys) => hookB.sent(text, keys, targetB, revB),
 );

 assert.equal(idB, 'sess-2');
 assert.equal(selected, 'sess-2');
 assert.equal(render('sess-2').text, '');
 assert.equal(render('sess-1').text, 'task-a');
 assert.equal(sentBySession.get('sess-2'), 1);

 // 3. Simulate reload preserving localStorage: retrying sess-1 recovers cleanly without recreating.
 const { sendMessage: reloadedSend } = load('../src/sendMessage.ts');
 const hookAReload = render('sess-1');
 const targetAReload = hookAReload.captureTarget();
 const idARetry = await reloadedSend(
  request({ session: 'sess-1', workspace: 'C:/work-a', text: 'task-a', images: hookAReload.images }),
  bridge,
  () => assert.fail('existing session must not call created'),
  (text, keys) => hookAReload.sent(text, keys, targetAReload, hookAReload.revision),
 );
 assert.equal(idARetry, 'sess-1');
 assert.equal(createCount, 2);
 assert.equal(sentBySession.get('sess-1'), 1);
 assert.equal(render('sess-1').text, '');
 assert.deepEqual(JSON.parse(localStorage.getItem('nova-pending-submissions-v1')), {});
});

test('6A-01 deep: lost create reply before migration never hijacks a different workspace on retry', async () => {
 const render = harness();
 const receipts = new Map();
 const createdWorkspaces = [];
 let offline = true;

 const bridge = {
  async call(op, args, opts) {
   if (op === 'bridge.receipt') {
    if (offline) throw Error('offline');
    const found = receipts.has(args.idempotency_key);
    return { found, result: found ? receipts.get(args.idempotency_key) : null };
   }
   if (op === 'sessions.snapshot') return { session: { id: args.session } };
   if (op === 'sessions.create') {
    const id = `sess-${createdWorkspaces.length + 1}`;
    createdWorkspaces.push([id, args.workspace]);
    const snap = { session: { id, workspace: args.workspace } };
    receipts.set(opts.idempotencyKey, snap);
    if (offline) throw Error('reply lost');
    return snap;
   }
   return { accepted: true };
  },
 };

 let hook = render('');
 hook.setText('for work-a');
 hook = render('');
 await assert.rejects(
  sendMessage(request({ session: '', workspace: 'C:/work-a', text: 'for work-a', images: [] }), bridge, () => {}, () => {}),
  /无法确认/,
 );

 // Reconnect after reload; user switches to C:/work-b and writes a new draft.
 offline = false;
 const { sendMessage: reloadedSend } = load('../src/sendMessage.ts');
 hook = render('');
 hook.setText('for work-b');
 hook = render('');
 const target = hook.captureTarget();
 const movedTo = [];
 const id = await reloadedSend(
  request({ session: '', workspace: 'C:/work-b', text: 'for work-b', images: [] }),
  bridge,
  createdId => { movedTo.push(createdId); hook.move(createdId, target); },
  (text, keys) => hook.sent(text, keys, target, hook.revision),
 );

 assert.equal(id, 'sess-2');
 assert.deepEqual(movedTo, ['sess-2']);
 assert.deepEqual(createdWorkspaces, [['sess-1', 'C:/work-a'], ['sess-2', 'C:/work-b']]);
 assert.equal(render('sess-1').text, '');
 assert.equal(render('sess-2').text, '');
});

test('6A-01 deep: deleted old created session is never recovered for edited or identical retry on __new__', async () => {
 for (const edited of [true, false]) {
  localStorage.removeItem('nova-pending-submissions-v1');
  localStorage.removeItem('nova-drafts');
  const render = harness();
  const receipts = new Map();
  let offline = true;
  let creates = 0;

  const bridge = {
   async call(op, args, opts) {
    if (op === 'bridge.receipt') {
     if (offline) throw Error('offline');
     const found = receipts.has(args.idempotency_key);
     return { found, result: found ? receipts.get(args.idempotency_key) : null };
    }
    if (op === 'sessions.snapshot') {
     if (args.session === 'sess-1') {
      const err = new Error('session_deleted: 会话已删除');
      err.code = 'session/deleted';
      throw err;
     }
     return { session: { id: args.session } };
    }
    if (op === 'sessions.create') {
     const id = `sess-${++creates}`;
     const snap = { session: { id, workspace: args.workspace } };
     receipts.set(opts.idempotencyKey, snap);
     if (offline) throw Error('reply lost');
     return snap;
    }
    return { accepted: true };
   },
  };

  let hook = render('');
  hook.setText('hello');
  hook = render('');
  await assert.rejects(
   sendMessage(request({ session: '', workspace: 'C:/work-a', text: 'hello', images: [] }), bridge, () => {}, () => {}),
   /无法确认/,
  );

  offline = false;
  if (edited) {
   hook = render('');
   hook.setText('hello edited');
  }
  hook = render('');
  const target = hook.captureTarget();
  const movedTo = [];
  const id = await sendMessage(
   request({ session: '', workspace: 'C:/work-a', text: hook.text, images: [] }),
   bridge,
   createdId => { movedTo.push(createdId); hook.move(createdId, target); },
   (text, keys) => hook.sent(text, keys, target, hook.revision),
  );

  assert.equal(id, 'sess-2');
  assert.deepEqual(movedTo, ['sess-2']);
  assert.equal(render('sess-1').text, '');
  assert.equal(render('sess-2').text, '');
 }
});

test('6A-01 deep: occupied old created session unlocks __new__ instead of deadlocking permanently', async () => {
 const render = harness();
 const receipts = new Map();
 let offline = true;
 let creates = 0;

 const bridge = {
  async call(op, args, opts) {
   if (op === 'bridge.receipt') {
    if (offline) throw Error('offline');
    const found = receipts.has(args.idempotency_key);
    return { found, result: found ? receipts.get(args.idempotency_key) : null };
   }
   if (op === 'sessions.snapshot') return { session: { id: args.session } };
   if (op === 'sessions.create') {
    const id = `sess-${++creates}`;
    const snap = { session: { id, workspace: args.workspace } };
    receipts.set(opts.idempotencyKey, snap);
    if (offline) throw Error('reply lost');
    return snap;
   }
   return { accepted: true };
  },
 };

 let hook = render('');
 hook.setText('first');
 hook = render('');
 await assert.rejects(
  sendMessage(request({ session: '', workspace: 'C:/work-a', text: 'first', images: [] }), bridge, () => {}, () => {}),
  /无法确认/,
 );

 // User manually edits sess-1, then returns to __new__ and edits text in same workspace.
 render('sess-1').setText('existing draft in sess-1');
 offline = false;
 hook = render('');
 hook.setText('second');
 hook = render('');
 const target1 = hook.captureTarget();
 await assert.rejects(
  sendMessage(
   request({ session: '', workspace: 'C:/work-a', text: 'second', images: [] }),
   bridge,
   createdId => hook.move(createdId, target1),
   () => assert.fail('must not clear'),
  ),
  /已解除新建锁定/,
 );
 // __new__ journal was cleared while sess-1 draft remained untouched.
 assert.equal(render('sess-1').text, 'existing draft in sess-1');
 assert.equal(render('').text, 'second');
 assert.equal('__new__' in JSON.parse(localStorage.getItem('nova-pending-submissions-v1')), false);

 // Next submit on __new__ succeeds cleanly into sess-2.
 hook = render('');
 const target2 = hook.captureTarget();
 const id2 = await sendMessage(
  request({ session: '', workspace: 'C:/work-a', text: 'second', images: [] }),
  bridge,
  createdId => hook.move(createdId, target2),
  (text, keys) => hook.sent(text, keys, target2, hook.revision),
 );
 assert.equal(id2, 'sess-2');
 assert.equal(render('sess-1').text, 'existing draft in sess-1');
 assert.equal(render('sess-2').text, '');
});

test('6A-01 deep: stale legacy __new__ entry with accepted send receipt never swallows a different new draft', async () => {
 const render = harness();
 // Legacy pre-fix journal residue where __new__ kept session: '' while p-old-send was accepted on sess-old.
 localStorage.setItem('nova-pending-submissions-v1', JSON.stringify({
  __new__: {
   id: 'p-old',
   session: '',
   signature: JSON.stringify(['C:/work-a', null, '', 'old-msg', 'send', []]),
   text: 'old-msg',
   imageKeys: [],
  },
 }));
 const receipts = new Map([['p-old-send', { accepted: true }]]);
 let createdCalls = 0;
 let sentCount = 0;
 const bridge = {
  async call(op, args) {
   if (op === 'bridge.receipt') {
    const found = receipts.has(args.idempotency_key);
    return { found, result: found ? receipts.get(args.idempotency_key) : null };
   }
   if (op === 'sessions.create') return { session: { id: 'sess-fresh' } };
   if (op === 'sessions.send') { sentCount += 1; return { accepted: true }; }
   throw Error(`unexpected ${op}`);
  },
 };

 let hook = render('');
 hook.setText('brand-new-msg');
 hook = render('');
 const target = hook.captureTarget();
 await assert.rejects(
  sendMessage(
   request({ session: '', workspace: 'C:/work-b', text: 'brand-new-msg', images: [] }),
   bridge,
   () => { createdCalls += 1; },
   () => assert.fail('must not clear brand-new draft'),
  ),
  /上次新建会话的消息已确认送达/,
 );
 assert.equal(createdCalls, 0);
 assert.equal(render('').text, 'brand-new-msg');
 assert.equal('__new__' in JSON.parse(localStorage.getItem('nova-pending-submissions-v1')), false);

 // Subsequent send now delivers brand-new-msg to sess-fresh.
 hook = render('');
 const target2 = hook.captureTarget();
 const id = await sendMessage(
  request({ session: '', workspace: 'C:/work-b', text: 'brand-new-msg', images: [] }),
  bridge,
  createdId => hook.move(createdId, target2),
  (text, keys) => hook.sent(text, keys, target2, hook.revision),
 );
 assert.equal(id, 'sess-fresh');
 assert.equal(sentCount, 1);
 assert.equal(render('sess-fresh').text, '');
});

test('6A-02: async session creation respects navigation to B, re-clicking New Session, post-create switch, and stay', async () => {
 const deferred = () => { let resolve; const promise = new Promise(r => { resolve = r; }); return { promise, resolve }; };

 // Case 1: User switches to B BEFORE sessions.create returns -> stays on B, A sent once, B draft preserved.
 {
  localStorage.removeItem('nova-pending-submissions-v1');
  localStorage.removeItem('nova-drafts');
  const render = harness();
  let selected = '';
  const nav = createSessionNavigationTracker('', next => { selected = next; });
  render('sess-b').setText('draft-b');
  let hook = render('');
  hook.setText('msg-a');
  hook = render('');
  const targetA = hook.captureTarget();
  const revA = hook.revision;
  const startEpoch = nav.epoch();
  const createGate = deferred();
  const sends = [];

  const inFlight = sendMessage(
   request({ session: '', workspace: 'C:/work-a', text: 'msg-a', images: [] }),
   {
    async call(op, args) {
     if (op === 'sessions.create') return await createGate.promise;
     if (op === 'sessions.send') { sends.push(args.session); return { accepted: true }; }
     return { found: false, result: null };
    },
   },
   createNewSessionAdoptedHandler({
    moveDraft: id => hook.move(id, targetA),
    navigation: nav,
    startEpoch,
    refreshSessions: async () => {},
   }),
   (text, keys) => hook.sent(text, keys, targetA, revA),
  );

  // User switches to sess-b while create is still pending.
  nav.navigate('sess-b');
  createGate.resolve({ session: { id: 'sess-a' } });
  const id = await inFlight;
  assert.equal(id, 'sess-a');
  assert.equal(selected, 'sess-b');
  assert.equal(nav.current(), 'sess-b');
  assert.deepEqual(sends, ['sess-a']);
  assert.equal(render('sess-b').text, 'draft-b');
  assert.equal(render('sess-a').text, '');
 }

 // Case 2: User clicks New Session (newDraft -> '') BEFORE sessions.create returns -> stays on '' (not pulled to A).
 {
  localStorage.removeItem('nova-pending-submissions-v1');
  localStorage.removeItem('nova-drafts');
  const render = harness();
  let selected = '';
  const nav = createSessionNavigationTracker('', next => { selected = next; });
  let hook = render('');
  hook.setText('msg-a');
  hook = render('');
  const targetA = hook.captureTarget();
  const revA = hook.revision;
  const startEpoch = nav.epoch();
  const createGate = deferred();
  let createSettled = false;
  const sends = [];

  const inFlight = sendMessage(
   request({ session: '', workspace: 'C:/work-a', text: 'msg-a', images: [] }),
   {
    async call(op, args) {
     if (op === 'sessions.create') return await createGate.promise;
     if (op === 'sessions.send') { sends.push(args.session); return { accepted: true }; }
     return { found: false, result: null };
    },
   },
   createNewSessionAdoptedHandler({
    moveDraft: id => hook.move(id, targetA),
    navigation: nav,
    startEpoch,
    refreshSessions: async () => {},
    onCreateSettled: () => { createSettled = true; },
   }),
   (text, keys) => hook.sent(text, keys, targetA, revA),
  );

  // User clicks New Session while create is still pending.
  nav.navigate('');
  createGate.resolve({ session: { id: 'sess-a' } });
  await inFlight;
  assert.equal(createSettled, true);
  assert.equal(selected, '');
  assert.equal(nav.current(), '');
  assert.deepEqual(sends, ['sess-a']);
  assert.equal(render('').text, '');
  assert.equal(render('sess-a').text, '');
 }

 // Case 3: Create completes (selects A), THEN user switches to B during sessions.send -> stays on B.
 {
  localStorage.removeItem('nova-pending-submissions-v1');
  localStorage.removeItem('nova-drafts');
  const render = harness();
  let selected = '';
  const nav = createSessionNavigationTracker('', next => { selected = next; });
  render('sess-b').setText('draft-b');
  let hook = render('');
  hook.setText('msg-a');
  hook = render('');
  const targetA = hook.captureTarget();
  const revA = hook.revision;
  const startEpoch = nav.epoch();
  const sendGate = deferred();
  const sends = [];

  const inFlight = sendMessage(
   request({ session: '', workspace: 'C:/work-a', text: 'msg-a', images: [] }),
   {
    async call(op, args) {
     if (op === 'sessions.create') return { session: { id: 'sess-a' } };
     if (op === 'sessions.send') { sends.push(args.session); return await sendGate.promise; }
     return { found: false, result: null };
    },
   },
   createNewSessionAdoptedHandler({
    moveDraft: id => hook.move(id, targetA),
    navigation: nav,
    startEpoch,
    refreshSessions: async () => {},
   }),
   (text, keys) => hook.sent(text, keys, targetA, revA),
  );

  // Wait for create to finish and adopt sess-a, then user switches to sess-b.
  await new Promise(r => setImmediate(r));
  assert.equal(selected, 'sess-a');
  nav.navigate('sess-b');
  sendGate.resolve({ accepted: true });
  await inFlight;
  assert.equal(selected, 'sess-b');
  assert.deepEqual(sends, ['sess-a']);
  assert.equal(render('sess-b').text, 'draft-b');
  assert.equal(render('sess-a').text, '');
 }

 // Case 4: User does not switch -> adopts A cleanly; branch adoption also respects navEpoch.
 {
  localStorage.removeItem('nova-pending-submissions-v1');
  localStorage.removeItem('nova-drafts');
  const render = harness();
  let selected = '';
  const nav = createSessionNavigationTracker('', next => { selected = next; });
  let hook = render('');
  hook.setText('msg-a');
  hook = render('');
  const targetA = hook.captureTarget();
  const startEpoch = nav.epoch();
  const id = await sendMessage(
   request({ session: '', workspace: 'C:/work-a', text: 'msg-a', images: [] }),
   {
    async call(op) {
     if (op === 'sessions.create') return { session: { id: 'sess-a' } };
     return { accepted: true };
    },
   },
   createNewSessionAdoptedHandler({
    moveDraft: createdId => hook.move(createdId, targetA),
    navigation: nav,
    startEpoch,
    refreshSessions: async () => {},
   }),
   (text, keys) => hook.sent(text, keys, targetA, hook.revision),
  );
  assert.equal(id, 'sess-a');
  assert.equal(selected, 'sess-a');

  // Branch from sess-a: if user switched away before branch resolves, do not hijack.
  const branchEpoch = nav.epoch();
  nav.navigate('sess-b');
  assert.equal(nav.adoptAsync('sess-branch', branchEpoch), false);
  assert.equal(selected, 'sess-b');
 }
});

test('clearPendingSubmission removes deleted session records and aliases without affecting other sessions', () => {
 localStorage.setItem('nova-pending-submissions-v1', JSON.stringify({
  'sess-a': { id: 'p-a', session: 'sess-a', signature: '[]', text: 'a', imageKeys: [] },
  __new__: { id: 'p-a', session: 'sess-a', signature: '[]', text: 'a', imageKeys: [] },
  'sess-b': { id: 'p-b', session: 'sess-b', signature: '[]', text: 'b', imageKeys: [] },
 }));
 clearPendingSubmission('sess-a');
 const remaining = JSON.parse(localStorage.getItem('nova-pending-submissions-v1'));
 assert.deepEqual(Object.keys(remaining), ['sess-b']);
});

test('6A-03: uncertain delivery attributes owning session across B, __new__, list failure, reload, and resolves without duplicate send', async () => {
 const deferred = () => { let resolve; const promise = new Promise(r => { resolve = r; }); return { promise, resolve }; };
 const render = harness();
 let selected = '';
 const nav = createSessionNavigationTracker('', next => { selected = next; });
 const receipts = new Map();
 const sendsBySession = new Map();
 const createGate = deferred();
 let receiptReachable = false;
 let notifications = 0;
 const unsub = subscribePendingSubmissions(() => { notifications += 1; });

 const bridge = {
  async call(op, args, opts) {
   if (op === 'bridge.receipt') {
    if (!receiptReachable) throw Error('receipt timeout');
    const found = receipts.has(args.idempotency_key);
    return { found, result: found ? receipts.get(args.idempotency_key) : null };
   }
   if (op === 'sessions.create') {
    const snap = await createGate.promise;
    receipts.set(opts.idempotencyKey, snap);
    return snap;
   }
   if (op === 'sessions.send') {
    sendsBySession.set(args.session, (sendsBySession.get(args.session) ?? 0) + 1);
    const res = { accepted: true };
    receipts.set(opts.idempotencyKey, res);
    if (!receiptReachable) throw Error('send timeout after backend accepted');
    return res;
   }
   throw Error(`unexpected ${op}`);
  },
 };

 // 1. Start new session on C:/work-alpha with "first", switch to B and edit "editing-B" before create returns.
 render('sess-b').setText('editing-B');
 let hook = render('');
 hook.setText('first');
 hook = render('');
 const targetA = hook.captureTarget();
 const revA = hook.revision;
 const startEpoch = nav.epoch();

 const inFlight = sendMessage(
  request({ session: '', workspace: 'C:/work-alpha', text: 'first', images: [] }),
  bridge,
  createNewSessionAdoptedHandler({
   moveDraft: id => hook.move(id, targetA),
   navigation: nav,
   startEpoch,
   refreshSessions: async () => { throw Error('list-failed'); },
  }),
  (text, keys) => hook.sent(text, keys, targetA, revA),
 );

 nav.navigate('sess-b');
 createGate.resolve({ session: { id: 'sess-a1', workspace: 'C:/work-alpha' } });

 let caught;
 try {
  await inFlight;
  assert.fail('expected uncertain delivery error');
 } catch (err) {
  caught = err;
 }
 assert.ok(caught instanceof SendDeliveryError);
 assert.equal(caught.uncertain, true);
 assert.equal(caught.sessionId, 'sess-a1');
 assert.ok(notifications > 0);
 assert.equal(selected, 'sess-b');
 assert.equal(render('sess-b').text, 'editing-B');
 assert.equal(render('sess-a1').text, 'first');

 // 2. Repro 1 + Repro 3: On session B, even when sessions.list failed (sess-a1 absent from sessions),
 //    the uncertain notice explicitly names work-alpha (A1), offers a return action, and is independent of list errors.
 const uncertainOnB = listUncertainPendingSubmissions();
 assert.equal(uncertainOnB.length, 1);
 assert.equal(uncertainOnB[0].session, 'sess-a1');
 assert.equal(uncertainOnB[0].workspace, 'C:/work-alpha');

 const sessionsWithoutA1 = [{ id: 'sess-b', title: 'Session B', workspace: 'C:/work-b' }];
 const noticeOnB = selectUncertainDeliveryNotice({
  selected: 'sess-b',
  uncertain: uncertainOnB,
  sessions: sessionsWithoutA1,
 });
 assert.ok(noticeOnB);
 assert.equal(noticeOnB.targetSession, 'sess-a1');
 assert.equal(noticeOnB.isCurrentView, false);
 assert.equal(noticeOnB.sessionLabel, 'work-alpha');
 assert.equal(noticeOnB.returnLabel, '返回该会话');
 assert.match(noticeOnB.message, /work-alpha/);
 assert.match(noticeOnB.message, /返回该会话重试以核对原回执/);

 // 3. Repro 2: Switching to New Session ('') still attributes sess-a1 (NOT empty __new__) and offers return button.
 nav.navigate('');
 const noticeOnNew = selectUncertainDeliveryNotice({
  selected: '',
  uncertain: listUncertainPendingSubmissions(),
  sessions: sessionsWithoutA1,
 });
 assert.ok(noticeOnNew);
 assert.equal(noticeOnNew.targetSession, 'sess-a1');
 assert.equal(noticeOnNew.isCurrentView, false);
 assert.equal(noticeOnNew.returnLabel, '返回该会话');
 assert.match(noticeOnNew.message, /work-alpha/);

 // Dismissing the cross-session reminder on B/New does NOT hide it once the user returns to sess-a1!
 const dismissed = new Set([noticeOnNew.dismissKey]);
 assert.equal(selectUncertainDeliveryNotice({
  selected: '',
  uncertain: listUncertainPendingSubmissions(),
  dismissedKeys: dismissed,
  sessions: sessionsWithoutA1,
 }), null);

 // 4. Returning to sess-a1 (and even after simulated app reload!) STILL shows A1's actionable pending notice.
 nav.navigate('sess-a1');
 const { listUncertainPendingSubmissions: reloadedList, sendMessage: reloadedSend } = load('../src/sendMessage.ts');
 const noticeOnA1 = selectUncertainDeliveryNotice({
  selected: 'sess-a1',
  uncertain: reloadedList(),
  dismissedKeys: dismissed,
  sessions: sessionsWithoutA1,
 });
 assert.ok(noticeOnA1);
 assert.equal(noticeOnA1.targetSession, 'sess-a1');
 assert.equal(noticeOnA1.isCurrentView, true);
 assert.equal(noticeOnA1.returnLabel, null);
 assert.match(noticeOnA1.message, /当前会话有消息暂时无法确认是否送达/);

 // 5. Connection recovers: retrying on sess-a1 confirms the original receipt, clears draft & notice, total sends stays 1.
 receiptReachable = true;
 const hookA1 = render('sess-a1');
 const targetA1 = hookA1.captureTarget();
 const resolvedId = await reloadedSend(
  request({ session: 'sess-a1', workspace: 'C:/work-alpha', text: 'first', images: [] }),
  bridge,
  () => assert.fail('must not create'),
  (text, keys) => hookA1.sent(text, keys, targetA1, hookA1.revision),
 );
 assert.equal(resolvedId, 'sess-a1');
 assert.equal(sendsBySession.get('sess-a1'), 1);
 assert.equal(render('sess-a1').text, '');
 assert.deepEqual(reloadedList(), []);
 unsub();
});

test('6A-03: pre-create timeout attributes __new__ and confirmed cross-session send error stays attributed', async () => {
 const bridge = {
  async call(op) {
   if (op === 'sessions.create' || op === 'bridge.receipt') throw Error('offline');
   throw Error(`unexpected ${op}`);
  },
 };
 await assert.rejects(
  sendMessage(request({ session: '', workspace: 'C:/work-new', text: 'draft-new', images: [] }), bridge, () => {}, () => {}),
  err => err instanceof SendDeliveryError && err.uncertain === true && err.sessionId === '',
 );
 const uncertain = listUncertainPendingSubmissions();
 assert.equal(uncertain.length, 1);
 assert.equal(uncertain[0].session, '');

 // Viewing session B attributes the pending item to 新建会话 with a return-to-new action.
 const crossNotice = selectUncertainDeliveryNotice({
  selected: 'sess-b',
  uncertain,
  sessions: [{ id: 'sess-b', title: 'B', workspace: 'C:/b' }],
 });
 assert.ok(crossNotice);
 assert.equal(crossNotice.targetSession, '');
 assert.equal(crossNotice.returnLabel, '返回新建会话');
 assert.match(crossNotice.message, /新建会话/);

 // Confirmed cross-session send failure also attributes the owning session and offers return.
 const errOnB = selectSendErrorNotice({
  selected: 'sess-b',
  sendError: { session: 'sess-a1', workspace: 'C:/work-a', message: '消息未被接受，草稿已保留' },
  sessions: [{ id: 'sess-a1', title: 'Alpha 任务', workspace: 'C:/work-a' }],
 });
 assert.ok(errOnB);
 assert.equal(errOnB.isCurrentView, false);
 assert.equal(errOnB.returnLabel, '返回该会话');
 assert.match(errOnB.message, /Alpha 任务/);
 assert.match(errOnB.message, /消息未被接受/);

 const errOnA1 = selectSendErrorNotice({
  selected: 'sess-a1',
  sendError: { session: 'sess-a1', workspace: 'C:/work-a', message: '消息未被接受，草稿已保留' },
  sessions: [{ id: 'sess-a1', title: 'Alpha 任务', workspace: 'C:/work-a' }],
 });
 assert.ok(errOnA1);
 assert.equal(errOnA1.isCurrentView, true);
 assert.equal(errOnA1.returnLabel, null);
 assert.equal(errOnA1.message, '消息未被接受，草稿已保留');
});

test('6B P2-3: concurrent send failures across sessions never overwrite each other and dismiss/clear only target session', () => {
 const sessions = [
  { id: 'sess-a', title: '会话 A', workspace: 'C:/work-a' },
  { id: 'sess-b', title: '会话 B', workspace: 'C:/work-b' },
  { id: 'sess-c', title: '会话 C', workspace: 'C:/work-c' },
 ];
 let sendErrors = {};

 // Order 1: A queued send in-flight, switch to B and send steer; B fails first, then A fails.
 sendErrors = setSessionSendError(sendErrors, {
  session: 'sess-b', workspace: 'C:/work-b', message: 'B 纠偏发送失败',
 });
 const onBFirst = selectSendErrorNotice({ selected: 'sess-b', sendErrors, sessions });
 assert.ok(onBFirst);
 assert.equal(onBFirst.targetSession, 'sess-b');
 assert.equal(onBFirst.isCurrentView, true);
 assert.equal(onBFirst.message, 'B 纠偏发送失败');

 sendErrors = setSessionSendError(sendErrors, {
  session: 'sess-a', workspace: 'C:/work-a', message: 'A 排队发送失败',
 });
 // Viewing B: B's own error remains visible and is NOT overwritten by A's later failure.
 const onBAfterAFails = selectSendErrorNotice({ selected: 'sess-b', sendErrors, sessions });
 assert.ok(onBAfterAFails);
 assert.equal(onBAfterAFails.targetSession, 'sess-b');
 assert.equal(onBAfterAFails.isCurrentView, true);
 assert.equal(onBAfterAFails.otherCount, 1);
 assert.match(onBAfterAFails.message, /B 纠偏发送失败/);
 assert.match(onBAfterAFails.message, /另有 1 个会话发送失败/);

 // Switch to A -> sees A's own error; closing A clears ONLY A, leaving B's error intact on return!
 const onA = selectSendErrorNotice({ selected: 'sess-a', sendErrors, sessions });
 assert.ok(onA);
 assert.equal(onA.targetSession, 'sess-a');
 assert.equal(onA.isCurrentView, true);
 assert.match(onA.message, /A 排队发送失败/);

 sendErrors = clearSessionSendError(sendErrors, onA.targetSession);
 // On A, B's remaining error surfaces with attribution & return button.
 const onAAfterDismissA = selectSendErrorNotice({ selected: 'sess-a', sendErrors, sessions });
 assert.ok(onAAfterDismissA);
 assert.equal(onAAfterDismissA.targetSession, 'sess-b');
 assert.equal(onAAfterDismissA.isCurrentView, false);
 assert.equal(onAAfterDismissA.returnLabel, '返回该会话');
 assert.match(onAAfterDismissA.message, /会话 B/);
 assert.match(onAAfterDismissA.message, /B 纠偏发送失败/);

 // Switching back to B still shows B's original error!
 const backOnB = selectSendErrorNotice({ selected: 'sess-b', sendErrors, sessions });
 assert.ok(backOnB);
 assert.equal(backOnB.targetSession, 'sess-b');
 assert.equal(backOnB.isCurrentView, true);
 assert.equal(backOnB.message, 'B 纠偏发送失败');

 // Order 2: A fails first while viewing B -> cross-session notice for A; B then fails -> B takes priority while A stays preserved.
 sendErrors = {};
 sendErrors = setSessionSendError(sendErrors, {
  session: 'sess-a', workspace: 'C:/work-a', message: 'A 先失败',
 });
 const crossOnB = selectSendErrorNotice({ selected: 'sess-b', sendErrors, sessions });
 assert.ok(crossOnB);
 assert.equal(crossOnB.targetSession, 'sess-a');
 assert.equal(crossOnB.isCurrentView, false);
 assert.equal(crossOnB.returnLabel, '返回该会话');

 sendErrors = setSessionSendError(sendErrors, {
  session: 'sess-b', workspace: 'C:/work-b', message: 'B 后失败',
 });
 const ownOnB = selectSendErrorNotice({ selected: 'sess-b', sendErrors, sessions });
 assert.ok(ownOnB);
 assert.equal(ownOnB.targetSession, 'sess-b');
 assert.equal(ownOnB.isCurrentView, true);
 assert.match(ownOnB.message, /B 后失败/);

 // Dismissing B on B clears ONLY B and reveals A's preserved error with return action.
 sendErrors = clearSessionSendError(sendErrors, ownOnB.targetSession);
 const revealA = selectSendErrorNotice({ selected: 'sess-b', sendErrors, sessions });
 assert.ok(revealA);
 assert.equal(revealA.targetSession, 'sess-a');
 assert.equal(revealA.isCurrentView, false);
 assert.equal(revealA.returnLabel, '返回该会话');
 assert.match(revealA.message, /A 先失败/);

 // Viewing unrelated session C shows A with return button; clearing A leaves nothing.
 const onC = selectSendErrorNotice({ selected: 'sess-c', sendErrors, sessions });
 assert.ok(onC);
 assert.equal(onC.targetSession, 'sess-a');
 sendErrors = clearSessionSendError(sendErrors, onC.targetSession);
 assert.equal(selectSendErrorNotice({ selected: 'sess-c', sendErrors, sessions }), null);
});

test('6B P2-3: concurrent receipt checks keep per-session delivery status isolated until each session settles', async () => {
 const deferred = () => {
  let resolve;
  const promise = new Promise(r => { resolve = r; });
  return { promise, resolve };
 };

 // Seed two interrupted pending submissions for sess-a and sess-b.
 localStorage.setItem('nova-pending-submissions-v1', JSON.stringify({
  'sess-a': { id: 'req-a', session: 'sess-a', workspace: 'C:/a', signature: 'sig-a', text: 'msg-a', imageKeys: [], uncertain: true },
  'sess-b': { id: 'req-b', session: 'sess-b', workspace: 'C:/b', signature: 'sig-b', text: 'msg-b', imageKeys: [], uncertain: true },
 }));

 const receiptA = deferred();
 const receiptB = deferred();
 const bridge = {
  async call(op, args) {
   if (op === 'bridge.receipt') {
    if (args.idempotency_key === 'req-a-send') return receiptA.promise;
    if (args.idempotency_key === 'req-b-send') return receiptB.promise;
   }
   throw Error(`unexpected ${op}`);
  },
 };

 let deliveryStatuses = {};
 const sendA = sendMessage(
  request({ session: 'sess-a', workspace: 'C:/a', text: 'msg-a', images: [] }),
  bridge,
  () => {},
  () => {},
  msg => { deliveryStatuses = setSessionDeliveryStatus(deliveryStatuses, 'sess-a', msg); },
 );
 const sendB = sendMessage(
  request({ session: 'sess-b', workspace: 'C:/b', text: 'msg-b', images: [] }),
  bridge,
  () => {},
  () => {},
  msg => { deliveryStatuses = setSessionDeliveryStatus(deliveryStatuses, 'sess-b', msg); },
 );

 // Both A and B are waiting on bridge.receipt; each displays its own status while idle C stays blank.
 assert.equal(selectSessionDeliveryStatus({ selected: 'sess-a', deliveryStatuses }), '正在确认是否送达…');
 assert.equal(selectSessionDeliveryStatus({ selected: 'sess-b', deliveryStatuses }), '正在确认是否送达…');
 assert.equal(selectSessionDeliveryStatus({ selected: 'sess-c', deliveryStatuses }), '');

 // A finishes receipt check first -> A clears, B MUST STILL display '正在确认是否送达…'!
 receiptA.resolve({ found: true, result: { accepted: true } });
 assert.equal(await sendA, 'sess-a');
 assert.equal(selectSessionDeliveryStatus({ selected: 'sess-a', deliveryStatuses }), '');
 assert.equal(selectSessionDeliveryStatus({ selected: 'sess-b', deliveryStatuses }), '正在确认是否送达…');

 // B finishes receipt check -> B clears cleanly.
 receiptB.resolve({ found: true, result: { accepted: true } });
 assert.equal(await sendB, 'sess-b');
 assert.equal(selectSessionDeliveryStatus({ selected: 'sess-b', deliveryStatuses }), '');

 // Transferring new-session delivery status moves it atomically from __new__ to created session id.
 deliveryStatuses = setSessionDeliveryStatus(deliveryStatuses, '', '正在确认上次创建的会话…');
 deliveryStatuses = transferSessionDeliveryStatus(deliveryStatuses, '', 'sess-new-1');
 assert.equal(selectSessionDeliveryStatus({ selected: '', deliveryStatuses }), '');
 assert.equal(selectSessionDeliveryStatus({ selected: 'sess-new-1', deliveryStatuses }), '正在确认上次创建的会话…');
 deliveryStatuses = clearSessionDeliveryStatus(deliveryStatuses, 'sess-new-1');
 assert.equal(selectSessionDeliveryStatus({ selected: 'sess-new-1', deliveryStatuses }), '');
});

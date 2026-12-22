/** Cross-layer frontend invariants for shared composer drafts and remote session state isolation. */
const { test, beforeEach } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { SRC_ROOT, compileTsModule } = require('./helpers/bridgeTestHarness.cjs');

beforeEach(() => {
  const values = new Map();
  global.localStorage = {
    getItem: key => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
    removeItem: key => values.delete(key),
  };
});

function createHookHarness() {
  const slots = [];
  let cursor = 0;
  let effects = [];
  const react = {
    useState(initial) {
      const i = cursor++;
      if (!(i in slots)) slots[i] = typeof initial === 'function' ? initial() : initial;
      return [slots[i], value => { slots[i] = value; }];
    },
    useRef(initial) {
      const i = cursor++;
      if (!(i in slots)) slots[i] = { current: initial };
      return slots[i];
    },
    useEffect(fn) {
      effects.push(fn);
    },
  };
  const cache = new Map();
  const mocks = { react };
  const draftsMod = compileTsModule(path.join(SRC_ROOT, 'composerDrafts.ts'), mocks, cache);
  const remoteStateMod = compileTsModule(path.join(SRC_ROOT, 'workload/remoteSessionState.ts'), mocks, cache);
  const render = (session, options) => {
    cursor = 0;
    effects = [];
    const hook = draftsMod.useComposerDrafts(session, options);
    effects.forEach(fn => fn());
    return hook;
  };
  return { render, ...draftsMod, ...remoteStateMod };
}

test('Remote drafts isolate A -> B -> A text and staged uploads and survive mid-flight edits on send', async () => {
  const { render, freezeRemoteSubmission, toRemoteUploadDraft, remoteDraftStorageKey } = createHookHarness();
  const opts = { storageKey: remoteDraftStorageKey('node-alpha') };

  // 1. User types in Session A and attaches an upload.
  let hookA = render('A', opts);
  hookA.setText('draft-for-A');
  hookA.addImages([toRemoteUploadDraft({ upload_id: 'u-a1', name: 'spec.md', size: 1024 })], hookA.captureTarget());
  hookA = render('A', opts);
  assert.equal(hookA.text, 'draft-for-A');
  assert.deepEqual(hookA.images.map(u => u.key), ['u-a1']);

  // 2. Switch to Session B -> Session B starts empty (A's draft NEVER leaks to B!).
  let hookB = render('B', opts);
  assert.equal(hookB.text, '');
  assert.equal(hookB.images.length, 0);
  hookB.setText('draft-for-B');

  // 3. Switch back to Session A -> A's draft and upload are still intact.
  hookA = render('A', opts);
  assert.equal(hookA.text, 'draft-for-A');
  assert.deepEqual(hookA.images.map(u => u.key), ['u-a1']);

  // 4. Freeze submission on A; while server reply is in-flight, user keeps typing in A and adds a new file.
  const subA = freezeRemoteSubmission({
    sessionId: 'A',
    target: hookA.captureTarget(),
    rawText: hookA.text,
    uploads: hookA.images,
    idempotencyKey: 'idem-1',
  });
  assert.ok(subA);
  assert.equal(subA.sessionId, 'A');
  assert.equal(subA.trimmedText, 'draft-for-A');

  hookA.setText('draft-for-A + follow-up edit');
  hookA.addImages([toRemoteUploadDraft({ upload_id: 'u-a2', name: 'extra.png', size: 512 })], hookA.captureTarget());

  // 5. Server acknowledges original submission -> new text AND new upload MUST survive; only u-a1 is cleared!
  hookA.sent(subA.rawText, [...subA.uploadKeys], subA.target);
  const afterA = render('A', opts);
  assert.equal(afterA.text, 'draft-for-A + follow-up edit');
  assert.deepEqual(afterA.images.map(u => u.key), ['u-a2']);

  // 6. Session B remains untouched; unchanged submission on B clears B cleanly.
  hookB = render('B', opts);
  assert.equal(hookB.text, 'draft-for-B');
  const subB = freezeRemoteSubmission({
    sessionId: 'B',
    target: hookB.captureTarget(),
    rawText: hookB.text,
    uploads: hookB.images,
    idempotencyKey: 'idem-2',
  });
  // Switch back to A before B's server ACK arrives -> clearing B must NOT affect A!
  render('A', opts);
  hookB.sent(subB.rawText, [...subB.uploadKeys], subB.target);
  assert.equal(render('B', opts).text, '');
  assert.equal(render('A', opts).text, 'draft-for-A + follow-up edit');

  // 7. Deleting session A clears its draft entry cleanly.
  render('A', opts).clear('A');
  assert.equal(render('A', opts).text, '');
  assert.equal(render('A', opts).images.length, 0);
});

test('Late remote file upload resolves onto its originating session even after switching away', () => {
  const { render, toRemoteUploadDraft, remoteDraftStorageKey } = createHookHarness();
  const opts = { storageKey: remoteDraftStorageKey('node-beta') };

  const hookA = render('A', opts);
  const targetA = hookA.captureTarget();

  // User switches to Session B while upload for A is in flight.
  render('B', opts);

  // Upload completes and commits via captured targetA -> lands on A, NOT B!
  hookA.addImages([toRemoteUploadDraft({ upload_id: 'late-u1', name: 'log.txt', size: 256 })], targetA);
  assert.deepEqual(render('A', opts).images.map(u => u.key), ['late-u1']);
  assert.equal(render('B', opts).images.length, 0);
});

test('answerDraftReducer isolates question drafts per (session, question) and preserves mid-flight edits', () => {
  const { answerDraftKey, answerDraftReducer } = createHookHarness();
  const kA1 = answerDraftKey('A', 'q1');
  const kB1 = answerDraftKey('B', 'q1');

  let state = {};
  state = answerDraftReducer(state, { type: 'set', key: kA1, value: 'yes proceed' });
  state = answerDraftReducer(state, { type: 'set', key: kB1, value: 'no stop' });

  // Mid-flight edit on A:q1 before server ack -> submitted with old text MUST NOT clear the new edit!
  state = answerDraftReducer(state, { type: 'set', key: kA1, value: 'yes proceed with tests' });
  state = answerDraftReducer(state, { type: 'submitted', key: kA1, text: 'yes proceed' });
  assert.equal(state[kA1], 'yes proceed with tests');
  assert.equal(state[kB1], 'no stop');

  // Unchanged submission clears only that key.
  state = answerDraftReducer(state, { type: 'submitted', key: kB1, text: 'no stop' });
  assert.equal(state[kB1], undefined);
  assert.equal(state[kA1], 'yes proceed with tests');

  // Session deletion cleans all question drafts for that session.
  state = answerDraftReducer(state, { type: 'clear_session', sessionId: 'A' });
  assert.deepEqual(state, {});
});

test('Remote new-session first send preserves in-flight lock across __new__ -> sessionId migration and prevents ABA draft loss', () => {
  const { render, freezeRemoteSubmission, addInFlightTarget, removeInFlightTarget, remoteDraftStorageKey } = createHookHarness();
  const opts = { storageKey: remoteDraftStorageKey('node-gamma') };

  // 1. User types in brand-new draft (__new__) and initiates send.
  let hookNew = render('', opts);
  hookNew.setText('hello world');
  hookNew = render('', opts);
  const target = hookNew.captureTarget();
  const sub = freezeRemoteSubmission({
    sessionId: '',
    target,
    rawText: hookNew.text,
    uploads: hookNew.images,
    idempotencyKey: 'idem-new-1',
    revision: hookNew.revision,
  });
  assert.ok(sub);

  let sendingTargets = addInFlightTarget(new Set(), target);
  assert.equal(sendingTargets.has(render('', opts).captureTarget()), true);

  // 2. sessions.create returns C and migrates target (__new__ -> C) BEFORE sessions.send finishes!
  hookNew.move('C', sub.target);

  // 3. Rendered view on C MUST still observe sending=true so rapid clicks cannot issue a duplicate sessions.send!
  const hookC = render('C', opts);
  assert.equal(sendingTargets.has(hookC.captureTarget()), true);

  // 4. Meanwhile, opening a fresh new-session draft ('') gets a distinct DraftTarget and is NOT falsely locked!
  const freshNew = render('', opts);
  assert.equal(sendingTargets.has(freshNew.captureTarget()), false);

  // 5. While sessions.send is still in-flight on C, user edits text A -> B -> A (same string, new revision).
  hookC.setText('hello world revised');
  render('C', opts).setText('hello world');

  // 6. Original sessions.send finishes: ABA protection MUST keep the re-typed text, and lock releases cleanly.
  hookC.sent(sub.rawText, [...sub.uploadKeys], sub.target, sub.revision);
  sendingTargets = removeInFlightTarget(sendingTargets, sub.target);

  const afterC = render('C', opts);
  assert.equal(sendingTargets.has(afterC.captureTarget()), false);
  assert.equal(afterC.text, 'hello world');
});

test('runtime events invalidate both the session list and matching detail, never another workload', async () => {
  const { NovaLinkBridgeTransport } = compileTsModule(path.join(SRC_ROOT, 'bridge/novalinkTransport.ts'));
  let emit;
  const transport = new NovaLinkBridgeTransport({
    workload: { id: 'nova' },
    onEvent(fn) { emit = fn; return () => {}; },
    onResync() { return () => {}; },
  });
  const topics = [];
  transport.subscribe({ onEvent: e => topics.push(e.topic) });
  const event = { topic: 'session', event: 'session.runtime', data: { session_id: 'B' } };
  emit({ ...event, workload: 'agy' });
  emit({ ...event, workload: 'nova' });
  assert.deepEqual(topics, ['sessions.list', 'session.B']);
  await transport.close();
});

test('remote history keeps one safe outcome per run across older pages and later successes', () => {
  const { remoteRunOutcomes } = compileTsModule(path.join(SRC_ROOT, 'workload/remoteSessionState.ts'));
  const runs = [
    { id: 'a', status: 'failed', end_reason: 'RuntimeError: private data' },
    { id: 'b', status: 'cancelled', end_reason: 'user_stop' },
    { id: 'c', status: 'completed' },
    { id: 'd', status: 'failed', end_reason: 'unknown private data' },
  ];
  const latest = [{ id: 3, run: 'b' }, { id: 4, run: 'c' }, { id: 5, run: 'd' }];
  const older = [{ id: 1, run: 'a' }, { id: 2, run: 'b' }];
  const expected = [[3, '已取消'], [5, '执行失败 · 请在桌面端查看详情']];
  assert.deepEqual([...remoteRunOutcomes(latest, runs)], expected);
  assert.deepEqual([...remoteRunOutcomes([...older, ...latest], runs)], [[1, '执行失败 · 运行时异常'], ...expected]);
});

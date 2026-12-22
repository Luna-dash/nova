const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { SRC_ROOT, compileTsModule } = require('./helpers/bridgeTestHarness.cjs');
const { SessionWindow, SessionListLoader, readStarred, reconcileSelection } =
  compileTsModule(path.join(SRC_ROOT, 'sessionWindow.ts'));

const rows = Array.from({ length: 101 }, (_, i) => ({ id: String(i) }));
function page(sessions, next_cursor = null) {
  return { sessions, next_cursor, has_more: Boolean(next_cursor), demo: false, features: {} };
}

test('desktop: refresh during append replays both pages, coalesces events and keeps the new cursor', async () => {
  const loader = new SessionListLoader();
  const calls = [];
  let release, view;
  const refresh = () => loader.refresh(async ({ cursor }) => {
    calls.push(cursor);
    if (calls.length === 1) return page(rows.slice(0, 50), 'old');
    if (cursor === 'old') return new Promise(resolve => { release = resolve; });
    if (!cursor) return page(rows.slice(0, 50), 'fresh');
    if (cursor === 'fresh') return page(rows.slice(50, 100), 'end');
    return page(rows.slice(100));
  }, () => '', result => { view = result; });
  await refresh();
  assert.ok(loader.requestMore());
  const pending = refresh();
  assert.equal(refresh(), pending);
  assert.equal(refresh(), pending);
  release(page(rows.slice(50, 100), 'stale'));
  await pending;
  assert.deepEqual(calls, [undefined, 'old', undefined, 'fresh']);
  assert.deepEqual(view.sessions, rows.slice(0, 100));
  assert.ok(loader.requestMore());
  await refresh();
  assert.equal(calls.at(-1), 'end');
  assert.deepEqual(view.sessions, rows);
  await refresh();
  assert.deepEqual(view.sessions, rows);
  assert.equal(loader.requestMore(), false);
});

test('desktop: a query switch discards the old response and resets the window', async () => {
  const loader = new SessionListLoader();
  const published = [];
  let release;
  const refresh = () => loader.refresh(async args => {
    if (!args.query) return new Promise(resolve => { release = resolve; });
    assert.deepEqual(args, { query: 'rare' });
    return page([rows[100]]);
  }, () => '3', view => published.push(view.sessions));
  const pending = refresh();
  loader.setQuery('rare');
  refresh();
  release(page(rows.slice(0, 50), 'old'));
  await pending;
  assert.deepEqual(published, [[rows[100]]]);
  assert.equal(loader.requestMore(), false);
});

test('a failed append or partial refresh does not consume the last good cursor', async () => {
  const pages = new SessionWindow('needle');
  await pages.read(async () => page([rows[0]], 'second'), '');
  const fail = async () => { throw new Error('offline'); };
  assert.ok(pages.requestMore());
  await assert.rejects(pages.read(fail, ''), /offline/);
  assert.ok(pages.requestMore());
  await pages.read(async args => {
    assert.deepEqual(args, { query: 'needle', cursor: 'second' });
    return page([rows[1]], 'third');
  }, '');
  await assert.rejects(pages.read(async args => args.cursor ? fail() : page([], 'new'), ''), /offline/);
  assert.ok(pages.requestMore());
  const result = await pages.read(async args => {
    assert.equal(args.cursor, 'third');
    return page([rows[2]]);
  }, '');
  assert.deepEqual(result.sessions, rows.slice(0, 3));
});

test('remote: include off-page selection, deduplicate overlap, only redirect after confirmed removal', async () => {
  const pages = new SessionWindow();
  const first = await pages.read(async args => {
    assert.deepEqual(args, { include_session: '100' });
    return page([rows[0], rows[100]], 'next');
  }, '100');
  assert.equal(reconcileSelection(first, '100', false), '100');
  assert.ok(pages.requestMore());
  const all = await pages.read(async () => page([rows[100]]), '100');
  assert.equal(all.sessions.length, 2);
  const removed = await pages.read(async () => page([rows[0]]), '100');
  assert.equal(reconcileSelection(removed, '100', true), '100');
  assert.equal(reconcileSelection(removed, '99', false), '99');
  assert.equal(reconcileSelection(removed, '100', false), '0');
  assert.equal(reconcileSelection(page([]), '100', false), '100');
});

test('remote: search reaches later matches and preserves the filter on continuation', async () => {
  const pages = new SessionWindow('rare');
  const fetch = async args => {
    assert.equal(args.query, 'rare');
    assert.ok(!('include_session' in args));
    return args.cursor ? page([rows[100]]) : page([rows[50]], 'next');
  };
  await pages.read(fetch, '0');
  assert.ok(pages.requestMore());
  const view = await pages.read(fetch, '0');
  assert.deepEqual(view.sessions, [rows[50], rows[100]]);
  assert.equal(reconcileSelection(view, '0', false), '0');
});

test('remote: only resolve starred IDs in bounded groups, combine with search and sort globally', async () => {
  const ids = new Set(Array.from({ length: 201 }, (_, i) => String(i)));
  const calls = [];
  const fetch = async args => {
    calls.push(args.session_ids.length);
    assert.equal(args.limit, 200);
    assert.equal(args.query, 'rare');
    const id = args.session_ids[0];
    return page([{ id, updated_at: id === '200' ? '2026' : '2025' }]);
  };
  const view = await readStarred(fetch, ids, 'rare');
  assert.deepEqual(view.sessions.map(s => s.id), ['200', '0']);
  assert.deepEqual((await readStarred(fetch, new Set(), '')).sessions, []);
  assert.deepEqual(calls, [200, 1]);
});

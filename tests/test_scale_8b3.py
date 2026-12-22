"""Regression tests for 8B-3 scale optimizations: Schema v31, incremental usage, and paginated sessions.list."""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from nova.bridge.registry import Principal
from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall
from nova.desktop import DesktopBridge
from nova.model.fake import FakeModel
from nova.store import migrations
from nova.store.sqlite import Store
from nova.tools.registry import Registry
from nova.usage import session_usage


def _desktop_args(home: Path, work: Path) -> SimpleNamespace:
    return SimpleNamespace(
        home=home,
        workspace=work,
        config_dir=home / 'config',
        deny_path=[],
        max_tokens=2048,
        enable_code_run=True,
        enable_file_writes=True,
        approval_mode='trusted',
        no_context_notes=True,
    )


class SchemaV31AndQueryPlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.work = self.root / 'work'
        self.work.mkdir()

    def test_v30_upgrade_to_v31_backfills_materialized_columns_and_preserves_usage(self):
        db_path = self.root / 'v30.db'
        with patch.object(migrations, 'SCHEMA_VERSION', 30), patch.object(
            migrations, 'MIGRATIONS', tuple(m for m in migrations.MIGRATIONS if m[0] <= 30)
        ):
            with Store(db_path) as old:
                sid = old.create_session(self.work)
                old.enqueue(sid, 'first task preview text')
                run = old.claim(sid)
                step = old.start_step(run, {'model': {'profile_id': 'alpha'}})
                old.commit_reply(
                    step,
                    ModelReply(
                        text='done',
                        calls=[ToolCall(id='tc1', name='delegate', args={})],
                        usage={'prompt_tokens': 1000, 'completion_tokens': 200},
                    ),
                    {'delegate': '1'},
                )
                call_id = old.calls(run)[0]['id']
                deleg_id = old.create_delegation(
                    origin_run_id=run,
                    origin_call_id=call_id,
                    profile_snapshot={'model_id': 'm1'},
                    effective_policy={'mode': 'auto'},
                    budget_scope_id='b1',
                    task='do child work',
                )
                old_usage = session_usage(
                    old.db,
                    sid,
                    pricing_by_profile={'alpha': {'input_per_1m': 2.0, 'output_per_1m': 10.0, 'currency': 'USD'}},
                    db_path=old.path,
                )

        with Store(db_path) as upgraded:
            self.assertEqual(upgraded.db.execute('PRAGMA user_version').fetchone()[0], migrations.SCHEMA_VERSION)
            self.assertEqual(upgraded.db.execute('PRAGMA foreign_key_check').fetchall(), [])
            info = upgraded.session_info(sid)
            self.assertTrue(info['updated_at'])
            self.assertEqual(info['task_preview'], 'first task preview text')
            drow = upgraded.db.execute(
                'SELECT origin_session_id FROM delegations WHERE id=?', (deleg_id,)
            ).fetchone()
            self.assertEqual(drow['origin_session_id'], sid)
            upgraded.ensure_session_usage_cache(sid)
            new_usage = session_usage(
                upgraded.db,
                sid,
                pricing_by_profile={'alpha': {'input_per_1m': 2.0, 'output_per_1m': 10.0, 'currency': 'USD'}},
                db_path=upgraded.path,
            )
            self.assertEqual(new_usage, old_usage)

    def test_hot_queries_use_v31_indexes_without_full_scans(self):
        store = Store(self.root / 'plan.db')
        self.addCleanup(store.close)
        sid = store.create_session(self.work)

        def _plan(sql: str, params=()) -> list[str]:
            return [r['detail'] for r in store.db.execute('EXPLAIN QUERY PLAN ' + sql, params)]

        p_approval = _plan(
            "SELECT payload_json FROM events WHERE session_id=? AND kind='approval_mode_selected' "
            'ORDER BY seq DESC LIMIT 1',
            (sid,),
        )
        self.assertTrue(any('events_by_session_kind_seq' in line for line in p_approval), p_approval)

        p_ctx_fail = _plan(
            "SELECT seq, payload_json FROM events WHERE session_id=? AND kind='context_note_failed' "
            'ORDER BY seq DESC LIMIT 1',
            (sid,),
        )
        self.assertTrue(any('events_by_session_kind_seq' in line for line in p_ctx_fail), p_ctx_fail)

        p_list = _plan(
            'SELECT s.* FROM sessions s '
            'WHERE s.pinned_at IS NULL AND s.deleted_at IS NULL '
            'AND NOT EXISTS (SELECT 1 FROM delegations d WHERE d.child_session_id=s.id) '
            'ORDER BY s.updated_at DESC, s.id ASC LIMIT 51',
        )
        self.assertTrue(any('sessions_active_updated' in line for line in p_list), p_list)
        self.assertFalse(any('TEMP B-TREE FOR ORDER BY' in line for line in p_list), p_list)

        p_deleg = _plan(
            'SELECT d.* FROM delegations d WHERE d.origin_session_id=? ORDER BY d.created_seq DESC LIMIT 20',
            (sid,),
        )
        self.assertTrue(any('delegations_by_origin_session' in line for line in p_deleg), p_deleg)
        self.assertFalse(any('TEMP B-TREE' in line for line in p_deleg), p_deleg)

        p_unknown = _plan(
            'SELECT COUNT(*) FROM calls c '
            'CROSS JOIN steps s ON s.id=c.step_id '
            'CROSS JOIN runs r ON r.id=s.run_id '
            "WHERE (c.effect='unknown' OR c.state='unknown') AND r.session_id IN (?)",
            (sid,),
        )
        self.assertTrue(any('calls_unknown_any' in line for line in p_unknown), p_unknown)

        p_approvals = _plan(
            'SELECT a.id FROM approvals a '
            'CROSS JOIN calls c ON c.id=a.call_id '
            'CROSS JOIN steps s ON s.id=c.step_id '
            'CROSS JOIN runs r ON r.id=s.run_id '
            "WHERE a.state='pending' AND r.session_id IN (?)",
            (sid,),
        )
        self.assertTrue(any('approvals_pending_by_call' in line for line in p_approvals), p_approvals)

        p_queued = _plan(
            "SELECT id FROM inputs WHERE session_id=? AND state='queued' ORDER BY accepted_seq LIMIT 12",
            (sid,),
        )
        self.assertTrue(any('inputs_queued_by_session' in line for line in p_queued), p_queued)


class IncrementalUsageCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.work = self.root / 'work'
        self.work.mkdir()
        self.store = Store(self.root / 'usage.db')
        self.addCleanup(self.store.close)

    def test_incremental_usage_tracks_profiles_pricing_raw_sql_invalidation_and_readonly(self):
        sid = self.store.create_session(self.work)
        self.store.enqueue(sid, 'turn 1')
        run1 = self.store.claim(sid)
        st1 = self.store.start_step(run1, {'model': {'profile_id': 'p_main'}})
        self.store.commit_reply(
            st1,
            ModelReply(text='r1', usage={'prompt_tokens': 1_000_000, 'completion_tokens': 500_000}),
            {},
        )
        st2 = self.store.start_step(run1, {'model': {'profile_id': 'p_main', 'fallback': {'active': 'p_fb'}}})
        self.store.commit_reply(
            st2,
            ModelReply(text='r2', usage={'prompt_tokens': 2_000_000, 'completion_tokens': 0}),
            {},
        )
        # Step with no profile in request falls back dynamically to default_profile_id.
        st3 = self.store.start_step(run1, {})
        self.store.commit_reply(
            st3,
            ModelReply(text='r3', usage={'prompt_tokens': 500_000, 'completion_tokens': 100_000}),
            {},
        )
        self.store.finish(run1, 'completed', 'done')

        # Cache must already be clean (dirty=0) after commit_reply without needing rebuild.
        state = self.store.db.execute(
            'SELECT dirty, max_step_rowid FROM session_usage_state WHERE session_id=?', (sid,)
        ).fetchone()
        self.assertEqual(state['dirty'], 0)
        self.assertGreater(state['max_step_rowid'], 0)

        pricing_v1 = {
            'p_main': {'input_per_1m': 1.0, 'output_per_1m': 2.0, 'currency': 'USD'},
            'p_fb': {'input_per_1m': 0.5, 'output_per_1m': 1.0, 'currency': 'USD'},
        }
        u1 = session_usage(
            self.store.db, sid, pricing_by_profile=pricing_v1, default_profile_id='p_main', db_path=self.store.path
        )
        # p_main: (1M+0.5M)*1 + (0.5M+0.1M)*2 = 1.5 + 1.2 = 2.7; p_fb: 2M*0.5 = 1.0 -> 3.7 USD
        self.assertEqual(u1['steps'], 3)
        self.assertEqual(u1['cost_reported_steps'], 3)
        self.assertAlmostEqual(u1['estimated_cost'], 3.7, places=6)

        # Changing pricing dynamically recomputes exact cost from the cached per-profile buckets.
        pricing_v2 = {
            'p_main': {'input_per_1m': 4.0, 'output_per_1m': 8.0, 'currency': 'USD'},
            'p_fb': {'input_per_1m': 2.0, 'output_per_1m': 4.0, 'currency': 'USD'},
        }
        u2 = session_usage(
            self.store.db, sid, pricing_by_profile=pricing_v2, default_profile_id='p_main', db_path=self.store.path
        )
        # 4x pricing_v1 = 14.8 USD
        self.assertAlmostEqual(u2['estimated_cost'], 14.8, places=6)

        # Read-only connection reads cached buckets cleanly without writing.
        with Store(self.store.path, read_only=True) as ro:
            u_ro = session_usage(
                ro.db, sid, pricing_by_profile=pricing_v2, default_profile_id='p_main', db_path=ro.path
            )
            self.assertEqual(u_ro, u2)

        # Raw SQL mutation on an already-cached step triggers dirty=1 and exact recomputation.
        self.store.db.execute(
            'UPDATE steps SET usage_json=? WHERE id=?',
            (json.dumps({'prompt_tokens': 3_000_000, 'completion_tokens': 0}), st2),
        )
        dirty_row = self.store.db.execute(
            'SELECT dirty FROM session_usage_state WHERE session_id=?', (sid,)
        ).fetchone()
        self.assertEqual(dirty_row['dirty'], 1)
        u3 = session_usage(
            self.store.db, sid, pricing_by_profile=pricing_v1, default_profile_id='p_main', db_path=self.store.path
        )
        # p_main=2.7, p_fb=3M*0.5=1.5 -> 4.2 USD
        self.assertAlmostEqual(u3['estimated_cost'], 4.2, places=6)

        # ensure_session_usage_cache heals dirty back to 0 cleanly.
        self.store.ensure_session_usage_cache(sid)
        healed = self.store.db.execute(
            'SELECT dirty FROM session_usage_state WHERE session_id=?', (sid,)
        ).fetchone()
        self.assertEqual(healed['dirty'], 0)
        self.assertEqual(
            session_usage(
                self.store.db, sid, pricing_by_profile=pricing_v1, default_profile_id='p_main', db_path=self.store.path
            ),
            u3,
        )

        # Purge removes usage cache rows without FK errors.
        self.store.delete_session(sid)
        self.store.purge_sessions([sid], apply=True)
        self.assertEqual(self.store.db.execute('PRAGMA foreign_key_check').fetchall(), [])


class PaginatedSessionsListAndSyncTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.work = self.home / 'my-secret-folder'
        self.work.mkdir()
        self.store = Store(self.home / 'state.db')
        self.addCleanup(self.store.close)
        self.bridge = DesktopBridge(self.store, _desktop_args(self.home, self.work), demo=False)
        self.addAsyncCleanup(self.bridge.close)

    async def test_sessions_list_pagination_priority_bands_keyset_stability_and_search(self):
        # Create 10 sessions with distinct timestamps.
        sids = []
        for idx in range(10):
            sid = self.store.create_session(self.work)
            self.store.rename_session(sid, f'Session #{idx:02d}')
            self.store.enqueue(sid, f'task alpha-{idx:02d}')
            ts = f'2026-12-01T10:00:{idx:02d}.000000+00:00'
            self.store.db.execute('UPDATE events SET created_at=? WHERE session_id=?', (ts, sid))
            sids.append(sid)

        # Pin oldest session sids[0]; mark sids[1] needs_review (durable attention);
        # register live question on sids[2] (in-memory attention); select old sids[3] via include_session.
        self.store.pin_session(sids[0], pinned=True)
        r_rev = self.store.claim(sids[1])
        self.store.finish(r_rev, 'needs_review', 'check me')
        self.store.db.execute(
            'UPDATE events SET created_at=? WHERE session_id=?',
            ('2026-12-01T10:00:01.500000+00:00', sids[1]),
        )
        live_ctrl = Controller(self.store, sids[2], FakeModel([]), Registry())
        live_ctrl.question = {'id': 'q-live', 'text': 'Choose'}
        self.bridge.host.register(live_ctrl)

        page1 = await self.bridge.bridge_runtime.call(
            'sessions.list',
            {'limit': 3, 'include_session': sids[3]},
        )
        p1_ids = [item['id'] for item in page1['sessions']]
        # Priority bands + selected session must all appear on Page 1 even though they are old!
        self.assertIn(sids[0], p1_ids)  # pinned
        self.assertIn(sids[1], p1_ids)  # durable needs_review
        self.assertIn(sids[2], p1_ids)  # live question
        self.assertIn(sids[3], p1_ids)  # include_session
        # Top 3 non-pinned newest are sids[9], sids[8], sids[7]
        for newest in (sids[9], sids[8], sids[7]):
            self.assertIn(newest, p1_ids)
        self.assertTrue(page1['has_more'])
        self.assertIsNotNone(page1['next_cursor'])

        # Insert a brand-new session mid-pagination: keyset cursor must NOT shift/duplicate Page 2!
        brand_new = self.store.create_session(self.work)
        self.store.db.execute(
            'UPDATE events SET created_at=? WHERE session_id=?',
            ('2026-12-02T00:00:00.000000+00:00', brand_new),
        )

        walked_recent = [sids[9], sids[8], sids[7]]
        cursor = page1['next_cursor']
        while cursor is not None:
            nxt = await self.bridge.bridge_runtime.call('sessions.list', {'limit': 3, 'cursor': cursor})
            nxt_ids = [item['id'] for item in nxt['sessions']]
            # Pinned session sids[0] and brand_new must never appear in later keyset pages.
            self.assertNotIn(sids[0], nxt_ids)
            self.assertNotIn(brand_new, nxt_ids)
            for ident in nxt_ids:
                self.assertNotIn(ident, walked_recent)
            walked_recent.extend(nxt_ids)
            cursor = nxt['next_cursor'] if nxt['has_more'] else None

        # All 9 non-pinned original sessions were walked in exact descending updated_at order.
        self.assertEqual(set(walked_recent), set(sids[1:]))

        # Server-side search finds deep historical sessions by title / task_preview / workspace on desktop.
        by_title = await self.bridge.bridge_runtime.call('sessions.list', {'limit': 10, 'query': 'Session #00'})
        self.assertEqual([item['id'] for item in by_title['sessions']], [sids[0]])

        by_preview = await self.bridge.bridge_runtime.call('sessions.list', {'limit': 10, 'query': 'alpha-04'})
        self.assertEqual([item['id'] for item in by_preview['sessions']], [sids[4]])

        by_ws_desktop = await self.bridge.bridge_runtime.call('sessions.list', {'limit': 5, 'query': 'my-secret-folder'})
        self.assertEqual(len(by_ws_desktop['sessions']), 5)
        self.assertTrue(by_ws_desktop['has_more'])

        # Remote surface must NOT allow probing raw host workspace path prefixes.
        remote_principal = Principal(surface='remote', owner='remote-1', client='web')
        by_ws_remote = await self.bridge.bridge_runtime.call(
            'sessions.list',
            {'limit': 5, 'query': 'my-secret-folder'},
            principal=remote_principal,
        )
        self.assertEqual(by_ws_remote['sessions'], [])

        # Invalid limit / cursor are rejected cleanly.
        with self.assertRaisesRegex(Exception, 'invalid_session_list_limit'):
            await self.bridge.bridge_runtime.call('sessions.list', {'limit': 0})
        with self.assertRaisesRegex(Exception, 'invalid_session_cursor'):
            await self.bridge.bridge_runtime.call('sessions.list', {'cursor': 'malformed'})

    async def test_pinned_overflow_preserves_recent_cursor_and_ties(self):
        call = self.bridge.bridge_runtime.call
        pins = sorted(self.store.create_session(self.work) for _ in range(203))
        self.store.db.execute("UPDATE sessions SET pinned_at='2026-12-01T00:00:00Z'")
        first = await call('sessions.list', {})
        self.assertEqual([s['id'] for s in first['sessions']], pins[:200])
        self.assertTrue(first['has_more'])
        tail = await call('sessions.list', {'cursor': first['next_cursor']})
        self.assertEqual([s['id'] for s in tail['sessions']], pins[200:])
        self.assertFalse(tail['has_more'])
        self.assertIsNone(tail['next_cursor'])

        recent = [self.store.create_session(self.work) for _ in range(5)]
        cursor = None
        walked = []
        for _ in range(8):
            page = await call('sessions.list', {'cursor': cursor, 'limit': 2})
            walked.extend(s['id'] for s in page['sessions'])
            cursor = page['next_cursor']
            self.assertEqual(bool(cursor), page['has_more'])
            if not cursor:
                break
        self.assertIsNone(cursor)
        self.assertEqual([sid for sid in walked if sid in pins], pins)
        self.assertCountEqual(walked, pins + recent)

    async def test_remote_id_filter_is_exact_and_intersects_search(self):
        remote = Principal(surface='remote', owner='remote-1', client='web')

        async def listed(ids, **args):
            page = await self.bridge.bridge_runtime.call(
                'sessions.list', {'session_ids': ids, **args}, principal=remote,
            )
            return [s['id'] for s in page['sessions']]

        star, other, unstarred = [self.store.create_session(self.work) for _ in range(3)]
        for sid in (star, unstarred):
            self.store.rename_session(sid, 'topic-001')
        self.assertEqual(await listed([]), [])
        self.assertEqual(await listed([star, star, 'absent'], include_session=other), [star])
        self.assertEqual(await listed([star, other], query='topic-001'), [star])
        self.assertEqual(await listed([star], query='my-secret-folder'), [])
        with self.assertRaisesRegex(Exception, 'invalid_session_ids'):
            await listed([star] * 201)

    async def test_sync_empty_and_incremental_with_tool_calls_and_dynamic_pricing_cache(self):
        cfg_dir = self.home / 'config'
        cfg_dir.mkdir()
        (cfg_dir / 'channels.toml').write_text(
            '[channels.c1]\nbase_url = "https://example.invalid/v1"\napi_key = "k"\n',
            encoding='utf-8',
        )
        (cfg_dir / 'models.toml').write_text(
            '[models.m1]\nchannel = "c1"\nmodel_id = "gpt-test"\nprotocol = "oai_chat"\ncontext_window = 16000\n'
            '[models.m1.pricing]\ninput_per_1m = 1.0\noutput_per_1m = 2.0\ncurrency = "USD"\n',
            encoding='utf-8',
        )
        (cfg_dir / 'settings.toml').write_text(
            '[selection]\nmain = "m1"\n',
            encoding='utf-8',
        )

        sid = self.store.create_session(self.work)
        for idx in range(5):
            self.store.enqueue(sid, f'turn {idx}')
            run = self.store.claim(sid)
            step = self.store.start_step(run, {'model': {'profile_id': 'm1'}})
            self.store.commit_reply(
                step,
                ModelReply(
                    text=f'ans {idx}',
                    calls=[ToolCall(id=f'c_{idx}', name='file_read', args={'path': 'a.txt'})],
                    usage={'prompt_tokens': 1_000_000, 'completion_tokens': 0},
                ),
                {'file_read': '1'},
            )
            call_id = self.store.calls(run)[0]['id']
            self.store.dispatch(call_id)
            self.store.result(call_id, 'succeeded', 'none', {'ok': True})
            self.store.finish(run, 'completed', 'done')

        latest = self.store.latest_event_seq(sid)
        empty = await self.bridge.bridge_runtime.call(
            'sessions.sync', {'session': sid, 'cursor': latest, 'limit': 128}
        )
        self.assertFalse(empty['reset'])
        self.assertEqual(empty['messages'], [])
        self.assertEqual(empty['calls'], [])
        self.assertEqual(empty['runs'], [])
        self.assertEqual(empty['usage']['steps'], 5)
        self.assertAlmostEqual(empty['usage']['estimated_cost'], 5.0, places=6)

        # Add one new turn and verify incremental sync returns ONLY the new turn's messages & calls.
        self.store.enqueue(sid, 'turn 5')
        run_new = self.store.claim(sid)
        step_new = self.store.start_step(run_new, {'model': {'profile_id': 'm1'}})
        self.store.commit_reply(
            step_new,
            ModelReply(
                text='ans 5',
                calls=[ToolCall(id='c_5', name='file_read', args={'path': 'b.txt'})],
                usage={'prompt_tokens': 1_000_000, 'completion_tokens': 0},
            ),
            {'file_read': '1'},
        )
        call_new = self.store.calls(run_new)[0]['id']
        self.store.dispatch(call_new)
        self.store.result(call_new, 'succeeded', 'none', {'ok': True})
        self.store.finish(run_new, 'completed', 'done')

        # Update pricing on disk and confirm mtime cache invalidates immediately.
        (cfg_dir / 'models.toml').write_text(
            '[models.m1]\nchannel = "c1"\nmodel_id = "gpt-test"\nprotocol = "oai_chat"\ncontext_window = 16000\n'
            '[models.m1.pricing]\ninput_per_1m = 3.0\noutput_per_1m = 6.0\ncurrency = "USD"\n',
            encoding='utf-8',
        )

        inc = await self.bridge.bridge_runtime.call(
            'sessions.sync', {'session': sid, 'cursor': latest, 'limit': 128}
        )
        self.assertFalse(inc['reset'])
        self.assertEqual({m['run'] for m in inc['messages']}, {run_new})
        self.assertEqual([c['id'] for c in inc['calls']], [call_new])
        self.assertEqual(inc['usage']['steps'], 6)
        self.assertAlmostEqual(inc['usage']['estimated_cost'], 18.0, places=6)


if __name__ == '__main__':
    unittest.main()

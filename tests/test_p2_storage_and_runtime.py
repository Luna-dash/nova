"""P2 tests: request_blobs deduplication, desktop_receipts TTL, read-only CLI lockless access, event-driven AutomationHost."""
import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest

from nova.automation.service import AutomationHost
from nova.core.types import ModelReply
from nova.request_inspection import recorded
from nova.store import archive
from nova.store.lock import HomeLock
from nova.store.sqlite import Store


class StorageAndReadOnlyTests(unittest.TestCase):
    def test_request_blobs_dedup_compress_hydrate_and_l4_interop(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with Store(root / 'state.db') as store:
                session = store.create_session(tmp)
                store.enqueue(session, 'dedup test')
                run = store.claim(session)
                big_system = {'role': 'system', 'content': {'text': '系统说明 ' * 2000}}
                big_tools = [{'name': f'tool_{i}', 'description': 'x' * 300} for i in range(25)]
                steps = []
                for idx in range(5):
                    req = {
                        'messages': [big_system, {'role': 'user', 'content': f'turn {idx}'}],
                        'tools': big_tools,
                        'media': {'sent_attachment_ids': ['att_1']},
                    }
                    step = store.start_step(run, req)
                    store.commit_reply(step, ModelReply(text=f'reply {idx}'), {})
                    steps.append((step, req))

                # All 5 steps share 2 unique compressed blobs (tools + system message).
                blob_count = store.db.execute('SELECT COUNT(*) FROM request_blobs').fetchone()[0]
                self.assertEqual(blob_count, 2)
                raw_row = store.db.execute('SELECT request_json FROM steps WHERE id=?', (steps[0][0],)).fetchone()[0]
                self.assertIn(archive.BLOB_MARKER, raw_row)
                self.assertLess(len(raw_row), 1000)

                # recorded() transparently hydrates blobs to the exact original request.
                for step, original in steps:
                    self.assertEqual(recorded(store, session, step)['request'], original)

                # status() reports blob_count and blob_bytes.
                st = archive.status(store)
                self.assertEqual(st['blob_count'], 2)
                self.assertGreater(st['blob_bytes'], 0)

    def test_desktop_receipts_ttl_prune(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with Store(root / 'state.db') as store:
                old_ts = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
                fresh_ts = datetime.now(timezone.utc).isoformat()
                with store.transaction():
                    store.db.execute(
                        'INSERT INTO desktop_receipts (id, fingerprint, result_json, created_at) VALUES (?,?,?,?)',
                        ('old-1', 'fp1', '{}', old_ts),
                    )
                    store.db.execute(
                        'INSERT INTO desktop_receipts (id, fingerprint, result_json, created_at) VALUES (?,?,?,?)',
                        ('fresh-1', 'fp2', '{}', fresh_ts),
                    )
                    store.db.execute(
                        "INSERT INTO desktop_receipts (id, fingerprint, result_json, created_at) VALUES (?,?,?,'')",
                        ('legacy-1', 'fp3', '{}'),
                    )
                deleted = store.prune_desktop_receipts(max_age_days=7, keep_latest=1)
                self.assertEqual(deleted, 1)
                remaining = {r[0] for r in store.db.execute('SELECT id FROM desktop_receipts')}
                self.assertEqual(remaining, {'fresh-1', 'legacy-1'})

    def test_readonly_cli_succeeds_while_home_lock_is_held(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / 'home'
            ws = Path(tmp) / 'ws'
            ws.mkdir()
            db_path = home / 'state.db'
            with Store(db_path) as store:
                session = store.create_session(ws)
                store.enqueue(session, 'hello')
                run = store.claim(session)
                step = store.start_step(run, {'messages': [{'role': 'user', 'content': 'hello'}], 'tools': []})
                store.commit_reply(step, ModelReply(text='world'), {})
                store.finish(run, 'completed')

            # Hold HomeLock in this process while spawning read-only CLI subprocesses.
            with HomeLock(home):
                for cli_args in (
                    ['sessions'],
                    ['inspect'],
                    ['records', 'status'],
                    ['session', 'export', session],
                    ['memory', 'health'],
                ):
                    with self.subTest(cli_args=cli_args):
                        proc = subprocess.run(
                            [sys.executable, '-X', 'utf8', '-m', 'nova', '--home', str(home), *cli_args],
                            capture_output=True, text=True, encoding='utf-8', timeout=20,
                        )
                        self.assertEqual(proc.returncode, 0, f'stderr={proc.stderr}')
                # Read-only Store refuses mutations.
                with Store(db_path, read_only=True) as ro:
                    with self.assertRaisesRegex(RuntimeError, 'read-only'):
                        with ro.transaction():
                            pass


class AutomationEventDrivenTests(unittest.IsolatedAsyncioTestCase):
    async def test_automation_host_idle_blocks_until_wake(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with Store(root / 'state.db') as store:
                bridge = SimpleNamespace(store=store, demo=True, busy=lambda _s: False)
                host = AutomationHost(bridge)
                self.assertIsNone(host._next_wait())
                ticks = []
                orig_tick = host.tick

                async def counted_tick(*a, **kw):
                    ticks.append(1)
                    return await orig_tick(*a, **kw)

                host.tick = counted_tick
                host.start()
                try:
                    await asyncio.sleep(0.08)
                    self.assertEqual(len(ticks), 1)
                    # Unrelated session events are filtered out to prevent spurious ticks.
                    other_session = store.create_session(tmp)
                    await asyncio.sleep(0.08)
                    self.assertEqual(len(ticks), 1)
                    # An event on a tracked automation session wakes AutomationHost immediately.
                    host._sessions = {other_session}
                    store.enqueue(other_session, 'tracked event')
                    await asyncio.sleep(0.08)
                    self.assertGreaterEqual(len(ticks), 2)
                    before = len(ticks)
                    await asyncio.sleep(0.15)
                    # No busy-loop ticks while idle.
                    self.assertEqual(len(ticks), before)
                finally:
                    await host.close()


if __name__ == '__main__':
    unittest.main()

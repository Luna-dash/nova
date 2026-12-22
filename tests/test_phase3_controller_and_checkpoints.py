"""Phase 3 regressions: Controller dispatch cleanup, concurrent safety, FileCheckpoints async/GC, Deliverables."""
import asyncio
import hashlib
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from plugin_fixture import PluginSpec

from nova.app import main as cli_main
from nova.core.controller import Controller
from nova.core.errors import ModelError
from nova.core.types import ModelReply, ToolCall, ToolResult
from nova.deliverables import Deliverables
from nova.file_checkpoints import FileCheckpoints, SCHEMA as FILE_CHECKPOINT_SCHEMA
from nova.model.fake import FakeModel
from nova.store.sqlite import Store
from nova.tools.registry import Registry, Tool
from nova.tools.trust import approval_kind, bind_approval


class _HideAllPolicy:
    def is_deferred(self, tool):
        return True

    def visible_tools(self, tools):
        return ()


class Phase3ControllerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / 'workspace'
        self.root.mkdir()
        self.store = Store(self.base / 'state' / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.root)

    async def test_schema_for_call_does_not_mutate_tool_schema_and_commit_records_version(self):
        async def deferred_write(args, ctx):
            return {'ok': True, 'path': args['path']}

        schema = {
            'type': 'object',
            'properties': {'path': {'type': 'string'}},
            'required': ['path'],
            'additionalProperties': False,
        }
        tool = bind_approval(
            Tool('custom_write', deferred_write, version='3.7', schema=schema,
                 requires_approval=True, may_have_effect=True),
            'local_file',
        )
        self.assertEqual(approval_kind(tool), 'local_file')
        registry = Registry([tool])
        registry.set_visibility_policy(_HideAllPolicy())

        async def reviewer(action, ctx):
            return {'decision': 'approve', 'reason': 'ok'}

        model = FakeModel([
            ModelReply(calls=(ToolCall('c1', 'custom_write', {'path': 'a.txt'}),)),
            ModelReply('done'),
        ])
        ctrl = Controller(
            self.store, self.session, model, registry,
            approval_mode='trusted',
        )
        ctrl.send('write file')
        await ctrl.drain()

        # tool.schema must not have been mutated in-place by augment_schemas.
        self.assertNotIn('approval_appeal', tool.schema['properties'])
        # Weak-key trust contract hash must remain valid after direct deferred invocation.
        self.assertEqual(approval_kind(tool), 'local_file')
        # Durable call record must store the real version from registry, not 'unknown'.
        calls = self.store.calls(ctrl.last_run)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]['tool_version'], '3.7')
        self.assertEqual(calls[0]['state'], 'succeeded')

    async def test_emergency_recover_forwards_media_overhead(self):
        recorded_recover = []

        class StubMeter:
            name = 'char'
            exact = False

            def count(self, messages, tools=()):
                return 100

        class StubContextManager:
            def __init__(self, store):
                from nova.context.contracts import ContextBudget
                self.store = store
                self.meter = StubMeter()
                self.budget = ContextBudget(window=10000, output=1000, prepare=5000, trigger=8000, target=4000)
                self.last = {}
                self.task = None
                self.retries_used = 0

            def request_messages(self, run, *, include_input_ids=False):
                return self.store.context(run, include_input_ids=include_input_ids)

            async def prepare(self, run, tools=(), *, prefix=None, media_overhead=0):
                return self.request_messages(run)

            def record_overflow_signal(self, estimate):
                pass

            async def emergency_recover(self, run, tools=(), *, prefix=None, media_overhead=0):
                recorded_recover.append(media_overhead)
                return True

            async def finish_run(self):
                pass

            async def invalidate(self):
                pass

        class StubMedia:
            def estimate_overhead(self, messages, policy, *, session=None):
                return 777

            def plan(self, messages, policy, *, session=None, budget=None, tools=(), prepared=False, protected=()):
                class Plan:
                    estimate = 200
                    def summary(self):
                        return {'attachments': 1}
                return Plan()

            def materialize(self, plan, *, session=None):
                return ({'role': 'user', 'content': 'hi'},)

        attempts = []

        class OverflowOnceModel:
            async def generate(self, request):
                attempts.append(request)
                if len(attempts) == 1:
                    raise ModelError('too long', category='context_limit', retryable=False)
                return ModelReply('recovered ok')

        ctrl = Controller(
            self.store, self.session, OverflowOnceModel(), Registry([]),
            context_manager=StubContextManager(self.store), media=StubMedia(),
        )
        ctrl.send('hello')
        await ctrl.drain()
        self.assertEqual(recorded_recover, [777])
        self.assertEqual(self.store.run(ctrl.last_run)['status'], 'completed')

    async def test_concurrent_readonly_stop_preserves_completed_call_and_live_view(self):
        fast_done = asyncio.Event()
        slow_started = asyncio.Event()
        release_slow = asyncio.Event()
        live_during_slow = []

        async def fast_read(args, ctx):
            await slow_started.wait()
            ctx.emit('fast chunk')
            fast_done.set()
            return ToolResult({'value': 'kept'}, effect='none')

        async def slow_read(args, ctx):
            slow_started.set()
            await fast_done.wait()
            # Wait deterministically until fast_read's _execute finally switches ctrl.live.
            for _ in range(200):
                if ctrl.live and ctrl.live['tool'] == 'slow_read':
                    break
                await asyncio.sleep(0.005)
            live_during_slow.append(dict(ctrl.live) if ctrl.live else None)
            await release_slow.wait()
            return ToolResult({'value': 'late'}, effect='none')

        tools = Registry([
            Tool('fast_read', fast_read, may_have_effect=False, concurrent_safe=True),
            Tool('slow_read', slow_read, may_have_effect=False, concurrent_safe=True),
        ])
        model = FakeModel([
            ModelReply(calls=(
                ToolCall('c_fast', 'fast_read', {}),
                ToolCall('c_slow', 'slow_read', {}),
            )),
            ModelReply('should not reach'),
        ])
        ctrl = Controller(self.store, self.session, model, tools)
        ctrl.send('read two files')
        drain_task = asyncio.create_task(ctrl.drain())

        await asyncio.wait_for(fast_done.wait(), timeout=2.0)
        # Wait until slow_read has inspected ctrl.live after fast_read completed.
        for _ in range(50):
            if live_during_slow:
                break
            await asyncio.sleep(0.01)
        self.assertTrue(live_during_slow)
        self.assertIsNotNone(live_during_slow[0])
        self.assertEqual(live_during_slow[0]['tool'], 'slow_read')

        ctrl.stop()
        await asyncio.wait_for(drain_task, timeout=2.0)

        self.assertIsNone(ctrl.live)
        calls = {c['tool_name']: c for c in self.store.calls(ctrl.last_run)}
        self.assertEqual(calls['fast_read']['state'], 'succeeded')
        self.assertEqual(json.loads(calls['fast_read']['result_json']), {'value': 'kept'})
        self.assertEqual(calls['slow_read']['state'], 'cancelled')
        self.assertEqual(json.loads(calls['slow_read']['result_json'])['reason'], 'cancelled_in_flight')
        self.assertEqual(self.store.run(ctrl.last_run)['status'], 'cancelled')

    async def test_concurrent_readonly_outer_cancel_preserves_completed_call(self):
        fast_done = asyncio.Event()
        slow_started = asyncio.Event()

        async def fast_read(args, ctx):
            await slow_started.wait()
            fast_done.set()
            return ToolResult({'value': 'kept_on_cancel'}, effect='none')

        async def slow_read(args, ctx):
            slow_started.set()
            await asyncio.sleep(10)
            return ToolResult({'value': 'never'}, effect='none')

        tools = Registry([
            Tool('fast_read', fast_read, may_have_effect=False, concurrent_safe=True),
            Tool('slow_read', slow_read, may_have_effect=False, concurrent_safe=True),
        ])
        model = FakeModel([
            ModelReply(calls=(
                ToolCall('c_fast', 'fast_read', {}),
                ToolCall('c_slow', 'slow_read', {}),
            )),
        ])
        ctrl = Controller(self.store, self.session, model, tools)
        ctrl.send('read two files')
        drain_task = asyncio.create_task(ctrl.drain())
        await asyncio.wait_for(fast_done.wait(), timeout=2.0)
        drain_task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await drain_task

        calls = {c['tool_name']: c for c in self.store.calls(ctrl.last_run)}
        self.assertEqual(calls['fast_read']['state'], 'succeeded')
        self.assertEqual(json.loads(calls['fast_read']['result_json']), {'value': 'kept_on_cancel'})
        self.assertEqual(calls['slow_read']['state'], 'cancelled')

    async def test_concurrent_readonly_outer_cancel_after_wrapper_exit_preserves_completed_call(self):
        fast_done = asyncio.Event()
        slow_started = asyncio.Event()

        async def fast_read(args, ctx):
            await slow_started.wait()
            fast_done.set()
            return ToolResult({'value': 'kept_on_cancel'}, effect='none')

        async def slow_read(args, ctx):
            slow_started.set()
            await asyncio.sleep(10)
            return ToolResult({'value': 'never'}, effect='none')

        tools = Registry([
            Tool('fast_read', fast_read, may_have_effect=False, concurrent_safe=True),
            Tool('slow_read', slow_read, may_have_effect=False, concurrent_safe=True),
        ])
        model = FakeModel([
            ModelReply(calls=(
                ToolCall('c_fast', 'fast_read', {}),
                ToolCall('c_slow', 'slow_read', {}),
            )),
        ])
        ctrl = Controller(self.store, self.session, model, tools)
        ctrl.send('read two files')
        drain_task = asyncio.create_task(ctrl.drain())
        await asyncio.wait_for(fast_done.wait(), timeout=2.0)
        for _ in range(200):
            if ctrl.live and ctrl.live['tool'] == 'slow_read':
                break
            await asyncio.sleep(0.005)
        self.assertIsNotNone(ctrl.live)
        self.assertEqual(ctrl.live['tool'], 'slow_read')
        drain_task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await drain_task

        calls = {c['tool_name']: c for c in self.store.calls(ctrl.last_run)}
        self.assertEqual(calls['fast_read']['state'], 'succeeded')
        self.assertEqual(json.loads(calls['fast_read']['result_json']), {'value': 'kept_on_cancel'})
        self.assertEqual(calls['slow_read']['state'], 'cancelled')

    async def test_sequential_write_outer_cancel_after_tool_return_preserves_confirmed_result(self):
        write_done = asyncio.Event()

        async def write_once(args, ctx):
            write_done.set()
            return ToolResult({'written': 1}, effect='confirmed')

        tools = Registry([Tool('write_once', write_once, may_have_effect=True)])
        model = FakeModel([
            ModelReply(calls=(ToolCall('c_write', 'write_once', {}),)),
        ])
        ctrl = Controller(self.store, self.session, model, tools)
        ctrl.send('write once')
        drain_task = asyncio.create_task(ctrl.drain())
        await asyncio.wait_for(write_done.wait(), timeout=2.0)
        drain_task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await drain_task

        calls = {c['tool_name']: c for c in self.store.calls(ctrl.last_run)}
        self.assertEqual(calls['write_once']['state'], 'succeeded')
        self.assertEqual(calls['write_once']['effect'], 'confirmed')
        self.assertEqual(json.loads(calls['write_once']['result_json']), {'written': 1})
        self.assertEqual(self.store.run(ctrl.last_run)['status'], 'cancelled')


class Phase3CheckpointsAndDeliverablesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / 'workspace'
        self.root.mkdir()
        self.store = Store(self.base / 'state' / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.root)
        self.files = FileCheckpoints(self.store)

    async def test_async_checkpoint_offloads_scan_and_recovers_with_large_file_present(self):
        self.files.configure(self.session, True)
        (self.root / 'app.txt').write_text('v1', encoding='utf-8')
        (self.root / 'big.bin').write_bytes(b'X' * 64)

        main_tid = threading.get_ident()
        scan_tids = []
        orig_scan = self.files._scan_full

        def tracked_scan(root):
            scan_tids.append(threading.get_ident())
            return orig_scan(root)

        async def edit_app(args, ctx):
            (self.root / 'app.txt').write_text('v2', encoding='utf-8')
            return {'ok': True}

        with patch('nova.file_checkpoints.MAX_FILE', 16), patch.object(self.files, '_scan_full', side_effect=tracked_scan):
            ctrl = Controller(
                self.store, self.session,
                FakeModel([ModelReply(calls=(ToolCall('e1', 'edit_app', {}),)), ModelReply('done')]),
                Registry([Tool('edit_app', edit_app)]),
                plugins=(PluginSpec('test.checkpoints', request_files=self.files),),
            )
            ctrl.send('edit')
            await ctrl.drain()

            # Both start and end checkpoint scans ran off the event-loop thread.
            self.assertEqual(len(scan_tids), 2)
            self.assertTrue(all(tid != main_tid for tid in scan_tids))

            cps = self.files.list(self.session)['checkpoints']
            self.assertEqual([c['phase'] for c in cps], ['start', 'end'])
            self.assertTrue(all(c['complete'] for c in cps))

            plan = await self.files.preview_async(self.session, cps[0]['id'])
            self.assertEqual([c['path'] for c in plan['changes']], ['app.txt'])
            self.assertEqual(plan['skipped_large'], ['big.bin'])
            result = self.files.apply(self.session, plan['id'])
            self.assertEqual(result['status'], 'completed')
            self.assertEqual((self.root / 'app.txt').read_text(encoding='utf-8'), 'v1')
            # Large skipped file was never deleted or altered.
            self.assertEqual((self.root / 'big.bin').read_bytes(), b'X' * 64)

    async def test_session_branches_decoupled_and_checkpoint_object_gc(self):
        # file_checkpoints.SCHEMA no longer owns session_branches DDL.
        self.assertFalse(any('session_branches' in stmt for stmt in FILE_CHECKPOINT_SCHEMA))
        # Store migrations still create session_branches.
        table = self.store.db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='session_branches'"
        ).fetchone()
        self.assertIsNotNone(table)

        (self.root / 'keep.txt').write_text('keep-data', encoding='utf-8')
        cp = self.files.capture(self.session, None, 'start')
        keep_hash = cp['manifest']['keep.txt']['hash']

        # Create a referenced preview object, an unreferenced orphan object, and a non-hash temp file.
        (self.root / 'keep.txt').write_text('preview-data', encoding='utf-8')
        plan = self.files.preview(self.session, cp['id'])
        preview_hash = hashlib.sha256(b'preview-data').hexdigest()
        self.assertTrue((self.files.objects / preview_hash).exists())

        orphan_hash = self.files.put(b'orphan-blob-content')
        temp_file = self.files.objects / '.tmp-in-flight'
        temp_file.write_bytes(b'partial')

        dry = self.files.gc_objects(apply=False)
        self.assertFalse(dry['applied'])
        self.assertEqual(dry['orphan_objects'], 1)
        self.assertEqual(dry['removed_objects'], 0)
        self.assertTrue((self.files.objects / orphan_hash).exists())

        # CLI dry-run and apply via `nova records gc-checkpoints`
        out_dry = io.StringIO()
        with redirect_stdout(out_dry):
            rc = cli_main(['--home', str(self.base / 'state'), 'records', 'gc-checkpoints'])
        self.assertEqual(rc, 0)
        cli_dry = json.loads(out_dry.getvalue())
        self.assertEqual(cli_dry['orphan_objects'], 1)
        self.assertEqual(cli_dry['removed_objects'], 0)

        out_apply = io.StringIO()
        with redirect_stdout(out_apply):
            rc = cli_main(['--home', str(self.base / 'state'), 'records', 'gc-checkpoints', '--apply'])
        self.assertEqual(rc, 0)
        cli_applied = json.loads(out_apply.getvalue())
        self.assertTrue(cli_applied['applied'])
        self.assertEqual(cli_applied['removed_objects'], 1)

        self.assertFalse((self.files.objects / orphan_hash).exists())
        self.assertTrue((self.files.objects / keep_hash).exists())
        self.assertTrue((self.files.objects / preview_hash).exists())
        self.assertTrue(temp_file.exists())
        # Restore plan still works cleanly after GC.
        self.assertEqual(self.files.apply(self.session, plan['id'], confirm_conflicts=True)['status'], 'completed')

    async def test_deliverables_extensionless_preview_and_safe_openable_policy(self):
        (self.root / 'Dockerfile').write_text('FROM python:3.12\n', encoding='utf-8')
        (self.root / 'config.yaml').write_text('mode: trusted\n', encoding='utf-8')
        (self.root / 'diagram.svg').write_text('<svg></svg>', encoding='utf-8')
        (self.root / 'helper.py').write_text('print(1)\n', encoding='utf-8')
        (self.root / 'script.js').write_text('console.log(1);\n', encoding='utf-8')
        (self.root / 'run.bat').write_text('@echo hi\n', encoding='utf-8')

        self.store.enqueue(self.session, 'Deliverables test')
        run = self.store.claim(self.session)
        artifacts = [
            {'path': 'Dockerfile', 'title': 'Dockerfile'},
            {'path': 'config.yaml', 'title': 'Config'},
            {'path': 'diagram.svg', 'title': 'Diagram'},
            {'path': 'helper.py', 'title': 'Helper'},
            {'path': 'script.js', 'title': 'Script'},
            {'path': 'run.bat', 'title': 'Batch'},
        ]
        value = {'status': 'completed', 'summary': 'Done', 'artifacts': artifacts}
        step = self.store.start_step(run, {})
        self.store.commit_reply(step, ModelReply(calls=(ToolCall('r1', 'report_task', value),)), {'report_task': '1'})
        call_id = self.store.calls(run)[-1]['id']
        self.store.dispatch(call_id, may_have_effect=False)
        self.store.result(call_id, 'succeeded', 'none', value)

        service = Deliverables(self.store)
        docker_info = service.inspect(self.session, call_id, 0)
        self.assertEqual(docker_info['state'], 'available')
        self.assertEqual(docker_info['kind'], 'text')
        self.assertFalse(docker_info['openable'])
        self.assertIn('FROM python:3.12', service.preview(self.session, call_id, 0)['text'])

        yaml_info = service.inspect(self.session, call_id, 1)
        self.assertTrue(yaml_info['openable'])
        self.assertEqual(yaml_info['kind'], 'text')

        svg_info = service.inspect(self.session, call_id, 2)
        self.assertTrue(svg_info['openable'])
        self.assertEqual(svg_info['kind'], 'text')

        # Executable / script extensions stay strictly non-openable externally on Windows/macOS/Linux.
        for idx in (3, 4, 5):
            info = service.inspect(self.session, call_id, idx)
            self.assertFalse(info['openable'], f'Expected openable=False for {artifacts[idx]["path"]}')
            with self.assertRaisesRegex(ValueError, 'external_open_denied'):
                service.action(self.session, call_id, idx, 'open')


if __name__ == '__main__':
    unittest.main()

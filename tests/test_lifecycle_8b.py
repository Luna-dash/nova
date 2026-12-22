"""8B lifecycle regressions: weak trust contracts, plugin unbind, job handles, and idle LRU eviction."""
from __future__ import annotations

import asyncio
import copy
from dataclasses import replace
import gc
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock
import weakref

from nova.automation.tools import AutomationTools
from nova.core.approval import snapshot as approval_snapshot
from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolContext
from nova.delegation.service import DelegationService, WorkerProfile
from nova.delegation.tools import DelegationTools
from nova.desktop import DesktopBridge
from nova.execution import ExecutionHost
from nova.model.fake import FakeModel
from nova.model.transport import make_httpx_client
from nova.project.tools import ProjectTools
from nova.store.sqlite import Store
from nova.tools import trust
from nova.tools.activation import ToolActivationPlugin
from nova.tools.background import BackgroundJobManager
from nova.tools.registry import Registry, Tool


def _collect_until_dead(ref: weakref.ref, rounds: int = 4) -> bool:
    for _ in range(rounds):
        gc.collect()
        if ref() is None:
            return True
    return ref() is None


class TrustWeakContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.work = self.home / 'work'
        self.work.mkdir()
        self.store = Store(self.home / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.work)

    def test_all_controller_binding_plugins_reclaim_through_bindings_and_implementations(self):
        prof = WorkerProfile('default', 'main')
        svc = DelegationService(self.store, (prof,), parent_tools=lambda _sid: (), budget_scope='session')
        cases = [
            ('ToolActivationPlugin', lambda: ToolActivationPlugin(self.store, self.session)),
            ('DelegationTools', lambda: DelegationTools(svc, prof, lambda *a, **k: FakeModel(), mode='auto')),
            ('ProjectTools', lambda: ProjectTools(self.store)),
            ('AutomationTools(session=None)', lambda: AutomationTools(self.store)),
        ]
        for label, factory in cases:
            with self.subTest(plugin=label):
                gc.collect()
                before_bindings = set(trust._BINDINGS)
                before_impls = set(trust._IMPLEMENTATIONS)

                ctrl = Controller(
                    self.store,
                    self.session,
                    FakeModel([ModelReply(text='ok')]),
                    Registry(),
                    plugins=(factory(),),
                )
                tool_ids = [id(t) for t in ctrl.tools.declared()]
                for tool in ctrl.tools.declared():
                    # Exercise both _BINDINGS lookup and _IMPLEMENTATIONS registration.
                    trust.approval_kind(tool)
                    rev1 = trust.approval_revision(tool)
                    self.assertEqual(rev1, trust.approval_revision(tool))

                ctrl_ref = weakref.ref(ctrl)
                del ctrl, tool
                self.assertTrue(_collect_until_dead(ctrl_ref), f'{label} leaked Controller')
                for tid in tool_ids:
                    self.assertNotIn(tid, trust._BINDINGS)
                    self.assertNotIn(tid, trust._IMPLEMENTATIONS)
                self.assertEqual(set(trust._BINDINGS) - before_bindings, set())
                self.assertEqual(set(trust._IMPLEMENTATIONS) - before_impls, set())

    def test_callable_identity_blocks_eq_spoofing_and_supports_non_weakrefable_callables(self):
        class _SpoofEqual:
            def __call__(self, *_a, **_k):
                return {}

            def __eq__(self, _other):
                return True

        async def orig_exec(_args, _ctx):
            return {'ok': True}

        tool = trust.bind_approval(
            Tool('custom_read', orig_exec, may_have_effect=False, preview=lambda _a, _c: {}),
            'workspace_read',
        )
        ctx = ToolContext(self.work, asyncio.Event())
        snap_before = approval_snapshot(tool, {}, ctx)
        self.assertEqual(trust.approval_kind(tool), 'workspace_read')

        # Replacing execute with an object whose __eq__ always returns True must still invalidate.
        object.__setattr__(tool, 'execute', _SpoofEqual())
        self.assertIsNone(trust.approval_kind(tool))
        self.assertNotEqual(snap_before, approval_snapshot(tool, {}, ctx))

        # Copies never inherit trust or revision.
        fresh = trust.bind_approval(Tool('fresh_read', orig_exec, may_have_effect=False), 'workspace_read')
        rev = trust.approval_revision(fresh)
        for clone in (replace(fresh), copy.copy(fresh), copy.deepcopy(fresh)):
            self.assertIsNone(trust.approval_kind(clone))
            self.assertNotEqual(rev, trust.approval_revision(clone))

        # Non-weakrefable slotted callable still validates and revokes cleanly on mutation.
        class _SlottedCallable:
            __slots__ = ()

            def __call__(self, *_a, **_k):
                return {}

        slotted = trust.bind_approval(Tool('slotted_read', _SlottedCallable(), may_have_effect=False), 'workspace_read')
        self.assertEqual(trust.approval_kind(slotted), 'workspace_read')
        object.__setattr__(slotted, 'execute', _SlottedCallable())
        self.assertIsNone(trust.approval_kind(slotted))


def _desktop_args(home: Path, work: Path, *, max_idle_controllers: int | None = 32) -> SimpleNamespace:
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
        max_idle_controllers=max_idle_controllers,
    )


class PluginUnbindAndBridgeLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.work = self.home / 'work'
        self.work.mkdir()
        self.store = Store(self.home / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.work)

    async def test_plugin_lifecycle_close_unbinds_controller_references(self):
        prof = WorkerProfile('default', 'main')
        svc = DelegationService(self.store, (prof,), parent_tools=lambda _sid: (), budget_scope='session')
        activation = ToolActivationPlugin(self.store, self.session)
        delegation = DelegationTools(svc, prof, lambda *a, **k: FakeModel(), mode='auto')
        projects = ProjectTools(self.store)
        automation = AutomationTools(self.store)

        ctrl = Controller(
            self.store,
            self.session,
            FakeModel([ModelReply(text='ok')]),
            Registry(),
            plugins=(activation, delegation, projects, automation),
        )
        self.assertIs(activation.controller, ctrl)
        self.assertIs(delegation.parent, ctrl)
        self.assertIs(projects.parent, ctrl)
        self.assertIs(automation.controller, ctrl)

        await ctrl.plugins.aclose()
        self.assertIsNone(activation.controller)
        self.assertIsNone(delegation.parent)
        self.assertIsNone(projects.parent)
        self.assertIsNone(automation.controller)

    async def test_desktop_bridge_delete_and_invalidate_reclaim_controllers_and_httpx_clients(self):
        args = SimpleNamespace(
            home=self.home,
            workspace=self.work,
            config_dir=self.home / 'config',
            deny_path=[],
            max_tokens=2048,
            enable_code_run=True,
            enable_file_writes=True,
            approval_mode='trusted',
            no_context_notes=True,
        )
        bridge = DesktopBridge(self.store, args, demo=False)
        self.addAsyncCleanup(bridge.close)

        client_refs: weakref.WeakSet = weakref.WeakSet()
        ctrl_refs: weakref.WeakSet = weakref.WeakSet()
        closed_count = 0

        class _OwnedHTTPModel:
            def __init__(self):
                self.client = make_httpx_client()
                client_refs.add(self.client)

            async def generate(self, _req):
                return ModelReply(text='ok')

            async def aclose(self):
                nonlocal closed_count
                closed_count += 1
                await self.client.aclose()

        bridge._make_model = lambda *a, **k: _OwnedHTTPModel()

        gc.collect()
        before_bindings = set(trust._BINDINGS)

        for _ in range(12):
            sid = self.store.create_session(self.work)
            await bridge.handle({'op': 'send', 'session': sid, 'text': 'hello'})
            ctrl_refs.add(bridge.controllers[sid])
            await asyncio.wait_for(bridge.tasks[sid], 10)
            await bridge.handle({'op': 'delete', 'session': sid})

        # Same-session invalidate_idle_controllers rebuild loop.
        reused = self.store.create_session(self.work)
        for _ in range(6):
            await bridge.handle({'op': 'send', 'session': reused, 'text': 'again'})
            ctrl_refs.add(bridge.controllers[reused])
            await asyncio.wait_for(bridge.tasks[reused], 10)
            await bridge.invalidate_idle_controllers()

        self.assertEqual(closed_count, 18)
        self.assertEqual(bridge.controllers, {})
        # Empty background managers for sessions that never ran bg_start are pruned on invalidation.
        self.assertEqual(bridge._background_managers, {})

        gc.collect()
        gc.collect()
        self.assertEqual(len(ctrl_refs), 0)
        self.assertEqual(len(client_refs), 0)
        self.assertEqual(set(trust._BINDINGS) - before_bindings, set())

    async def test_desktop_bridge_lru_evicts_oldest_idle_controllers_and_protects_active_sessions(self):
        args = SimpleNamespace(
            home=self.home,
            workspace=self.work,
            config_dir=self.home / 'config',
            deny_path=[],
            max_tokens=2048,
            enable_code_run=True,
            enable_file_writes=True,
            approval_mode='trusted',
            no_context_notes=True,
            max_idle_controllers=3,
        )
        bridge = DesktopBridge(self.store, args, demo=False)
        self.addAsyncCleanup(bridge.close)

        ctrl_refs: dict[str, weakref.ref] = {}
        closed_sessions: list[str] = []

        def _make_model(_args, *, store=None, session=None, **_kwargs):
            model = FakeModel([ModelReply(text='ok'), ModelReply(text='ok2')])

            async def _aclose():
                closed_sessions.append(session)

            model.aclose = _aclose
            return model

        bridge._make_model = _make_model

        sids = [self.store.create_session(self.work) for _ in range(5)]
        for sid in sids[:3]:
            await bridge.handle({'op': 'send', 'session': sid, 'text': 'hi'})
            ctrl_refs[sid] = weakref.ref(bridge.controllers[sid])
            await asyncio.wait_for(bridge.tasks[sid], 10)

        self.assertEqual(list(bridge.controllers), sids[:3])
        self.assertEqual(closed_sessions, [])

        # Touch sids[0] so sids[1] becomes the least-recently-used idle session.
        await bridge.handle({'op': 'send', 'session': sids[0], 'text': 'touch'})
        await asyncio.wait_for(bridge.tasks[sids[0]], 10)
        self.assertEqual(list(bridge.controllers), [sids[1], sids[2], sids[0]])

        # Mark sids[1] as compacting so it is protected and sids[2] is evicted instead.
        bridge.compacting_sessions.add(sids[1])
        try:
            await bridge.handle({'op': 'send', 'session': sids[3], 'text': 'new4'})
            ctrl_refs[sids[3]] = weakref.ref(bridge.controllers[sids[3]])
            await asyncio.wait_for(bridge.tasks[sids[3]], 10)
        finally:
            bridge.compacting_sessions.discard(sids[1])

        self.assertIn(sids[1], bridge.controllers)
        self.assertNotIn(sids[2], bridge.controllers)
        self.assertEqual(closed_sessions, [sids[2]])
        self.assertNotIn(sids[2], bridge._background_managers)
        self.assertTrue(_collect_until_dead(ctrl_refs[sids[2]]))

        # Sending a 5th session evicts sids[1] (now oldest unprotected idle) and caps steady-state idle at 3.
        await bridge.handle({'op': 'send', 'session': sids[4], 'text': 'new5'})
        ctrl_refs[sids[4]] = weakref.ref(bridge.controllers[sids[4]])
        await asyncio.wait_for(bridge.tasks[sids[4]], 10)
        self.assertEqual(len(bridge.controllers), 3)
        self.assertEqual(list(bridge.controllers), [sids[0], sids[3], sids[4]])
        self.assertEqual(closed_sessions, [sids[2], sids[1]])
        self.assertTrue(_collect_until_dead(ctrl_refs[sids[1]]))

    async def test_execution_host_detach_idle_overflow_skips_live_state_but_evicts_idle_paused(self):
        host = ExecutionHost()
        self.addAsyncCleanup(host.aclose)

        controllers = {}
        for idx in range(5):
            sid = self.store.create_session(self.work)
            model = FakeModel([ModelReply(text='ok')], delay=0.2 if idx == 0 else 0)
            model.aclose = AsyncMock()
            ctrl = Controller(self.store, sid, model, Registry())
            host.register(ctrl)
            controllers[sid] = ctrl

        sids = list(controllers)
        controllers[sids[0]].send('slow')
        busy_task = host.start(sids[0])
        controllers[sids[1]].question = {'id': 'q1'}
        controllers[sids[2]].approval = {'id': 'a1', 'decision': None}
        controllers[sids[3]].paused = True

        detached = host.detach_idle_overflow(max_idle=3)
        # 4 non-busy controllers vs max_idle=3 -> sids[1] (question) and sids[2] (approval) are protected,
        # while idle paused sids[3] IS evicted (durable queue holds live in Store, not controller memory).
        self.assertEqual([c.session for c in detached], [sids[3]])
        self.assertIn(sids[0], host.controllers)
        self.assertIn(sids[1], host.controllers)
        self.assertIn(sids[2], host.controllers)
        self.assertNotIn(sids[3], host.controllers)
        self.assertIn(sids[4], host.controllers)

        await host.release_many(detached)
        controllers[sids[3]].model.aclose.assert_awaited_once()
        await busy_task

    async def test_stopped_sessions_respect_idle_cap_and_preserve_queued_pause_semantics(self):
        args = _desktop_args(self.home, self.work, max_idle_controllers=3)
        bridge = DesktopBridge(self.store, args, demo=False)
        self.addAsyncCleanup(bridge.close)

        ctrl_refs: dict[str, weakref.ref] = {}
        created_models = 0
        closed_models = 0
        started_events: dict[str, asyncio.Event] = {}

        def _make_model(_args, *, store=None, session=None, **_kwargs):
            nonlocal created_models
            created_models += 1
            started = started_events.get(session)

            class _SlowModel(FakeModel):
                async def generate(self, request):
                    if started is not None:
                        started.set()
                    return await super().generate(request)

            model = _SlowModel([ModelReply(text=f'reply-{i}') for i in range(6)], delay=0.5 if started else 0)

            async def _aclose():
                nonlocal closed_models
                closed_models += 1

            model.aclose = _aclose
            return model

        bridge._make_model = _make_model

        # 1. Stop 8 distinct sessions (both non-idempotent and idempotent paths): cache must stay <= 3.
        stopped_sids = []
        for idx in range(8):
            sid = self.store.create_session(self.work)
            stopped_sids.append(sid)
            started_events[sid] = asyncio.Event()
            req = {'op': 'send', 'session': sid, 'text': f'stop-me-{idx}'}
            if idx % 2 == 1:
                req['submission_id'] = f'sub-stop-{idx}'
            await bridge.handle(req)
            ctrl_refs[sid] = weakref.ref(bridge.controllers[sid])
            await asyncio.wait_for(started_events[sid].wait(), 5)
            await bridge.handle({'op': 'stop', 'session': sid})
            await asyncio.wait_for(bridge.tasks[sid], 10)
            started_events.pop(sid, None)

        await asyncio.sleep(0.05)
        self.assertEqual(len(bridge.controllers), 3)
        self.assertEqual(len(bridge._background_managers), 3)
        self.assertEqual(closed_models, created_models - 3)
        for evicted_sid in stopped_sids[:-3]:
            self.assertNotIn(evicted_sid, bridge.controllers)
            self.assertTrue(_collect_until_dead(ctrl_refs[evicted_sid]))

        # 2. A stopped session WITH queued follow-up tasks keeps exact pause/resume semantics after eviction.
        s_queued = self.store.create_session(self.work)
        started_events[s_queued] = asyncio.Event()
        await bridge.handle({'op': 'send', 'session': s_queued, 'text': 'initial'})
        await asyncio.wait_for(started_events[s_queued].wait(), 5)
        await bridge.handle({'op': 'send', 'session': s_queued, 'text': 'queued-1', 'mode': 'queue'})
        await bridge.handle({'op': 'stop', 'session': s_queued})
        await asyncio.wait_for(bridge.tasks[s_queued], 10)
        started_events.pop(s_queued, None)
        self.assertEqual(len(self.store.queued_input_ids(s_queued)), 1)

        # Evict s_queued by sending 3 unrelated sessions.
        for idx in range(3):
            other = self.store.create_session(self.work)
            await bridge.handle({'op': 'send', 'session': other, 'text': f'evict-{idx}'})
            await asyncio.wait_for(bridge.tasks[other], 10)
        self.assertNotIn(s_queued, bridge.controllers)

        # Queueing another message must NOT auto-drain the held queue after eviction.
        await bridge.handle({'op': 'send', 'session': s_queued, 'text': 'queued-2', 'mode': 'queue'})
        await asyncio.wait_for(bridge.tasks[s_queued], 10)
        self.assertEqual(len(self.store.queued_input_ids(s_queued)), 2)

        # Sending a new direct message runs ONLY the new message; queued-1 and queued-2 remain held.
        await bridge.handle({'op': 'send', 'session': s_queued, 'text': 'direct-now', 'mode': 'send'})
        await asyncio.wait_for(bridge.tasks[s_queued], 10)
        self.assertEqual(len(self.store.queued_input_ids(s_queued)), 2)

        # Explicit resume_queue drains both queued tasks to completion.
        await bridge.handle({'op': 'resume_queue', 'session': s_queued})
        await asyncio.wait_for(bridge.tasks[s_queued], 10)
        self.assertEqual(len(self.store.queued_input_ids(s_queued)), 0)

    async def test_rejected_sends_do_not_leak_models_or_empty_background_managers(self):
        args = _desktop_args(self.home, self.work, max_idle_controllers=3)
        bridge = DesktopBridge(self.store, args, demo=False)
        self.addAsyncCleanup(bridge.close)

        created_models = 0
        closed_models = 0

        def _make_model(_args, *, store=None, session=None, **_kwargs):
            nonlocal created_models
            created_models += 1
            model = FakeModel([ModelReply(text='ok')])

            async def _aclose():
                nonlocal closed_models
                closed_models += 1

            model.aclose = _aclose
            return model

        bridge._make_model = _make_model

        # Fill the idle cache to capacity (3).
        base_sids = [self.store.create_session(self.work) for _ in range(3)]
        for sid in base_sids:
            await bridge.handle({'op': 'send', 'session': sid, 'text': 'warm'})
            await asyncio.wait_for(bridge.tasks[sid], 10)
        self.assertEqual(created_models, 3)
        self.assertEqual(closed_models, 0)
        self.assertEqual(len(bridge._background_managers), 3)

        # Reject 12 non-idempotent + 12 idempotent bad-attachment sends + bad continue on fresh sessions.
        for idx in range(12):
            sid_plain = self.store.create_session(self.work)
            with self.assertRaisesRegex(Exception, 'Unknown attachment'):
                await bridge.handle({
                    'op': 'send',
                    'session': sid_plain,
                    'text': 'bad-att',
                    'attachments': ['att-missing'],
                })
            sid_idem = self.store.create_session(self.work)
            with self.assertRaisesRegex(Exception, 'Unknown attachment'):
                await bridge.handle({
                    'op': 'send',
                    'session': sid_idem,
                    'text': 'bad-att-idem',
                    'attachments': ['att-missing'],
                    'submission_id': f'sub-bad-{idx}',
                })
        sid_cont = self.store.create_session(self.work)
        with self.assertRaisesRegex(Exception, 'No unfinished task'):
            await bridge.handle({'op': 'continue', 'session': sid_cont})

        # Early validation prevents allocating models, controllers, or empty managers at all.
        self.assertEqual(created_models, 3)
        self.assertEqual(closed_models, 0)
        self.assertEqual(list(bridge.controllers), base_sids)
        self.assertEqual(len(bridge._background_managers), 3)

    async def test_post_construction_send_failures_rollback_cleanly_across_all_modes(self):
        args = _desktop_args(self.home, self.work, max_idle_controllers=2)
        bridge = DesktopBridge(self.store, args, demo=False)
        self.addAsyncCleanup(bridge.close)

        created_sessions: list[str] = []
        closed_sessions: list[str] = []

        def _make_model(_args, *, store=None, session=None, **_kwargs):
            created_sessions.append(session)
            model = FakeModel([ModelReply(text='ok')])

            async def _aclose():
                closed_sessions.append(session)

            model.aclose = _aclose
            return model

        bridge._make_model = _make_model

        # Fill cache to capacity (2).
        s1 = self.store.create_session(self.work)
        s2 = self.store.create_session(self.work)
        for sid in (s1, s2):
            await bridge.handle({'op': 'send', 'session': sid, 'text': 'warm'})
            await asyncio.wait_for(bridge.tasks[sid], 10)
        self.assertEqual(len(bridge.controllers), 2)
        self.assertEqual(len(bridge._background_managers), 2)

        # (a) Idempotent DB receipt failure AFTER new controller built, registered, and s1 evicted.
        s_receipt_fail = self.store.create_session(self.work)
        self.store.db.execute(
            """CREATE TRIGGER reject_receipt_8b BEFORE INSERT ON desktop_receipts
               BEGIN SELECT RAISE(ABORT, 'receipt boom'); END"""
        )
        try:
            with self.assertRaisesRegex(Exception, 'receipt boom'):
                await bridge.handle({
                    'op': 'send',
                    'session': s_receipt_fail,
                    'text': 'will-rollback',
                    'submission_id': 'sub-receipt-fail',
                })
        finally:
            self.store.db.execute('DROP TRIGGER reject_receipt_8b')

        self.assertEqual(list(bridge.controllers), [s1, s2])
        self.assertEqual(closed_sessions, [s_receipt_fail])
        self.assertNotIn(s_receipt_fail, bridge._background_managers)
        self.assertEqual(len(bridge._background_managers), 2)

        # (b) Non-idempotent post-construction failure when _make_controller fails midway.
        s_ctor_fail = self.store.create_session(self.work)
        orig_make_ctrl = bridge._make_controller

        def _failing_make_ctrl(*a, **k):
            bridge.background_manager(s_ctor_fail)
            raise RuntimeError('ctor boom')

        bridge._make_controller = _failing_make_ctrl
        try:
            with self.assertRaisesRegex(Exception, 'ctor boom'):
                await bridge.handle({'op': 'send', 'session': s_ctor_fail, 'text': 'ctor-fail'})
        finally:
            bridge._make_controller = orig_make_ctrl

        self.assertEqual(list(bridge.controllers), [s1, s2])
        self.assertEqual(closed_sessions, [s_receipt_fail, s_ctor_fail])
        self.assertNotIn(s_ctor_fail, bridge._background_managers)

        # (c) Non-idempotent + staged_uploads failure inside ctrl.send AFTER new controller built.
        s_upload_fail = self.store.create_session(self.work)

        def _send_boom_make_ctrl(*a, **k):
            ctrl = orig_make_ctrl(*a, **k)

            def _boom(*_sa, **_sk):
                raise ValueError('send boom after upload')

            ctrl.send = _boom
            return ctrl

        bridge._make_controller = _send_boom_make_ctrl
        try:
            with self.assertRaisesRegex(Exception, 'send boom after upload'):
                await bridge.bridge_runtime.call(
                    'sessions.send',
                    {'session': s_upload_fail, 'text': 'with-upload', 'mode': 'send', 'attachments': []},
                    extras={'staged_uploads': [('note.txt', b'hello world')]},
                )
        finally:
            bridge._make_controller = orig_make_ctrl

        self.assertEqual(list(bridge.controllers), [s1, s2])
        self.assertEqual(closed_sessions, [s_receipt_fail, s_ctor_fail, s_upload_fail])
        self.assertNotIn(s_upload_fail, bridge._background_managers)
        self.assertEqual(len(bridge._background_managers), 2)

    async def test_compact_uncached_session_closes_plugins_and_prunes_empty_background_manager(self):
        args = _desktop_args(self.home, self.work, max_idle_controllers=2)
        bridge = DesktopBridge(self.store, args, demo=False)
        self.addAsyncCleanup(bridge.close)

        closed_models = 0
        closed_plugins = 0
        stub_compact = False
        tmp_ctrl_refs: list[weakref.ref] = []
        orig_make_ctrl = bridge._make_controller

        def _make_model(_args, *, store=None, session=None, **_kwargs):
            model = FakeModel([ModelReply(text='ok')])

            async def _aclose():
                nonlocal closed_models
                closed_models += 1

            model.aclose = _aclose
            return model

        def _track_make_ctrl(*a, **k):
            ctrl = orig_make_ctrl(*a, **k)
            orig_plugins_aclose = ctrl.plugins.aclose

            async def _tracked_plugins_aclose():
                nonlocal closed_plugins
                closed_plugins += 1
                await orig_plugins_aclose()

            ctrl.plugins.aclose = _tracked_plugins_aclose
            if stub_compact:
                ctrl.context_manager.compact = AsyncMock(return_value={'publication': 'nothing_to_compact'})
            tmp_ctrl_refs.append(weakref.ref(ctrl))
            return ctrl

        bridge._make_model = _make_model
        bridge._make_controller = _track_make_ctrl

        sid = self.store.create_session(self.work)
        await bridge.handle({'op': 'send', 'session': sid, 'text': 'hello'})
        await asyncio.wait_for(bridge.tasks[sid], 10)
        await bridge.invalidate_idle_controllers()
        self.assertNotIn(sid, bridge.controllers)
        self.assertNotIn(sid, bridge._background_managers)
        self.assertEqual(closed_plugins, 1)

        # (a) Failed compact (note builder disabled) still closes tmp_ctrl plugins/model and prunes manager.
        with self.assertRaisesRegex(Exception, 'Context note builder is disabled'):
            await bridge.handle({'op': 'compact', 'session': sid})
        self.assertNotIn(sid, bridge.controllers)
        self.assertNotIn(sid, bridge._background_managers)
        self.assertEqual(closed_models, 2)
        self.assertEqual(closed_plugins, 2)
        self.assertTrue(_collect_until_dead(tmp_ctrl_refs[-1]))

        # (b) Succeeding compact also closes tmp_ctrl plugins/model and prunes empty manager.
        stub_compact = True
        res = await bridge.handle({'op': 'compact', 'session': sid})
        self.assertEqual(res['result'], {'publication': 'nothing_to_compact'})
        self.assertNotIn(sid, bridge.controllers)
        self.assertNotIn(sid, bridge._background_managers)
        self.assertEqual(closed_models, 3)
        self.assertEqual(closed_plugins, 3)
        self.assertTrue(_collect_until_dead(tmp_ctrl_refs[-1]))

    async def test_post_idle_trim_converges_controllers_strictly_to_max_idle(self):
        args = _desktop_args(self.home, self.work, max_idle_controllers=2)
        bridge = DesktopBridge(self.store, args, demo=False)
        self.addAsyncCleanup(bridge.close)

        release_slow = asyncio.Event()
        slow_started = asyncio.Event()
        slow_sid_holder: list[str] = []

        def _make_model(_args, *, store=None, session=None, **_kwargs):
            if slow_sid_holder and session == slow_sid_holder[0]:
                class _GateModel(FakeModel):
                    async def generate(self, request):
                        slow_started.set()
                        await release_slow.wait()
                        return ModelReply(text='slow-done')

                return _GateModel([])
            return FakeModel([ModelReply(text='ok')])

        bridge._make_model = _make_model

        s1 = self.store.create_session(self.work)
        s2 = self.store.create_session(self.work)
        for sid in (s1, s2):
            await bridge.handle({'op': 'send', 'session': sid, 'text': 'warm'})
            await asyncio.wait_for(bridge.tasks[sid], 10)
        self.assertEqual(len(bridge.controllers), 2)

        # Start slow s3 (evicts s1 -> controllers=[s2, s3], s3 is busy).
        s3 = self.store.create_session(self.work)
        slow_sid_holder.append(s3)
        await bridge.handle({'op': 'send', 'session': s3, 'text': 'slow'})
        await asyncio.wait_for(slow_started.wait(), 5)

        # While s3 is busy, send to s4 -> non_busy=[s2, s4] == 2 so s4 registers without eviction (total=3).
        s4 = self.store.create_session(self.work)
        await bridge.handle({'op': 'send', 'session': s4, 'text': 'concurrent'})
        await asyncio.wait_for(bridge.tasks[s4], 10)
        self.assertEqual(len(bridge.controllers), 3)

        # Once s3 finishes and settles to idle, post-idle trim converges strictly back to max_idle=2.
        release_slow.set()
        await asyncio.wait_for(bridge.tasks[s3], 10)
        if bridge._idle_trim_task is not None:
            await asyncio.wait_for(bridge._idle_trim_task, 5)
        self.assertEqual(len(bridge.controllers), 2)
        self.assertEqual(len(bridge._background_managers), 2)


class BackgroundJobHandleReclamationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.work = self.home / 'work'
        self.work.mkdir()

    async def test_exited_background_jobs_release_process_handles_while_preserving_logs(self):
        mgr = BackgroundJobManager(session='sess-bg')
        self.addAsyncCleanup(mgr.aclose)
        ctx = ToolContext(self.work, asyncio.Event(), runtime_dir=self.home)

        # Warm up once to stabilize interpreter/IOCP baseline handles.
        warm = await mgr.start({'script': 'print("warm")', 'summary': 'warm', 'type': 'python', 'wait_ready': 0.5}, ctx)
        self.assertTrue(warm.success, warm.content)
        await asyncio.wait_for(mgr._jobs[warm.content['job_id']].exit_event.wait(), 8)
        gc.collect()

        try:
            import psutil
            proc = psutil.Process()
            handles_before = proc.num_handles() if os.name == 'nt' else None
        except ImportError:
            proc = None
            handles_before = None

        job_ids = []
        for idx in range(12):
            res = await mgr.start(
                {'script': f'print("job-{idx}")', 'summary': f'j{idx}', 'type': 'python', 'wait_ready': 0.5},
                ctx,
            )
            self.assertTrue(res.success, res.content)
            jid = res.content['job_id']
            job_ids.append(jid)
            job = mgr._jobs[jid]
            await asyncio.wait_for(job.exit_event.wait(), 8)
            self.assertEqual(job.state, 'exited')
            self.assertTrue(job.process_tree_terminated)
            self.assertIsNone(job.proc)
            self.assertEqual(job.readers, [])
            self.assertIsNone(job.watcher)
            self.assertIsNone(job.cleanup_task)

        # Logs and status remain fully readable for finished history jobs after handle release.
        st = await mgr.status({'job_id': job_ids[-1]}, ctx)
        self.assertTrue(st.success, st.content)
        self.assertEqual(st.content['state'], 'exited')
        self.assertEqual(st.content['exit_code'], 0)
        self.assertIn('job-11', st.content['stdout'])

        if handles_before is not None and proc is not None:
            gc.collect()
            handles_after = proc.num_handles()
            # Previously 12 exited jobs retained ~24 Windows handles; releasing proc keeps growth near zero.
            self.assertLess(
                handles_after - handles_before,
                8,
                f'Expected exited jobs not to accumulate OS handles: {handles_before} -> {handles_after}',
            )

    async def test_invalidate_preserves_non_empty_background_manager_and_prunes_empty_ones(self):
        store = Store(self.home / 'state.db')
        self.addCleanup(store.close)
        args = SimpleNamespace(
            home=self.home,
            workspace=self.work,
            config_dir=self.home / 'config',
            deny_path=[],
            max_tokens=2048,
            enable_code_run=True,
            enable_file_writes=True,
            approval_mode='trusted',
            no_context_notes=True,
        )
        bridge = DesktopBridge(store, args, demo=False)
        self.addAsyncCleanup(bridge.close)
        bridge._make_model = lambda *a, **k: FakeModel([ModelReply(text='ok')])

        s_empty = store.create_session(self.work)
        s_with_job = store.create_session(self.work)
        for sid in (s_empty, s_with_job):
            await bridge.handle({'op': 'send', 'session': sid, 'text': 'init'})
            await asyncio.wait_for(bridge.tasks[sid], 10)

        mgr = bridge.background_manager(s_with_job)
        ctx = ToolContext(self.work, asyncio.Event(), runtime_dir=self.home)
        res = await mgr.start({'script': 'print("kept")', 'summary': 'kept', 'type': 'python', 'wait_ready': 0.5}, ctx)
        self.assertTrue(res.success, res.content)
        await asyncio.wait_for(mgr._jobs[res.content['job_id']].exit_event.wait(), 8)

        await bridge.invalidate_idle_controllers()
        self.assertNotIn(s_empty, bridge._background_managers)
        self.assertIn(s_with_job, bridge._background_managers)
        self.assertIs(bridge._background_managers[s_with_job], mgr)

    async def test_stream_progress_scopes_clear_callbacks_for_captured_timer_contexts(self):
        from nova.model.stream_progress import bounded_text_call, observe_text, observe_thinking, text_progress

        loop = asyncio.get_running_loop()
        captured_handles = []

        class _Owner:
            def __init__(self):
                self.seen = []

            def on_text(self, chunk):
                self.seen.append(('text', chunk))

            def on_thinking(self, chunk):
                self.seen.append(('thinking', chunk))

        owner = _Owner()
        owner_ref = weakref.ref(owner)
        with observe_text(owner.on_text), observe_thinking(owner.on_thinking):
            # Simulate an HTTP/anyio read_timeout timer capturing the active ContextVar scope.
            handle = loop.call_later(600.0, lambda: None)
            captured_handles.append(handle)
            text_progress('hello')
            handle.cancel()

        self.assertEqual(owner.seen, [('text', 'hello')])
        del owner
        self.assertTrue(
            _collect_until_dead(owner_ref),
            'Cancelled TimerHandle context should not pin observe_text/observe_thinking callback owner',
        )

        # Also verify bounded_text_call still observes progress and clears its observer slot.
        async def _call():
            text_progress('chunk')
            return 'done'

        res = await bounded_text_call(_call, first_timeout=2.0, stall_timeout=2.0)
        self.assertEqual(res, 'done')


if __name__ == '__main__':
    unittest.main()

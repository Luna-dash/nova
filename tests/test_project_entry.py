"""Project entry must survive sessions without replay or implicit execution."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from nova.desktop import DesktopBridge
from nova.project.entry import bind_project, continuation_prompt
from nova.store.sqlite import Store


class EntryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.bridge = DesktopBridge(self.store, SimpleNamespace(home=self.root / 'home', temp_dir=self.root / 'scratch', enable_projects=True), demo=True)
        self.addAsyncCleanup(self.bridge.close)
        self.session = self.store.create_session(str(self.root))
        self.project = self.store.create_project(self.root, 'ship', ['real file'], source='user', reason='start')
        self.item = self.store.add_work_item(self.project['id'], 1, 'write', ['real file'], source='user', reason='plan')
        bind_project(self.store, self.session, self.project['id'])

    async def test_cross_session_snapshot_and_explicit_continue(self):
        second = self.store.create_session(str(self.root))
        before = len(self.store.runs(second))
        state = await self.bridge.handle(dict(op='project_bind', session=second, project=self.project['id']))
        self.assertEqual(state['ready'][0]['id'], self.item['id'])
        self.assertEqual(len(self.store.runs(second)), before)
        snap = await self.bridge.handle(dict(op='snapshot', session=second))
        self.assertEqual(snap['project']['project']['id'], self.project['id'])
        self.assertIn(self.project['id'], continuation_prompt(self.store, second))
        result = await self.bridge.handle(dict(op='project_continue', session=second, submission_id='project-test-1'))
        self.assertTrue(result['accepted'])
        await __import__('asyncio').wait_for(self.bridge.tasks[second], 3)
        self.assertEqual(len(self.store.runs(second)), before + 1)
        # A fake assistant's "done" cannot accept ledger work.
        self.assertNotEqual(self.store.work_item(self.item['id'])['state'], 'done')

    async def test_active_attempt_blocks_continue_and_workspace_is_checked(self):
        self.store.claim_work_item(self.item['id'], 1, 1, owner='worker', session_id=self.session, source='user', reason='work')
        with self.assertRaisesRegex(ValueError, 'active attempts'):
            continuation_prompt(self.store, self.session)
        other = self.root / 'other'; other.mkdir()
        session = self.store.create_session(str(other))
        with self.assertRaises(ValueError):
            bind_project(self.store, session, self.project['id'])

    async def test_pause_and_no_project_are_not_execution(self):
        unbound = self.store.create_session(str(self.root))
        with self.assertRaisesRegex(ValueError, 'No project'):
            continuation_prompt(self.store, unbound)
        self.store.revise_project(self.project['id'], 1, control='paused', source='user', reason='pause')
        with self.assertRaisesRegex(ValueError, 'paused'):
            continuation_prompt(self.store, self.session)

    async def test_desktop_creation_is_visible_and_idle(self):
        result = await self.bridge.handle(dict(op='project_create', session=self.session, goal='second', criteria=['report']))
        self.assertEqual(result['project']['goal'], 'second')
        self.assertEqual(self.store.runs(self.session), [])
        listed = await self.bridge.handle(dict(op='project_list', session=self.session))
        self.assertEqual(len(listed), 2)

    async def test_projects_disabled_by_default_gates_ops_and_tools_but_keeps_codegraph(self):
        from nova.model.fake import FakeModel
        from nova.runtime import delegation_options, make_controller

        off = DesktopBridge(self.store, SimpleNamespace(home=self.root / 'home', temp_dir=self.root / 'scratch'), demo=True)
        try:
            self.assertFalse((await off.handle({'op': 'list'}))['features']['projects'])
            snap = await off.handle(dict(op='snapshot', session=self.session))
            self.assertIsNone(snap['project'])
            for op in ('project_list', 'project_create', 'project_bind', 'project_continue'):
                with self.assertRaisesRegex(ValueError, 'projects_disabled'):
                    await off.handle(dict(op=op, session=self.session, project=self.project['id'],
                                          goal='g', criteria=['c']))
            # CodeGraph is gated by its own global plugin switch (off by default), independent of enable_projects.
            self.assertFalse((await off.handle({'op': 'list'}))['features']['codegraph'])
            self.assertIsNone(await off.handle(dict(op='project_codegraph_status', session=self.session)))
        finally:
            await off.close()

        cg_on = DesktopBridge(
            self.store,
            SimpleNamespace(home=self.root / 'home', temp_dir=self.root / 'scratch', enable_codegraph_plugin=True),
            demo=True,
        )
        try:
            feats = (await cg_on.handle({'op': 'list'}))['features']
            self.assertFalse(feats['projects'])
            self.assertTrue(feats['codegraph'])
            cg = await cg_on.handle(dict(op='project_codegraph_status', session=self.session))
            self.assertIn('state', cg)
            self.assertIn('eligibility', cg)
        finally:
            await cg_on.close()

        args_off = SimpleNamespace(workspace=self.root, home=self.root / 'home', config_dir=self.root / 'cfg',
                                   deny_path=[], max_steps=8, run_timeout=10, question_timeout=10,
                                   max_tokens=1024, no_usage=True)
        ctrl_off = make_controller(self.store, self.session, FakeModel([]), args_off)
        off_tools = {s['name'] for s in ctrl_off.tools.schemas(include_deferred=True)}
        self.assertFalse(any(name.startswith('project_') for name in off_tools))
        opts_off = delegation_options(self.store, self.session, FakeModel([]), args_off, protected_paths=())
        self.assertFalse(opts_off['work_context'].allows_binding)

        args_on = SimpleNamespace(**vars(args_off), enable_projects=True)
        ctrl_on = make_controller(self.store, self.session, FakeModel([]), args_on)
        on_tools = {s['name'] for s in ctrl_on.tools.schemas(include_deferred=True)}
        self.assertTrue(any(name.startswith('project_') for name in on_tools))
        opts_on = delegation_options(self.store, self.session, FakeModel([]), args_on, protected_paths=())
        self.assertTrue(opts_on['work_context'].allows_binding)

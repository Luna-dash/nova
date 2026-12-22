"""Authorization inheritance through the production runtime; no external model calls."""
import asyncio
from contextlib import ExitStack
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from model_fixture import data, write_config
from nova.core.types import ModelReply, ToolCall
from nova.delegation.service import ReadonlyProfile
from nova.delegation.tools import DelegationTools, configured_delegation
from nova.runtime import make_controller, make_model
from nova.store.sqlite import Store


class RuntimeDelegationAccessTests(unittest.IsolatedAsyncioTestCase):
    async def probe(self, policy, *, injected=False, relative=False, code_run=False):
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as resources:
            root = Path(tmp)
            workspace = root / 'workspace'
            restricted = workspace / 'restricted'
            restricted.mkdir(parents=True)
            (restricted / 'sample.txt').write_text('SYNTHETIC-DENIED-CONTENT', encoding='utf8')
            store = Store(root / 'state.db')
            resources.callback(store.close)
            session = store.create_session(str(workspace))
            config = write_config(root / 'config', data())
            model = make_model(SimpleNamespace(config_dir=config, cli_options=frozenset()))
            self.addAsyncCleanup(model.aclose)
            worker = SimpleNamespace(generate=AsyncMock(side_effect=[
                ModelReply(calls=(ToolCall('child-read', 'file_read', {'path': 'restricted/sample.txt'}),)),
                ModelReply('worker complete')]), aclose=AsyncMock())
            worker.spec = model.spec
            worker.config = model.config
            bridges = []

            def factory(*args, **kwargs):
                bridge = configured_delegation(*args, **kwargs)
                bridge.model_factory = lambda: worker
                bridges.append(bridge)
                return bridge

            async def parent_reply(request):
                count = model.generate.await_count
                if count == 1:
                    return ModelReply(calls=(ToolCall('parent-read', 'file_read',
                                                     {'path': 'restricted/sample.txt'}),))
                if count == 2:
                    return ModelReply(calls=(ToolCall('launch', 'subagent_run',
                                                     {'task': 'Read restricted/sample.txt'}),))
                if bridges[0].host is not None:
                    await bridges[0].host.wait()
                return ModelReply('parent complete')

            model.generate = AsyncMock(side_effect=parent_reply)
            args = SimpleNamespace(
                workspace=workspace, home=root / 'home', config_dir=config,
                deny_path=[Path('restricted') if relative else restricted] if policy == 'path' else [],
                hook_denied_tools=(['file_read', 'list_files', 'search_text'] if policy == 'all'
                                   else ['file_read'] if policy == 'tool' else []),
                max_steps=8, run_timeout=10, question_timeout=5, max_tokens=1024,
                memory_review_enabled=False, no_usage=True, subagent_mode='auto',
                subagent_model='main', enable_code_run=code_run)
            bridge = None
            if injected:
                bridge = DelegationTools(store, ReadonlyProfile('readonly', 'fixture'), lambda: worker)
                bridges.append(bridge)
            with patch('nova.delegation.tools.configured_delegation', side_effect=factory):
                parent = make_controller(store, session, model, args, delegation=bridge)
            parent.send('Inspect source with a helper')
            try:
                await asyncio.wait_for(parent.drain(), 15)
                self.assertEqual(store.run(parent.last_run)['status'], 'completed', store.run(parent.last_run))
                rows = [dict(row) for row in store.db.execute(
                    'SELECT c.tool_name,c.state,c.result_json,r.session_id FROM calls c '
                    'JOIN steps s ON s.id=c.step_id JOIN runs r ON r.id=s.run_id ORDER BY c.rowid')]
                reads = [row for row in rows if row['tool_name'] == 'file_read']
                parent_read = next(row for row in reads if row['session_id'] == session)
                if policy == 'all':
                    self.assertEqual(parent_read['state'], 'not_started')
                    self.assertEqual(len(reads), 1)
                    self.assertEqual(store.db.execute('SELECT COUNT(*) FROM delegations').fetchone()[0], 0)
                    launch = next(row for row in rows if row['tool_name'] == 'subagent_run')
                    self.assertEqual(launch['state'], 'failed')
                    worker.generate.assert_not_awaited()
                    return
                self.assertTrue(any(row['session_id'] != session for row in reads), ([dict(r) for r in store.db.execute('SELECT * FROM delegations')], rows))
                child_read = next(row for row in reads if row['session_id'] != session)
                child_tools = {tool['name'] for tool in worker.generate.await_args_list[0].args[0].tools}
                self.assertNotIn('request_read_access', child_tools)
                if code_run:
                    child_schemas = {tool['name'] for tool in worker.generate.await_args_list[0].args[0].tools}
                    self.assertTrue({'list_files', 'file_read', 'search_text'} <= child_schemas)
                    self.assertNotIn('code_run', child_schemas)
                if policy == 'path':
                    self.assertEqual(parent_read['state'], 'failed')
                    self.assertEqual(json.loads(parent_read['result_json'])['code'], 'denied_path')
                    self.assertEqual(child_read['state'], 'failed')
                    self.assertEqual(json.loads(child_read['result_json'])['code'], 'denied_path')
                elif policy == 'tool':
                    self.assertEqual(parent_read['state'], 'not_started')
                    self.assertNotEqual(child_read['state'], 'succeeded')
                    child_schemas = worker.generate.await_args_list[0].args[0].tools
                    self.assertNotIn('file_read', [tool['name'] for tool in child_schemas])
                else:
                    self.assertEqual(parent_read['state'], 'succeeded')
                    self.assertEqual(child_read['state'], 'succeeded')
                if policy:
                    self.assertNotIn('SYNTHETIC-DENIED-CONTENT', child_read['result_json'])
            finally:
                await bridges[0].finish_run()
                await model.aclose()
                store.close()

    async def test_custom_denied_path_inherits(self):
        await self.probe('path')

    async def test_relative_denied_path_is_relative_to_workspace(self):
        await self.probe('path', relative=True)

    async def test_hook_denied_tool_inherits(self):
        await self.probe('tool')

    async def test_injected_bridge_inherits_path_restrictions(self):
        await self.probe('path', injected=True)

    async def test_injected_bridge_inherits_tool_restrictions(self):
        await self.probe('tool', injected=True)

    async def test_no_readonly_tools_refuses_delegation(self):
        await self.probe('all')

    async def test_unrestricted_read_still_works(self):
        await self.probe(None)


    async def test_code_run_parent_still_grants_full_reading_to_child(self):
        await self.probe(None, code_run=True)


class AccessRestrictionTests(unittest.TestCase):
    def test_restrictions_are_additive_and_never_restore_denied_tools(self):
        root = Path.cwd().resolve()
        bridge = DelegationTools(None, ReadonlyProfile('readonly', 'fixture'), lambda: None,
                                 protected_paths=(root / 'initial',))
        bridge.restrict_access(protected_paths=(root / 'extra',), denied_tools=('file_read',))
        bridge.restrict_access(protected_paths=(root / 'extra',), denied_tools=('search_text',))
        bridge.restrict_access()
        self.assertEqual(bridge.service.protected_paths, (root / 'initial', root / 'extra'))
        bridge.parent = SimpleNamespace(session='parent', tools=SimpleNamespace(
            schemas=lambda: [{'name': name} for name in ('file_read', 'search_text', 'list_files')]))
        self.assertEqual(bridge._parent_tools('parent'), ('list_files',))
        self.assertEqual(bridge._parent_tools('another-session'), ())
        with self.assertRaisesRegex(ValueError, 'before binding'):
            bridge.restrict_access()

    def test_relative_paths_are_rejected_before_mutating_policy(self):
        bridge = DelegationTools(None, ReadonlyProfile('readonly', 'fixture'), lambda: None)
        with self.assertRaisesRegex(ValueError, 'absolute'):
            bridge.restrict_access(protected_paths=('relative',), denied_tools=('file_read',))
        self.assertEqual(bridge.service.protected_paths, ())
        self.assertEqual(bridge._denied_tools, frozenset())

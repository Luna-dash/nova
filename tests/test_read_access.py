import asyncio
import json
from pathlib import Path
import tempfile
import unittest

from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall, ToolContext
from nova.model.fake import FakeModel
from nova.store.sqlite import Store
from nova.tools.access import read_access_tool
from nova.tools.registry import Registry
from nova.tools.workspace import ReadError, Workspace, error_payload, workspace_tools


class ReadAccessTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.work = self.root / 'task'
        self.work.mkdir()
        self.source = self.root / 'src'
        self.source.mkdir()
        (self.source / 'a.py').write_text('hello', encoding='utf-8')
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.work)

    def controller(self, mode='auto', **kw):
        calls = (ToolCall('grant', 'request_read_access', {'path': str(self.source), 'reason': 'Analyze code'}),
                 ToolCall('read', 'file_read', {'path': str(self.source / 'a.py')}))
        return Controller(self.store, self.session,
                          FakeModel([ModelReply(calls=calls), ModelReply('done')]),
                          Registry([read_access_tool(self.store, self.session), *workspace_tools()]),
                          approval_mode=mode, **kw)

    async def wait_approval(self, controller):
        controller.send('Analyze source')
        task = asyncio.create_task(controller.drain())
        self.addAsyncCleanup(self.finish, task)
        async with asyncio.timeout(3):
            while controller.approval is None:
                if task.done():
                    await task
                    self.fail('No human approval requested')
                await asyncio.sleep(.001)
        self.assertEqual(self.store.access_paths(self.session), [])
        return task

    async def finish(self, task):
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def test_auto_requires_human_then_same_batch_read_works(self):
        c = self.controller()
        task = await self.wait_approval(c)
        self.assertEqual(c.approval['snapshot']['preview']['mode'], 'read')
        c.decide_approval(c.approval['id'], True)
        await task
        grants = self.store.access_paths(self.session)
        self.assertEqual(grants, [{'path': str(self.source), 'mode': 'read'}])
        results = self.store.calls(c.last_run)
        self.assertTrue(json.loads(results[0]['result_json'])['granted'])
        self.assertEqual(json.loads(results[1]['result_json'])['content'], '1: hello')
        ctx = ToolContext(self.work, asyncio.Event(), access_paths=tuple(grants))
        with self.assertRaises(ReadError) as caught:
            Workspace(ctx, (), asyncio.Event()).target(str(self.source / 'a.py'), write=True)
        self.assertEqual(error_payload(caught.exception)['reason'], 'read_only_grant')
        # Reopen the database: permission survives resume, but is session-scoped.
        with Store(self.root / 'state.db') as reopened:
            self.assertEqual(reopened.access_paths(self.session), grants)
            other = reopened.create_session(self.work)
            self.assertEqual(reopened.access_paths(other), [])

    async def test_trusted_requires_human_approval_to_grant_access(self):
        c = self.controller('trusted')
        task = await self.wait_approval(c)
        c.decide_approval(c.approval['id'], False)
        await task
        self.assertEqual(self.store.access_paths(self.session), [])

    async def test_deny_mode_does_not_grant(self):
        c = self.controller('deny')
        c.send('Analyze source')
        await c.drain()
        self.assertIsNone(c.approval)
        self.assertEqual(self.store.access_paths(self.session), [])

    async def test_cancel_does_not_grant(self):
        c = self.controller()
        task = await self.wait_approval(c)
        c.stop()
        await task
        self.assertEqual(self.store.access_paths(self.session), [])

    async def test_replaced_target_invalidates_approval(self):
        c = self.controller()
        task = await self.wait_approval(c)
        self.source.rename(self.root / 'old-src')
        self.source.mkdir()
        c.decide_approval(c.approval['id'], True)
        await task
        self.assertEqual(self.store.access_paths(self.session), [])
        self.assertEqual(json.loads(self.store.calls(c.last_run)[0]['result_json'])['reason'],
                         'approval_stale')

    async def test_grant_cannot_cover_protected_or_denied_descendants(self):
        # Obtain a real run id through Controller to keep this test on public lifecycle APIs.
        c = self.controller('deny')
        c.send('test')
        await c.drain()
        ctx = ToolContext(self.work, asyncio.Event(), run_id=c.last_run,
                          protected_paths=(self.source / 'private',))
        tool = read_access_tool(self.store, self.session)
        with self.assertRaises(ReadError) as caught:
            tool.preview({'path': str(self.source), 'reason': 'test'}, ctx)
        self.assertEqual(error_payload(caught.exception)['reason'], 'protected_path')
        ctx = ToolContext(self.work, asyncio.Event(), run_id=c.last_run)
        tool = read_access_tool(self.store, self.session, denied_paths=[self.source / 'private'])
        with self.assertRaises(ReadError) as caught:
            tool.preview({'path': str(self.source), 'reason': 'test'}, ctx)
        self.assertEqual(error_payload(caught.exception)['reason'], 'explicit_deny')

    async def test_missing_grant_and_hard_denial_have_distinct_guidance(self):
        ctx = ToolContext(self.work, asyncio.Event())
        with self.assertRaises(ReadError) as caught:
            Workspace(ctx, (), asyncio.Event()).target(str(self.source / 'a.py'))
        payload = error_payload(caught.exception)
        self.assertEqual(payload['code'], 'denied_path')
        self.assertEqual(payload['reason'], 'missing_access_grant')
        self.assertIn('request_read_access', payload['hint'])
        with self.assertRaises(ReadError) as caught:
            Workspace(ctx, (self.source,), asyncio.Event()).target(str(self.source / 'a.py'))
        self.assertEqual(error_payload(caught.exception)['reason'], 'explicit_deny')

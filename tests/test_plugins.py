"""Controller plugin lifecycle tests with real persistence and admission."""
from plugin_fixture import PluginSpec, feature
import asyncio
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolResult
from nova.store.sqlite import Store
from nova.tools.registry import Registry, Tool


class Plugin:
    def __init__(self, ident, events, *, stop_error=None, finish_error=None, tools=()):
        self.id, self.events = ident, events
        self.stop_error, self.finish_error = stop_error, finish_error
        self._tools = tools
        self.parent = None

    def tools(self):
        return self._tools

    def describe(self):
        from nova.core.plugins import Lifecycle
        return PluginSpec(self.id, tools=self.tools(), bind=self.bind,
                          lifecycle=Lifecycle(self.request_stop, self.finish_run))

    def bind(self, parent):
        self.parent = parent

    def request_stop(self):
        self.events.append(('stop', self.id))
        if self.stop_error:
            raise self.stop_error

    async def finish_run(self):
        self.events.append(('finish', self.id))
        if self.finish_error:
            raise self.finish_error


class PluginTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / 'test.db')
        self.session = self.store.create_session(self.tmp.name)
        self.events = []

    async def asyncTearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def controller(self, *plugins, tools=()):
        model = SimpleNamespace(generate=AsyncMock(return_value=ModelReply('done')))
        return Controller(self.store, self.session, model, Registry(tools), plugins=plugins)

    async def test_opt_in_and_tools(self):
        plain = self.controller()
        self.assertIsNone(feature(plain, 'research'))
        async def read(args, ctx):
            return ToolResult({'text': 'ok'})
        plugin = Plugin('research', self.events, tools=(Tool('research_read', read),))
        controller = self.controller(plugin)
        self.assertIs(feature(controller, 'research'), plugin)
        self.assertIs(plugin.parent, controller)
        self.assertIn('research_read', [item['name'] for item in controller.tools.schemas()])
        controller.send('work')
        await controller.drain()
        self.assertEqual(self.store.run(controller.last_run)['status'], 'completed')
        self.assertIn(('finish', 'research'), self.events)

    async def test_duplicate_ids_and_tools_rejected_before_bind(self):
        first = Plugin('same', self.events)
        second = Plugin('same', self.events)
        with self.assertRaises(ValueError):
            self.controller(first, second)
        self.assertIsNone(first.parent)
        async def run(args, ctx):
            return ToolResult({})
        tool = Tool('conflict', run)
        other = Plugin('other', self.events, tools=(tool,))
        with self.assertRaisesRegex(ValueError, 'Tool conflict: conflict between host and other'):
            self.controller(other, tools=(tool,))
        self.assertIsNone(other.parent)

    async def test_stop_error_still_pauses_parent_and_other_plugins(self):
        healthy = Plugin('healthy', self.events)
        broken = Plugin('broken', self.events, stop_error=RuntimeError('stop unavailable'))
        controller = self.controller(healthy, broken)
        controller.send('queued')
        with self.assertRaisesRegex(RuntimeError, 'stop unavailable'):
            controller.stop()
        self.assertTrue(controller.paused)
        self.assertTrue(controller._stop.is_set())
        self.assertEqual(self.events[-2:], [('stop', 'broken'), ('stop', 'healthy')])
        await controller.drain()
        self.assertIsNone(controller.last_run)

    async def test_finish_error_releases_parent_and_cleans_other_plugins(self):
        healthy = Plugin('healthy', self.events)
        broken = Plugin('broken', self.events, finish_error=RuntimeError('finish unavailable'))
        controller = self.controller(healthy, broken)
        controller.send('work')
        with self.assertRaisesRegex(RuntimeError, 'finish unavailable'):
            await controller.drain()
        self.assertIsNone(controller.active)
        self.assertIsNone(controller._frame)
        self.assertEqual(self.events[-2:], [('finish', 'broken'), ('finish', 'healthy')])
        self.assertEqual(self.store.run(controller.last_run)['status'], 'completed')

    async def test_cleanup_cancellation_propagates_after_other_cleanup(self):
        controller = self.controller(Plugin('healthy', self.events),
                                     Plugin('cancel', self.events, finish_error=asyncio.CancelledError()))
        controller.send('work')
        with self.assertRaises(asyncio.CancelledError):
            await controller.drain()
        self.assertIsNone(controller.active)
        self.assertEqual(self.events[-2:], [('finish', 'cancel'), ('finish', 'healthy')])


class RequestFilesTests(PluginTests):
    async def test_files_finish_after_all_cleanup_on_each_exit(self):
        for failure in (None, RuntimeError('model failed'), asyncio.CancelledError()):
            for cleanup_failure in (None, RuntimeError('cleanup failed')):
                with self.subTest(failure=type(failure).__name__, cleanup=bool(cleanup_failure)):
                    events = []
                    class Files:
                        def start(self, session, run):
                            events.append('start')
                        def before_tool(self, session, run, tool, args):
                            events.append('tool')
                        def finish(self, session, run):
                            events.append('end')
                    async def generate(request):
                        events.append('model')
                        if failure:
                            raise failure
                        return ModelReply('done')
                    c = Controller(self.store, self.session, SimpleNamespace(generate=generate), Registry(), plugins=(*((Plugin('cleanup', events, finish_error=cleanup_failure),)), PluginSpec('test.feature', request_files=Files())))
                    c.send('work')
                    try:
                        await c.drain()
                    except BaseException as exc:
                        if not isinstance(exc, (RuntimeError, asyncio.CancelledError, BaseExceptionGroup)):
                            raise
                    self.assertEqual(events.count('start'), 1)
                    self.assertEqual(events.count('end'), 1)
                    self.assertLess(events.index('start'), events.index('model'))
                    self.assertLess(events.index(('finish', 'cleanup')), events.index('end'))
                    self.assertIsNone(c.active)

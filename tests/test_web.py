"""Browser host contract tests; no user pages or network in unit tests."""
import asyncio
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from nova.core.types import ToolContext
from nova.tools.registry import Registry, argument_error
from nova.tools.web import BrowserBridge, web_tools


class StubBridge:
    def __init__(self, result=None):
        self.lock = threading.Lock()
        self.calls = []
        self.result = result or {'status': 'success', 'js_return': 'hello', 'diff': 'unchanged'}

    def connect(self):
        pass

    def scan(self, args):
        self.calls.append(('scan', args))
        return {'status': 'success', 'content': '<p>hello</p>'}

    def execute(self, args):
        self.calls.append(('execute', args))
        return self.result


class WebTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ctx = ToolContext(self.root, asyncio.Event(), call_id='web-call')
        self.bridge = StubBridge()
        self.tools = Registry(web_tools(bridge=self.bridge))

    async def execute(self, **args):
        return await self.tools.get('web_execute_js').execute({'script': 'return 1', **args}, self.ctx)

    async def test_shared_budget_and_archive_failure_preserve_effect(self):
        from dataclasses import replace
        self.bridge.result = {'status': 'success', 'js_return': 'x' * 30000}
        def broken_capture(call_id):
            raise OSError('disk full')
        tools = Registry(web_tools(bridge=self.bridge, capture_factory=broken_capture))
        for limit in (0, 1000):
            result = await tools.get('web_execute_js').execute(
                {'script': 'return 1'}, replace(self.ctx, output_limit=limit))
            self.assertTrue(result.success)
            self.assertEqual(result.effect, 'confirmed')
            self.assertLessEqual(len(result.content['preview']), limit)
            self.assertEqual(result.output_chars, limit)
            self.assertIn('archive_error', result.content)
        self.assertEqual(len(self.bridge.calls), 2)

    def test_schema_and_approval(self):
        self.assertEqual([x['name'] for x in self.tools.schemas()], ['web_scan', 'web_execute_js'])
        scan, execute = self.tools.get('web_scan'), self.tools.get('web_execute_js')
        self.assertFalse(scan.may_have_effect)
        self.assertFalse(scan.requires_approval)
        self.assertTrue(execute.requires_approval)
        self.assertTrue(execute.may_have_effect)
        self.assertIsNotNone(argument_error(execute.schema, {}))
        self.assertIsNone(argument_error(scan.schema, {}))
        self.assertIsNotNone(argument_error(scan.schema, {'unknown': True}))

    async def test_scan_and_execute(self):
        scan = await self.tools.get('web_scan').execute({}, self.ctx)
        self.assertTrue(scan.success)
        self.assertEqual(scan.effect, 'none')
        result = await self.execute(no_monitor=True, switch_tab_id='42')
        self.assertTrue(result.success)
        self.assertEqual(result.effect, 'confirmed')
        self.assertEqual(self.bridge.calls[-1][1]['switch_tab_id'], '42')
        self.assertEqual(result.content['js_return'], 'hello')

    async def test_scalar_and_json_save(self):
        for value, text in [(0, '0'), (False, 'false'), (None, 'null'), ('', ''), ({'x': 1}, '{"x": 1}')]:
            self.bridge.result = {'status': 'success', 'js_return': value}
            result = await self.execute(save_to_file='scalar.txt')
            self.assertTrue(result.success)
            self.assertEqual((self.root / 'scalar.txt').read_text(encoding='utf-8'), text)

    async def test_protocol_timeout_is_unknown(self):
        self.bridge.result = {'status': 'unknown', 'error': 'ACK received, no result'}
        result = await self.execute(save_to_file='unknown.txt')
        self.assertFalse(result.success)
        self.assertEqual(result.effect, 'unknown')
        self.assertFalse((self.root / 'unknown.txt').exists())

    async def test_save_create_overwrite_and_readback(self):
        for text in ('中文\nfirst', 'replacement'):
            self.bridge.result['js_return'] = text
            result = await self.execute(save_to_file='out.txt')
            self.assertTrue(result.success, result.content)
            self.assertEqual(result.content['saved_to_file'], 'out.txt')
            self.assertEqual((self.root / 'out.txt').read_bytes(), text.encode('utf-8'))

    async def test_invalid_save_prevents_dispatch(self):
        for path in ('../outside.txt', 'missing/out.txt', '.ssh/id_rsa'):
            result = await self.execute(save_to_file=path)
            self.assertFalse(result.success)
            self.assertEqual(result.effect, 'none')
        self.assertEqual(self.bridge.calls, [])

    async def test_denied_destination(self):
        self.tools = Registry(web_tools(bridge=self.bridge, denied_paths=[self.root / 'private']))
        (self.root / 'private').mkdir()
        result = await self.execute(save_to_file='private/out.txt')
        self.assertFalse(result.success)
        self.assertEqual(self.bridge.calls, [])

    async def test_save_failure_keeps_browser_effect(self):
        self.bridge.result['js_return'] = 'binary\x00value'
        result = await self.execute(save_to_file='out.txt')
        self.assertFalse(result.success)
        self.assertEqual(result.effect, 'confirmed')
        self.assertIn('save_error', result.content)
        self.assertFalse((self.root / 'out.txt').exists())

    async def test_large_result_bounded_and_archived(self):
        self.bridge.result['js_return'] = '文' * 90000
        captures = []
        class Capture:
            def feed(self, stream, text):
                captures.append((stream, text))
            def finish(self):
                return {'output_ref': 'archive-1', 'output_complete': True}
        self.tools = Registry(web_tools(bridge=self.bridge, capture_factory=lambda _: Capture()))
        result = await self.execute()
        self.assertTrue(result.success)
        self.assertTrue(result.content['truncated'])
        self.assertEqual(result.content['output_ref'], 'archive-1')
        self.assertEqual(json.loads(captures[0][1])['js_return'], '文' * 90000)
        self.assertLess(len(json.dumps(result.content, ensure_ascii=False)), 100000)

    async def test_real_archive_can_be_read_by_output_tool(self):
        from nova.store.sqlite import Store
        from nova.tools.output import OutputCapture, output_tools
        store = Store(self.root / 'state.db')
        self.addCleanup(store.close)
        session = store.create_session(str(self.root))
        self.bridge.result['js_return'] = '文' * 90000
        self.tools = Registry(web_tools(bridge=self.bridge,
            capture_factory=lambda call: OutputCapture(store, session, call)))
        result = await self.execute()
        archive = result.content['output_archive']
        read = await output_tools(store, session)[0].execute(
            {'output_id': archive['output_id'], 'limit': 12000}, self.ctx)
        self.assertTrue(read.success)
        self.assertIn('js_return', read.content['text'])
        self.assertTrue(read.content['complete'])
        saved = store.code_output(session, archive['output_id'])
        self.assertEqual(json.loads(saved['streams']['stdout'])['js_return'], '文' * 90000)

    async def test_bridge_exception_effect_unknown(self):
        with patch.object(self.bridge, 'execute', side_effect=RuntimeError('lost response')):
            result = await self.execute()
        self.assertFalse(result.success)
        self.assertEqual(result.effect, 'unknown')

    async def test_no_sessions_error_none(self):
        self.bridge.result = {'status': 'error', 'msg': 'no sessions'}
        result = await self.execute()
        self.assertFalse(result.success)
        self.assertEqual(result.effect, 'none')

    async def test_pre_cancelled_does_not_dispatch(self):
        self.ctx.cancelled.set()
        result = await self.execute()
        self.assertFalse(result.success)
        self.assertEqual(self.bridge.calls, [])

    async def test_cancelled_worker_does_not_save_or_race_next_call(self):
        entered, release = threading.Event(), threading.Event()
        def slow(args):
            entered.set()
            release.wait(3)
            return self.bridge.result
        with patch.object(self.bridge, 'execute', side_effect=slow):
            task = asyncio.create_task(self.execute(save_to_file='late.txt'))
            while not entered.is_set():
                await asyncio.sleep(.001)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            # A following scan is serialized behind the in-flight JS worker.
            scan = asyncio.create_task(self.tools.get('web_scan').execute({}, self.ctx))
            await asyncio.sleep(.02)
            self.assertFalse(scan.done())
            release.set()
            await scan
        self.assertFalse((self.root / 'late.txt').exists())


class GAParityTests(unittest.TestCase):
    def setUp(self):
        from nova.tools._web import page
        self.page = page
        self.bridge = BrowserBridge()
        self.driver = SimpleNamespace(default_session_id='1', get_all_sessions=lambda: [
            {'id': '1', 'url': 'https://example.com', 'title': 'test', 'connected_at': 1, 'type': 'tab'}])
        self.bridge.driver = self.driver

    def test_scan_modes_and_target(self):
        with patch.object(self.page, 'get_html', return_value='<p>hello</p>') as get:
            result = self.bridge.scan({'tabs_only': True, 'switch_tab_id': '1'})
            get.assert_not_called()
            self.assertNotIn('content', result)
            result = self.bridge.scan({'text_only': True})
            get.assert_called_once()
            self.assertIs(get.call_args.args[0].driver, self.driver)
            self.assertEqual(get.call_args.kwargs, dict(cutlist=True, maxchars=35000, text_only=True))
            self.assertEqual(result['content'], '<p>hello</p>')
            self.assertNotIn('connected_at', result['metadata']['tabs'][0])

    def test_execute_preserves_rich_monitor(self):
        expected = {'status': 'success', 'js_return': 'ok', 'diff': 'changes'}
        with patch.object(self.page, 'execute_js_rich', return_value=expected) as run:
            self.assertEqual(self.bridge.execute({'script': 'return 1', 'no_monitor': True}), expected)
            run.assert_called_once()
            self.assertEqual(run.call_args.args[0], 'return 1')
            self.assertIs(run.call_args.args[1].driver, self.driver)
            self.assertEqual(run.call_args.kwargs, dict(no_monitor=True))

    def test_invalid_explicit_target_is_not_dispatched(self):
        with patch('nova.tools._web.page.execute_js_rich') as run:
            self.assertEqual(self.bridge.execute({'script': 'return 1', 'switch_tab_id': '999'})['status'], 'error')
            run.assert_not_called()
        self.assertEqual(self.bridge.scan({'switch_tab_id': '999', 'tabs_only': True})['status'], 'error')
        self.assertEqual(self.driver.default_session_id, '1')

    def test_no_sessions(self):
        self.driver.get_all_sessions = lambda: []
        self.assertEqual(self.bridge.scan({})['status'], 'error')
        self.assertEqual(self.bridge.execute({'script': 'return 1'})['status'], 'error')


class DriverContractTests(unittest.TestCase):
    def setUp(self):
        from nova.tools._web.driver import TMWebDriver, Session
        self.driver = TMWebDriver.__new__(TMWebDriver)
        d = self.driver
        d.is_remote = False
        d.default_session_id = '101'
        d.results, d.acks, d.pending = {}, {}, set()
        d.result_lock = threading.Lock()
        self.sent = []
        def send(raw):
            msg = json.loads(raw)
            self.sent.append(msg)
            d._accept_ack(msg['id'])
        d.sessions = {'101': Session('101', {'type': 'ext_ws'}, SimpleNamespace(send_message=send))}

    def test_explicit_missing_or_disconnected_never_falls_back(self):
        for target in ['missing', 'B']:
            if target == 'B':
                from nova.tools._web.driver import Session
                self.driver.sessions['B'] = Session('B', {'type': 'ext_ws'})
                self.driver.sessions['B'].disconnect_at = 1
            with self.assertRaisesRegex(Exception, 'not connected'):
                self.driver.execute_js('window.bad=1', session_id=target)
        self.assertEqual(self.sent, [])

    def test_timeout_unknown_and_late_messages_are_discarded(self):
        d = self.driver
        result = d.execute_js('pending()', timeout=.01, session_id='101')
        self.assertEqual(result['status'], 'unknown')
        self.assertTrue(result['acknowledged'])
        self.assertNotIn('data', result)
        self.assertEqual(result['execution_id'], self.sent[0]['id'])
        d._accept_result(result['execution_id'], {'success': True, 'data': 99})
        d._accept_ack(result['execution_id'])
        self.assertFalse(d.pending or d.results or d.acks)

    def test_completed_falsy_result_and_cleanup(self):
        d = self.driver
        for value in [False, 0, None, '']:
            def send(raw):
                msg = json.loads(raw)
                d._accept_ack(msg['id'])
                d._accept_result(msg['id'], {'success': True, 'data': value})
            d.sessions['101'].ws_client.send_message = send
            self.assertEqual(d.execute_js('x', session_id='101')['data'], value)
            self.assertFalse(d.pending or d.results or d.acks)

    def test_remote_requires_capabilities_before_dispatch(self):
        d = self.driver
        d.is_remote = True
        with patch.object(d, '_remote_cmd', return_value={}) as remote:
            with self.assertRaisesRegex(RuntimeError, 'Incompatible'):
                d.execute_js('window.bad=1', session_id='101')
            remote.assert_called_once_with({'cmd': 'capabilities'})

    def test_remote_carries_explicit_target_and_unknown(self):
        d = self.driver
        d.is_remote = True
        outcome = {'status': 'unknown', 'error': 'timeout', 'execution_id': 'cmd'}
        with patch.object(d, '_remote_cmd', side_effect=[{'protocol': 'nova-web-2'}, {'r': outcome}]) as remote:
            self.assertEqual(d.execute_js('x', session_id='B'), outcome)
            self.assertEqual(remote.call_args.args[0]['sessionId'], 'B')

    def test_rich_unknown_skips_postprocessing(self):
        from nova.tools._web.page import execute_js_rich
        d = SimpleNamespace(default_session_id='101', get_session_dict=lambda: {'101': 'x'},
                            execute_js=lambda code: {'status': 'unknown', 'error': 'timeout'})
        result = execute_js_rich('x', d, no_monitor=True)
        self.assertEqual(result['status'], 'unknown')
        self.assertNotIn('js_return', result)

    def test_protocol_command_auto_no_monitor_and_timeout(self):
        from nova.tools.web import _is_protocol_command
        self.assertTrue(_is_protocol_command('{"cmd":"tabs"}'))
        self.assertTrue(_is_protocol_command('  {"cmd":"batch","commands":[]}'))
        self.assertFalse(_is_protocol_command('return 1'))
        self.assertFalse(_is_protocol_command('{"not_cmd": 1}'))

        bridge = BrowserBridge()
        driver = SimpleNamespace(default_session_id='1', get_all_sessions=lambda: [
            {'id': '1', 'url': 'https://example.com', 'title': 'test', 'connected_at': 1, 'type': 'tab'}])
        bridge.driver = driver
        with patch('nova.tools._web.page.execute_js_rich', return_value={'status': 'success'}) as run:
            bridge.execute({'script': '{"cmd":"tabs"}', 'timeout': 30})
            self.assertEqual(run.call_args.kwargs, {'no_monitor': True, 'timeout': 30})

        execute_tool = Registry(web_tools(bridge=StubBridge())).get('web_execute_js')
        self.assertIsNone(argument_error(execute_tool.schema, {'script': 'return 1', 'timeout': 45}))
        self.assertIsNotNone(argument_error(execute_tool.schema, {'script': 'return 1', 'timeout': 0}))
        self.assertIsNotNone(argument_error(execute_tool.schema, {'script': 'return 1', 'timeout': 121}))

    def test_batch_partial_results_preserved_through_driver_and_rich(self):
        from nova.tools._web.page import execute_js_rich
        d = self.driver
        def send(raw):
            msg = json.loads(raw)
            d._accept_ack(msg['id'])
            d._accept_result(msg['id'], {
                'success': False,
                'data': 'step 2 failed',
                'partial_results': [{'ok': True, 'step': 0}],
                'newTabs': [],
            })
        d.sessions['101'].ws_client.send_message = send
        d.get_session_dict = lambda: {'101': 'https://example.com'}
        rich = execute_js_rich('{"cmd":"batch","commands":[]}', d, no_monitor=True, timeout=5)
        self.assertEqual(rich['status'], 'failed')
        self.assertEqual(rich['error'], 'step 2 failed')
        self.assertEqual(rich['partial_results'], [{'ok': True, 'step': 0}])

    def test_no_legacy_tmwebdriver_sop_text_in_page(self):
        from nova.tools._web import driver, page
        self.assertNotIn('tmwebdriver_sop', page.js_optHTML)
        self.assertIn('nodeInfo.set(clone, info)', page.js_optHTML)
        self.assertTrue(driver.is_allowed_ws_origin(None))
        self.assertTrue(driver.is_allowed_ws_origin('chrome-extension://abcdefghijklmnop'))
        self.assertTrue(driver.is_allowed_ws_origin('moz-extension://1234-5678'))
        for bad in ('https://evil.example', 'http://127.0.0.1:8080', 'null', '', 'file://'):
            self.assertFalse(driver.is_allowed_ws_origin(bad), bad)

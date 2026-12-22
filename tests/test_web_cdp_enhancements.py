"""Tests for pure-CDP browser enhancements (AXTree/refs, screenshots, semantic actions, monitor fallback)."""
from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
import threading
import unittest
from unittest.mock import patch

from nova.tools._web import cdp as web_cdp
from nova.tools.web import BrowserBridge, web_tools


_TINY_PNG = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='
)


class _FakeDriver:
    def __init__(self, handler, *, sessions=None):
        self._handler = handler
        self._sessions = sessions or [{'id': '101', 'title': 'Demo', 'url': 'https://example.com'}]
        self.default_session_id = str(self._sessions[0]['id'])
        self.calls: list[str] = []

    def get_all_sessions(self):
        return list(self._sessions)

    def get_session_dict(self):
        return {str(s['id']): s['url'] for s in self._sessions}

    def execute_js(self, code, timeout=15, session_id=None, cancel_event=None):
        self.calls.append(code)
        return self._handler(code, timeout=timeout, session_id=session_id)


class _Ctx:
    def __init__(self, workspace: Path, *, runtime_dir: Path | None = None, output_limit: int | None = None):
        self.workspace = workspace
        self.runtime_dir = runtime_dir or (workspace / 'rt')
        self.files_dir = None
        self.cancelled = asyncio.Event()
        self.call_id = 'call-1'
        self.output_limit = output_limit
        self.access_paths = ()
        self.access_paths_provider = None
        self.directory_binding_provider = None
        self.file_scope = 'workspace'


class _FakeAttachments:
    def __init__(self):
        self.calls = []
        self.thread_ids = []

    def import_bytes(self, session, data: bytes, *, name: str, call_id=None):
        self.thread_ids.append(threading.get_ident())
        self.calls.append((session, len(data), name, call_id))
        return {'id': 'att-png-1', 'name': name}


class AxTreeTests(unittest.TestCase):
    def test_format_ax_tree_prunes_wrappers_assigns_refs_and_redacts_passwords(self):
        nodes = [
            {'nodeId': '1', 'role': {'value': 'RootWebArea'}, 'name': {'value': 'Sign In'}, 'childIds': ['2', '3', '9']},
            # Ignored uninteresting wrapper -> children MUST be hoisted.
            {'nodeId': '2', 'parentId': '1', 'ignored': True, 'ignoredReasons': [{'name': 'uninteresting'}], 'childIds': ['4', '5']},
            # Hidden subtree -> MUST be skipped completely.
            {'nodeId': '3', 'parentId': '1', 'ignored': True, 'ignoredReasons': [{'name': 'ariaHiddenSubtree'}], 'childIds': ['8']},
            {'nodeId': '4', 'parentId': '2', 'role': {'value': 'heading'}, 'name': {'value': 'Welcome'},
             'properties': [{'name': 'level', 'value': {'value': 1}}], 'childIds': ['40']},
            # Redundant StaticText matching ancestor heading name -> collapsed.
            {'nodeId': '40', 'parentId': '4', 'role': {'value': 'StaticText'}, 'name': {'value': 'Welcome'}},
            {'nodeId': '5', 'parentId': '2', 'role': {'value': 'textbox'}, 'name': {'value': 'Password'},
             'value': {'value': 'SuperSecret123'}, 'backendDOMNodeId': 501,
             'properties': [{'name': 'protected', 'value': {'value': True}}]},
            {'nodeId': '8', 'parentId': '3', 'role': {'value': 'button'}, 'name': {'value': 'HiddenBtn'}, 'backendDOMNodeId': 801},
            {'nodeId': '9', 'parentId': '1', 'role': {'value': 'button'}, 'name': {'value': 'Submit'}, 'backendDOMNodeId': 901},
        ]
        text, ref_map, stats = web_cdp.format_ax_tree(nodes)
        self.assertIn('page "Sign In"', text)
        self.assertIn('heading(1) "Welcome"', text)
        self.assertEqual(text.count('Welcome'), 1)
        self.assertIn('textbox [e1] "Password" value="[REDACTED]"', text)
        self.assertNotIn('SuperSecret123', text)
        self.assertIn('button [e2] "Submit"', text)
        self.assertNotIn('HiddenBtn', text)
        self.assertEqual(ref_map['e1']['backend_node_id'], 501)
        self.assertEqual(ref_map['e2']['backend_node_id'], 901)
        self.assertEqual(stats['refs_count'], 2)

    def test_capture_ax_snapshot_falls_back_to_dom_scan_when_cdp_ax_fails(self):
        def handler(code, **_):
            if '"Accessibility.getFullAXTree"' in code:
                raise RuntimeError('CDP unavailable')
            return {
                'data': {
                    'title': 'Fallback Page',
                    'url': 'https://example.com',
                    'items': [
                        {'role': 'button', 'name': 'Go', 'value': '', 'selector': '#go-btn', 'href': ''},
                    ],
                }
            }

        drv = _FakeDriver(handler)
        text, ref_map, stats = web_cdp.capture_ax_snapshot(drv)
        self.assertEqual(stats['ax_source'], 'dom_fallback')
        self.assertIn('button [e1] "Go"', text)
        self.assertEqual(ref_map['e1']['selector'], '#go-btn')


class WebCdpActionsAndScreenshotTests(unittest.TestCase):
    def test_ax_scan_ref_click_fill_press_scroll_and_unknown_ref(self):
        cdp_methods = []

        def handler(code, **_):
            if code.lstrip().startswith('{'):
                msg = json.loads(code)
                if msg.get('cmd') == 'cdp':
                    cdp_methods.append((msg['method'], msg.get('params') or {}))
                    if msg['method'] == 'Accessibility.getFullAXTree':
                        return {'data': {'nodes': [
                            {'nodeId': '1', 'role': {'value': 'RootWebArea'}, 'name': {'value': 'App'}, 'childIds': ['2', '3']},
                            {'nodeId': '2', 'parentId': '1', 'role': {'value': 'textbox'}, 'name': {'value': 'Query'}, 'backendDOMNodeId': 22},
                            {'nodeId': '3', 'parentId': '1', 'role': {'value': 'button'}, 'name': {'value': 'Search'}, 'backendDOMNodeId': 33},
                        ]}}
                    return {'data': {}}
                if msg.get('cmd') == 'batch':
                    out = []
                    for c in msg['commands']:
                        cdp_methods.append((c['method'], c.get('params') or {}))
                        if c['method'] == 'DOM.getContentQuads':
                            out.append({'quads': [[100, 200, 140, 200, 140, 220, 100, 220]]})
                        elif c['method'] == 'DOM.resolveNode':
                            out.append({'object': {'objectId': 'obj-node'}})
                        elif c['method'] == 'Runtime.callFunctionOn':
                            out.append({'result': {'value': {'ok': True, 'x': 120.0, 'y': 210.0, 'value_match': 'exact', 'value_matches': True}}})
                        else:
                            out.append({})
                    return {'data': out}
            return {'data': {}}

        bridge = BrowserBridge()
        bridge.driver = _FakeDriver(handler)
        tools = {t.name: t for t in web_tools(bridge=bridge)}
        ctx = _Ctx(Path('.').resolve())

        async def run_flow():
            scan_res = await tools['web_scan'].execute({'view': 'ax'}, ctx)
            self.assertTrue(scan_res.success)
            self.assertEqual(scan_res.content['metadata']['view'], 'ax')
            self.assertEqual(scan_res.content['metadata']['refs_count'], 2)
            self.assertIn('textbox [e1] "Query"', scan_res.content['content'])
            self.assertIn('button [e2] "Search"', scan_res.content['content'])

            # Fill ref e1 with CJK text + submit
            fill_res = await tools['web_execute_js'].execute(
                {'script': json.dumps({'action': 'fill', 'ref': '@e1', 'text': '你好世界', 'submit': True}), 'no_monitor': True},
                ctx,
            )
            self.assertTrue(fill_res.success, fill_res.content)
            self.assertEqual(fill_res.content['action'], 'fill')
            self.assertEqual(fill_res.content['js_return']['cleared'], True)
            self.assertEqual(fill_res.content['js_return']['submitted'], True)

            # Click ref e2
            click_res = await tools['web_execute_js'].execute(
                {'script': json.dumps({'action': 'click', 'ref': 'e2'}), 'no_monitor': True},
                ctx,
            )
            self.assertTrue(click_res.success, click_res.content)
            self.assertEqual(click_res.content['js_return']['x'], 120.0)
            self.assertEqual(click_res.content['js_return']['y'], 210.0)

            # Press combo key
            press_res = await tools['web_execute_js'].execute(
                {'script': json.dumps({'action': 'press', 'key': 'Ctrl+Shift+P'}), 'no_monitor': True},
                ctx,
            )
            self.assertTrue(press_res.success, press_res.content)

            # Scroll wheel
            scroll_res = await tools['web_execute_js'].execute(
                {'script': json.dumps({'action': 'scroll', 'direction': 'down', 'amount': 500}), 'no_monitor': True},
                ctx,
            )
            self.assertTrue(scroll_res.success, scroll_res.content)

            # Unknown ref fails cleanly with effect='none' (never dispatched)
            bad_res = await tools['web_execute_js'].execute(
                {'script': json.dumps({'action': 'click', 'ref': 'e999'}), 'no_monitor': True},
                ctx,
            )
            self.assertFalse(bad_res.success)
            self.assertEqual(bad_res.effect, 'none')
            self.assertIn('Unknown element ref', bad_res.content['error'])

        asyncio.run(run_flow())

        methods_only = [m for m, _ in cdp_methods]
        self.assertIn('DOM.scrollIntoViewIfNeeded', methods_only)
        self.assertIn('DOM.getContentQuads', methods_only)
        self.assertIn('DOM.focus', methods_only)
        self.assertIn('Input.insertText', methods_only)
        self.assertIn('Input.dispatchMouseEvent', methods_only)
        self.assertIn('Input.dispatchKeyEvent', methods_only)
        insert_params = [p for m, p in cdp_methods if m == 'Input.insertText']
        self.assertEqual(insert_params[0]['text'], '你好世界')
        combo_down = [p for m, p in cdp_methods if m == 'Input.dispatchKeyEvent' and p.get('code') == 'KeyP' and p.get('type') == 'rawKeyDown']
        self.assertEqual(combo_down[0]['modifiers'], 10)  # Ctrl(2) | Shift(8)

    def test_quads_empty_falls_back_to_resolve_node(self):
        seen = []

        def handler(code, **_):
            msg = json.loads(code)
            if msg.get('cmd') == 'batch':
                out = []
                for c in msg['commands']:
                    seen.append(c['method'])
                    if c['method'] == 'DOM.getContentQuads':
                        out.append({'quads': []})
                    elif c['method'] == 'DOM.resolveNode':
                        out.append({'object': {'objectId': 'obj-1'}})
                    elif c['method'] == 'Runtime.callFunctionOn':
                        out.append({'result': {'value': {'x': 55.0, 'y': 75.0}}})
                    else:
                        out.append({})
                return {'data': out}
            return {'data': {}}

        drv = _FakeDriver(handler)
        x, y = web_cdp._resolve_backend_node_point(drv, 42)
        self.assertEqual((x, y), (55.0, 75.0))
        self.assertIn('DOM.resolveNode', seen)
        self.assertIn('Runtime.callFunctionOn', seen)

    def test_wait_for_polls_and_dialog_modes(self):
        polls = {'n': 0}
        seen_cmds = []

        def handler(code, **_):
            if code.lstrip().startswith('{'):
                msg = json.loads(code)
                seen_cmds.append(msg)
                return {'data': {}}
            if '__novaDialogReply' in code:
                seen_cmds.append(code)
                return {'data': True}
            polls['n'] += 1
            return {'data': {'matched': polls['n'] >= 2}}

        drv = _FakeDriver(handler)
        res = web_cdp.execute_action_rich({'action': 'wait_for', 'selector': '.ready', 'timeout': 3}, drv)
        self.assertEqual(res['status'], 'success')
        self.assertTrue(res['js_return']['matched'])
        self.assertEqual(polls['n'], 2)

        d1 = web_cdp.execute_action_rich({'action': 'dialog', 'accept': False}, drv)
        self.assertEqual(d1['status'], 'success')
        self.assertEqual(seen_cmds[-1]['method'], 'Page.handleJavaScriptDialog')
        self.assertEqual(seen_cmds[-1]['params'], {'accept': False})

        d2 = web_cdp.execute_action_rich({'action': 'dialog', 'preset': True, 'accept': True, 'prompt_text': 'ok'}, drv)
        self.assertEqual(d2['status'], 'success')
        self.assertIn('__novaDialogReply', seen_cmds[-1])

    def test_monitor_uses_native_cdp_and_downgrades_on_legacy_extension(self):
        # 1. Native NOVA extension path
        def native_handler(code, **_):
            msg = json.loads(code)
            self.assertEqual(msg['cmd'], 'cdp_monitor')
            if msg['method'] == 'start':
                return {'data': {'active': True, 'mode': 'cdp', 'tabId': 101}}
            if msg['method'] == 'read':
                return {'data': {'mode': 'cdp', 'active': True, 'console': [{'level': 'error', 'text': 'boom'}], 'network': [{'status': 500, 'url': '/api'}]}}
            return {'data': {'mode': 'cdp', 'stopped': True}}

        drv_native = _FakeDriver(native_handler)
        s1 = web_cdp.execute_action_rich({'action': 'monitor_start'}, drv_native)
        self.assertEqual(s1['js_return']['mode'], 'cdp')
        r1 = web_cdp.execute_action_rich({'action': 'monitor_read', 'clear': True}, drv_native)
        self.assertEqual(r1['js_return']['network'][0]['status'], 500)
        e1 = web_cdp.execute_action_rich({'action': 'monitor_stop'}, drv_native)
        self.assertTrue(e1['js_return']['stopped'])

        # 2. Legacy GA extension path -> smooth downgrade to injected page hook
        def legacy_handler(code, **_):
            if code.lstrip().startswith('{'):
                msg = json.loads(code)
                if msg.get('cmd') == 'cdp_monitor':
                    raise RuntimeError('Unknown cmd: cdp_monitor')
            if 'window.__novaMonitor.read' in code:
                return {'data': {'mode': 'injected_fallback', 'active': True, 'console': [], 'network': [{'status': 403}]}}
            if 'window.__novaMonitor.stop' in code:
                return {'data': {'mode': 'injected_fallback', 'stopped': True}}
            return {'data': {'active': True, 'mode': 'injected_fallback'}}

        drv_legacy = _FakeDriver(legacy_handler)
        s2 = web_cdp.execute_action_rich({'action': 'monitor_start', 'all_requests': True}, drv_legacy)
        self.assertEqual(s2['status'], 'success')
        self.assertEqual(s2['js_return']['mode'], 'injected_fallback')
        self.assertIn('NOVA WebLink', s2['js_return']['note'])
        r2 = web_cdp.execute_action_rich({'action': 'monitor_read'}, drv_legacy)
        self.assertEqual(r2['js_return']['network'][0]['status'], 403)
        e2 = web_cdp.execute_action_rich({'action': 'monitor_stop'}, drv_legacy)
        self.assertTrue(e2['js_return']['stopped'])

    def test_web_scan_screenshot_registers_attachment_on_event_loop_and_survives_truncation(self):
        b64_png = base64.b64encode(_TINY_PNG).decode('ascii')

        def handler(code, **_):
            if code.lstrip().startswith('{'):
                msg = json.loads(code)
                if msg.get('method') == 'Page.captureScreenshot':
                    return {'data': {'data': b64_png}}
                if msg.get('method') == 'Accessibility.getFullAXTree':
                    return {'data': {'nodes': [
                        {'nodeId': '1', 'role': {'value': 'RootWebArea'}, 'name': {'value': 'Huge'}, 'childIds': ['2']},
                        {'nodeId': '2', 'parentId': '1', 'role': {'value': 'StaticText'}, 'name': {'value': 'X' * 120}},
                    ]}}
            if 'cross_origin_iframes' in code:
                return {'data': {
                    'rects': [], 'viewport': [1, 1], 'page': [1, 1], 'scroll': [0, 0], 'dpr': 1,
                    'cross_origin_iframes': 0, 'uninspected_iframes': 0, 'complete': True,
                }}
            return {'data': ''}

        bridge = BrowserBridge()
        bridge.driver = _FakeDriver(handler)
        att = _FakeAttachments()
        tools = {t.name: t for t in web_tools(bridge=bridge, attachments=att, session='sess-1')}
        # Tiny output_limit forces bound() truncation to verify attachment metadata survives!
        ctx = _Ctx(Path('.').resolve(), output_limit=220)

        async def run_scan():
            loop_tid = threading.get_ident()
            res = await tools['web_scan'].execute({'view': 'ax', 'screenshot': True, 'full_page': True}, ctx)
            return loop_tid, res

        loop_tid, res = asyncio.run(run_scan())
        self.assertTrue(res.success, res.content)
        self.assertNotIn('__screenshot_png', res.content)
        self.assertEqual(res.content['artifact_id'], 'att-png-1')
        self.assertEqual(res.content['attachments'], [{'artifact_id': 'att-png-1'}])
        self.assertIn('[image:att-png-1]', res.content['screenshot'])
        # Attachment registration MUST execute on the asyncio event-loop thread.
        self.assertEqual(att.thread_ids, [loop_tid])
        self.assertEqual(att.calls[0][0], 'sess-1')
        self.assertEqual(att.calls[0][1], len(_TINY_PNG))

    def test_preview_exposes_semantic_action_name(self):
        from nova.tools.registry import Registry, argument_error
        bridge = BrowserBridge()
        bridge.driver = _FakeDriver(lambda *a, **kw: {'data': {}})
        tool_list = web_tools(bridge=bridge)
        reg = Registry(tool_list)
        self.assertEqual([t.name for t in reg.declared()], ['web_scan', 'web_execute_js'])
        self.assertIsNone(argument_error(reg.get('web_scan').schema, {'view': 'ax', 'screenshot': True, 'full_page': True}))
        self.assertIsNotNone(argument_error(reg.get('web_scan').schema, {'view': 'invalid'}))
        tools = {t.name: t for t in tool_list}
        ctx = _Ctx(Path('.').resolve())
        prev = tools['web_execute_js'].preview({'script': json.dumps({'action': 'click', 'ref': 'e3'})}, ctx)
        self.assertEqual(prev['action'], 'click')
        self.assertEqual(prev['target_tab']['id'], '101')

    def test_extension_manifest_and_monitor_wiring(self):
        ext_dir = Path(__file__).resolve().parents[1] / 'src' / 'nova' / 'tools' / '_web' / 'extension'
        manifest = json.loads((ext_dir / 'manifest.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['name'], 'NOVA WebLink')
        self.assertEqual(manifest['version'], '2.2')
        self.assertNotIn('Cookie viewer', manifest.get('description', ''))
        for prefix in ('icon', 'icon-offline'):
            for size in (16, 32, 48, 128):
                icon_file = ext_dir / 'icons' / f'{prefix}-{size}.png'
                self.assertTrue(icon_file.is_file() and icon_file.stat().st_size > 100, str(icon_file))
        bg = (ext_dir / 'background.js').read_text(encoding='utf-8')
        self.assertIn("msg.cmd === 'cdp_monitor'", bg)
        self.assertIn("msg.cmd === 'cdp_detach'", bg)
        self.assertIn('chrome.debugger.onEvent.addListener', bg)
        self.assertIn('ensureDebugger', bg)
        self.assertIn('handleCdpDetach', bg)
        self.assertIn('detachAllDebuggers', bg)
        self.assertIn('DEBUGGER_IDLE_MS', bg)
        self.assertIn('extension_version: EXT_VERSION', bg)
        self.assertIn("msg.cmd === 'set_ws_port'", bg)
        self.assertIn("msg.cmd === 'reconnect'", bg)
        self.assertIn('chrome.action.setIcon', bg)
        self.assertIn('chrome.action.setBadgeText', bg)
        self.assertEqual(bg.count('127.0.0.1:18765'), 2)
        popup_html = (ext_dir / 'popup.html').read_text(encoding='utf-8')
        popup_js = (ext_dir / 'popup.js').read_text(encoding='utf-8')
        self.assertIn('NOVA WebLink', popup_html)
        self.assertIn('id="wsPort"', popup_html)
        self.assertIn('id="extVer"', popup_html)
        self.assertNotIn('Cookies', popup_html)
        self.assertNotIn('fetchCookies', popup_js)
        content_js = (ext_dir / 'content.js').read_text(encoding='utf-8')
        self.assertNotIn('ljq-ind', content_js)
        self.assertNotIn('createElement', content_js)
        self.assertIn('novaWeblinkConnected', content_js)
        dialogs = (ext_dir / 'disable_dialogs.js').read_text(encoding='utf-8')
        self.assertIn('__novaDialogReply', dialogs)
        self.assertIn('if (!reply) return _origConfirm(msg)', dialogs)
        self.assertIn('if (!reply) return _origAlert(msg)', dialogs)
        self.assertIn('if (!reply) return _origPrompt(msg, def)', dialogs)

    def test_runtime_wires_attachments_into_web_tools(self):
        import tempfile
        from types import SimpleNamespace
        import nova.runtime as rt
        from nova.store.sqlite import Store
        import nova.tools.web as web_mod

        captured = {}
        orig_web_tools = web_mod.web_tools

        def spy_web_tools(*, denied_paths=(), capture_factory=None, bridge=None, attachments=None, session=None):
            captured['attachments'] = attachments
            captured['session'] = session
            return orig_web_tools(
                denied_paths=denied_paths, capture_factory=capture_factory,
                bridge=bridge, attachments=attachments, session=session,
            )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            args = SimpleNamespace(
                home=root / 'home',
                config_dir=root / 'config',
                deny_path=[],
                max_tokens=1024,
                enable_code_run=False,
                enable_file_writes=False,
                file_scope='full',
                enable_web=True,
                no_context_notes=True,
            )
            with Store(root / 'rt.db') as store:
                sid = store.create_session(str(root))
                with patch.object(web_mod, 'web_tools', spy_web_tools):
                    ctrl = rt.make_controller(store, sid, SimpleNamespace(spec=None, config=None), args)
                self.assertIsNotNone(ctrl.plugins.get('web.browser'))
                self.assertIsNotNone(captured['attachments'])
                self.assertEqual(captured['session'], sid)

    def test_bridge_release_session_debuggers_refcounts_concurrent_sessions(self):
        from nova.tools.web import BrowserBridge

        sent = []

        class _LeaseDriver:
            def __init__(self):
                self._sessions = [{'id': '101', 'url': 'https://example.com', 'title': 'Example'}]

            def get_all_sessions(self):
                return list(self._sessions)

            def execute_js(self, code, timeout=15, session_id=None, **_kw):
                sent.append((session_id, json.loads(code)))
                return {'detached': [int(session_id)]}

        bridge = BrowserBridge()
        bridge.driver = _LeaseDriver()
        bridge._note_run_tab('sess-a', '101')
        bridge._note_run_tab('sess-b', '101')

        # Idle session never touched the tab: zero traffic.
        self.assertEqual(bridge.release_session_debuggers('sess-idle'), 0)
        self.assertEqual(sent, [])

        # First session finishes while second still owns a lease: keep attached.
        self.assertEqual(bridge.release_session_debuggers('sess-a'), 0)
        self.assertEqual(sent, [])

        # Last session finishes: detach once.
        self.assertEqual(bridge.release_session_debuggers('sess-b'), 1)
        self.assertEqual(sent, [('101', {'cmd': 'cdp_detach'})])

        # Releasing again or releasing a closed tab is a clean no-op.
        self.assertEqual(bridge.release_session_debuggers('sess-b'), 0)
        bridge._note_run_tab('sess-c', '999')
        self.assertEqual(bridge.release_session_debuggers('sess-c'), 0)
        self.assertEqual(len(sent), 1)

    def test_web_browser_plugin_detaches_debugger_on_controller_finish_run(self):
        import tempfile
        from nova.core.controller import Controller
        from nova.core.types import ModelReply, ToolCall
        from nova.model.fake import FakeModel
        from nova.store.sqlite import Store
        from nova.tools.registry import Registry
        from nova.tools.web import BrowserBridge, web_browser_plugin

        detach_calls = []
        ax_calls = 0

        class _RunDriver:
            def get_all_sessions(self):
                return [{'id': '101', 'url': 'https://example.com', 'title': 'Example'}]

            def execute_js(self, code, timeout=15, session_id=None, **_kw):
                nonlocal ax_calls
                try:
                    parsed = json.loads(code) if isinstance(code, str) else None
                except ValueError:
                    parsed = None
                if isinstance(parsed, dict) and parsed.get('cmd') == 'cdp_detach':
                    detach_calls.append(session_id)
                    return {'detached': [101]}
                if isinstance(parsed, dict) and parsed.get('cmd') == 'cdp':
                    if parsed.get('method') == 'Accessibility.getFullAXTree':
                        ax_calls += 1
                        # Must stay attached across steps within the same run!
                        assert detach_calls == [], f'unexpected mid-run detach: {detach_calls}'
                        return {'nodes': [{'nodeId': '1', 'role': {'value': 'RootWebArea'}, 'name': {'value': 'Example'}}]}
                    if parsed.get('method') == 'Runtime.evaluate':
                        return {'result': {'type': 'object', 'value': []}}
                    return {}
                return {'token': 'doc-1', 'url': 'https://example.com', 'title': 'Example'}

        bridge = BrowserBridge()
        bridge.driver = _RunDriver()

        async def _exercise():
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                with Store(root / 'run.db') as store:
                    sid = store.create_session(str(root))
                    model = FakeModel([
                        ModelReply(calls=(ToolCall('c1', 'web_scan', {'view': 'ax'}),)),
                        ModelReply(calls=(ToolCall('c2', 'web_scan', {'view': 'ax'}),)),
                        ModelReply(text='done'),
                        ModelReply(text='plain answer'),
                    ])
                    ctrl = Controller(
                        store, sid, model, Registry(),
                        approval_mode='trusted',
                        plugins=(web_browser_plugin(bridge=bridge, session=sid),),
                    )
                    ctrl.send('inspect page twice')
                    await ctrl.drain()
                    self.assertEqual(ax_calls, 2)
                    self.assertEqual(detach_calls, ['101'])

                    # A follow-up run that does not touch browser tools should not send cdp_detach.
                    ctrl.send('no browser call')
                    await ctrl.drain()
                    self.assertEqual(detach_calls, ['101'])

        asyncio.run(_exercise())

    def test_cdp_wait_helpers_accept_asyncio_event_in_worker_thread(self):
        from nova.tools._web.cdp import _wait_cancel
        from nova.tools.web import _wait_cancel_event

        async def _check():
            ev = asyncio.Event()
            # Unset asyncio.Event must sleep cleanly in worker thread without raising TypeError.
            self.assertFalse(await asyncio.to_thread(_wait_cancel, ev, 0.02))
            self.assertFalse(await asyncio.to_thread(_wait_cancel_event, ev, 0.02))
            ev.set()
            # Set asyncio.Event must wake immediately and report True.
            self.assertTrue(await asyncio.to_thread(_wait_cancel, ev, 1.0))
            self.assertTrue(await asyncio.to_thread(_wait_cancel_event, ev, 1.0))

        asyncio.run(_check())


if __name__ == '__main__':
    unittest.main()

"""Phase 2C audit regressions: browser safety/targeting/redaction, research gates/cooldowns, and GUI window binding."""
from __future__ import annotations

import asyncio
import base64
from io import BytesIO
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from nova.core.types import ToolContext
from nova.tools._web import cdp as web_cdp
from nova.tools._web import page as web_page
from nova.tools.web import BrowserBridge, web_tools


class _MockDriver:
    def __init__(self, handler, *, sessions=None):
        self._handler = handler
        self._sessions = list(sessions or [{'id': '10', 'title': 'Tab A', 'url': 'https://a.example'}])
        self.default_session_id = str(self._sessions[0]['id'])
        self.calls: list[tuple[str | None, str]] = []

    def get_all_sessions(self):
        return list(self._sessions)

    def get_session_dict(self):
        return {str(s['id']): s['url'] for s in self._sessions}

    def execute_js(self, code, timeout=15, session_id=None, cancel_event=None):
        self.calls.append((session_id, code))
        return self._handler(code, timeout=timeout, session_id=session_id)


def _ctx(root: Path, *, session_dir: Path | None = None, call_id: str = 'c1') -> ToolContext:
    return ToolContext(
        root,
        asyncio.Event(),
        call_id=call_id,
        runtime_dir=session_dir or (root / 'rt'),
        observed_file_hashes={},
    )


class Phase2CBrowserAuditTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_b1_disable_dialogs_preserves_native_dialogs_unless_explicit_unexpired_preset(self):
        """B1: Connected extension must NOT auto-accept confirm/alert/prompt without explicit one-shot preset."""
        ext_js = (
            Path(__file__).resolve().parents[1]
            / 'src' / 'nova' / 'tools' / '_web' / 'extension' / 'disable_dialogs.js'
        ).read_text(encoding='utf-8')
        # Static contract check
        self.assertIn('if (!reply) return _origConfirm(msg)', ext_js)
        self.assertNotIn("return accepted;\n  };\n  window.prompt = function(msg, def) {\n    if (!isConnected())", ext_js)

        node = shutil.which('node')
        if not node:
            self.skipTest('node runtime unavailable for executing disable_dialogs.js')

        harness = r"""
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync(process.argv[1], 'utf8');
let nativeConfirms = 0, nativeAlerts = 0, nativePrompts = 0;
const ctx = {
  Date, Object, Boolean, String, console,
  setTimeout: () => 0,
  document: {
    documentElement: { dataset: { tmwdConnected: '1' }, appendChild: () => {} },
    body: { appendChild: () => {} },
    createElement: () => ({ style: {}, remove: () => {} }),
  },
  Navigator: { prototype: {} },
  navigator: {},
  window: null,
};
ctx.window = ctx;
ctx.location = { href: 'https://bank.example/transfer' };
ctx.alert = () => { nativeAlerts++; };
ctx.confirm = () => { nativeConfirms++; return false; };
ctx.prompt = () => { nativePrompts++; return null; };
vm.runInNewContext(code, ctx);

// 1. Connected with NO preset: must call native confirm/alert/prompt (never auto-confirm!).
const c1 = ctx.window.confirm('Delete account?');
ctx.window.alert('Notice');
const p1 = ctx.window.prompt('PIN', '1234');
if (c1 !== false || nativeConfirms !== 1 || nativeAlerts !== 1 || nativePrompts !== 1 || p1 !== null) {
  throw new Error('Connected without preset hijacked native dialogs: ' + JSON.stringify({c1, nativeConfirms, nativeAlerts, nativePrompts, p1}));
}

// 2. Explicit one-shot preset works ONCE, then falls back to native.
ctx.window.__novaDialogReply = { accept: true, expiresAt: Date.now() + 30000, url: 'https://bank.example/transfer' };
const c2 = ctx.window.confirm('Proceed?');
const c3 = ctx.window.confirm('Second confirm?');
if (c2 !== true || c3 !== false || nativeConfirms !== 2) {
  throw new Error('One-shot preset failed: ' + JSON.stringify({c2, c3, nativeConfirms}));
}

// 3. Expired preset falls back to native.
ctx.window.__novaDialogReply = { accept: true, expiresAt: Date.now() - 10, url: 'https://bank.example/transfer' };
const c4 = ctx.window.confirm('Expired?');
if (c4 !== false || nativeConfirms !== 3) {
  throw new Error('Expired preset was not ignored');
}

// 4. URL-mismatched preset falls back to native.
ctx.window.__novaDialogReply = { accept: true, expiresAt: Date.now() + 30000, url: 'https://other.example/' };
const c5 = ctx.window.confirm('Wrong page?');
if (c5 !== false || nativeConfirms !== 4) {
  throw new Error('URL-mismatched preset was not ignored');
}

// 5. Disconnected preset falls back to native and is cleared.
ctx.document.documentElement.dataset.tmwdConnected = '0';
ctx.window.__novaDialogReply = { accept: true, expiresAt: Date.now() + 30000, url: 'https://bank.example/transfer' };
const c6 = ctx.window.confirm('Disconnected?');
if (c6 !== false || nativeConfirms !== 5 || ctx.window.__novaDialogReply !== undefined) {
  throw new Error('Disconnected preset was not revoked');
}
console.log('OK');
"""
        ext_path = Path(__file__).resolve().parents[1] / 'src' / 'nova' / 'tools' / '_web' / 'extension' / 'disable_dialogs.js'
        proc = subprocess.run([node, '-e', harness, str(ext_path)], capture_output=True, text=True, timeout=10)
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertEqual(proc.stdout.strip().splitlines()[-1], 'OK')

    async def test_b2_occluded_and_stale_document_ref_abort_before_mouse_dispatch(self):
        """B2 + B6: Occluded targets and navigated documents must abort with zero mouse events and effect='none'."""
        dispatched_mouse = []
        current_doc = {'token': 'doc-v1', 'url': 'https://a.example/page1', 'sensitive_count': 0}
        occluded_flag = {'value': True}

        def handler(code, **_):
            if code.lstrip().startswith('{'):
                msg = json.loads(code)
                if msg.get('cmd') == 'cdp':
                    if msg['method'] == 'Accessibility.getFullAXTree':
                        return {'data': {'nodes': [
                            {'nodeId': '1', 'role': {'value': 'RootWebArea'}, 'name': {'value': 'A'}, 'childIds': ['2']},
                            {'nodeId': '2', 'parentId': '1', 'role': {'value': 'button'}, 'name': {'value': 'Pay'}, 'backendDOMNodeId': 77},
                        ]}}
                    if msg['method'] == 'Input.dispatchMouseEvent':
                        dispatched_mouse.append(msg)
                    return {'data': {}}
                if msg.get('cmd') == 'batch':
                    out = []
                    for c in msg['commands']:
                        if c['method'] == 'Input.dispatchMouseEvent':
                            dispatched_mouse.append(c)
                        if c['method'] == 'DOM.getContentQuads':
                            out.append({'quads': [[10, 10, 50, 10, 50, 30, 10, 30]]})
                        elif c['method'] == 'DOM.resolveNode':
                            out.append({'object': {'objectId': 'obj-77'}})
                        elif c['method'] == 'Runtime.callFunctionOn':
                            if occluded_flag['value']:
                                out.append({'result': {'value': {'occluded': True, 'x': 30.0, 'y': 20.0, 'blocker': 'button#overlay "Cancel"'}}})
                            else:
                                out.append({'result': {'value': {'ok': True, 'x': 30.0, 'y': 20.0}}})
                        else:
                            out.append({})
                    return {'data': out}
            if '__novaDocToken' in code:
                return {'data': dict(current_doc)}
            return {'data': {}}

        bridge = BrowserBridge()
        bridge.driver = _MockDriver(handler)
        tools = {t.name: t for t in web_tools(bridge=bridge)}
        ctx = _ctx(self.root)

        scan = await tools['web_scan'].execute({'view': 'ax'}, ctx)
        self.assertTrue(scan.success)

        # 1. Occluded button -> aborted, zero mouse events dispatched, effect='none'.
        occ = await tools['web_execute_js'].execute(
            {'script': json.dumps({'action': 'click', 'ref': 'e1'}), 'no_monitor': True},
            ctx,
        )
        self.assertFalse(occ.success)
        self.assertEqual(occ.effect, 'none')
        self.assertIn('occluded', occ.content['error'])
        self.assertIn('button#overlay', occ.content['error'])
        self.assertEqual(dispatched_mouse, [])

        # 2. Removing occlusion -> single click succeeds.
        occluded_flag['value'] = False
        ok = await tools['web_execute_js'].execute(
            {'script': json.dumps({'action': 'click', 'ref': 'e1'}), 'no_monitor': True},
            ctx,
        )
        self.assertTrue(ok.success, ok.content)
        self.assertEqual(ok.effect, 'confirmed')
        self.assertEqual(len(dispatched_mouse), 3)

        # 3. Document navigates (token resets/changes) -> stale ref aborted with effect='none'.
        dispatched_mouse.clear()
        current_doc['token'] = ''
        current_doc['url'] = 'https://c.example/other'
        stale = await tools['web_execute_js'].execute(
            {'script': json.dumps({'action': 'click', 'ref': 'e1'}), 'no_monitor': True},
            ctx,
        )
        self.assertFalse(stale.success)
        self.assertEqual(stale.effect, 'none')
        self.assertIn('Stale element ref', stale.content['error'])
        self.assertEqual(dispatched_mouse, [])

        # 4. Explicit x/y coordinates remain unblocked by semantic occlusion checks.
        xy = await tools['web_execute_js'].execute(
            {'script': json.dumps({'action': 'click', 'x': 15, 'y': 25}), 'no_monitor': True},
            ctx,
        )
        self.assertTrue(xy.success)
        self.assertEqual(len(dispatched_mouse), 3)

    async def test_b3_save_to_file_locks_baseline_before_js_and_rejects_concurrent_edit_without_replaying_js(self):
        """B3: Concurrent file edits during JS execution (or creating a missing target) must not be silently overwritten."""
        note = self.root / 'note.txt'
        note.write_text('ORIGINAL', encoding='utf-8')
        js_runs = 0

        def fake_exec_rich(script, driver, **kwargs):
            nonlocal js_runs
            js_runs += 1
            # Simulate user editing note.txt while the browser script is running.
            note.write_text('USER_EDIT', encoding='utf-8')
            return {'status': 'success', 'js_return': 'RESULT', 'tab_id': '10', 'dispatched': True}

        bridge = BrowserBridge()
        bridge.driver = _MockDriver(lambda *a, **kw: {'data': {}})
        tools = {t.name: t for t in web_tools(bridge=bridge)}
        ctx = _ctx(self.root)

        # Preview exposes save_to_file_sha256 so approval_stale catches edits during approval wait.
        prev = tools['web_execute_js'].preview({'script': 'return "RESULT"', 'save_to_file': 'note.txt'}, ctx)
        self.assertIsNotNone(prev['save_to_file_sha256'])
        self.assertEqual(prev['kind'], 'js')

        with patch.object(web_page, 'execute_js_rich', side_effect=fake_exec_rich):
            res = await tools['web_execute_js'].execute(
                {'script': 'return "RESULT"', 'save_to_file': 'note.txt', 'no_monitor': True},
                ctx,
            )
        self.assertEqual(js_runs, 1)
        self.assertFalse(res.success)
        self.assertEqual(res.content['status'], 'partial_failure')
        self.assertEqual(res.content['execution_status'], 'success')
        self.assertIn('Do not replay', res.content.get('note', ''))
        self.assertIn('save_error', res.content)
        self.assertEqual(note.read_text(encoding='utf-8'), 'USER_EDIT')

        # Missing target created by user while JS runs -> exclusive create refuses overwrite.
        fresh = self.root / 'fresh.txt'
        prev_new = tools['web_execute_js'].preview({'script': 'return "NEW"', 'save_to_file': 'fresh.txt'}, ctx)
        self.assertIsNone(prev_new['save_to_file_sha256'])

        def race_create(script, driver, **kwargs):
            nonlocal js_runs
            js_runs += 1
            fresh.write_text('USER_CREATED', encoding='utf-8')
            return {'status': 'success', 'js_return': 'NEW', 'tab_id': '10', 'dispatched': True}

        with patch.object(web_page, 'execute_js_rich', side_effect=race_create):
            res2 = await tools['web_execute_js'].execute(
                {'script': 'return "NEW"', 'save_to_file': 'fresh.txt', 'no_monitor': True},
                ctx,
            )
        self.assertEqual(js_runs, 2)
        self.assertFalse(res2.success)
        self.assertEqual(res2.content['status'], 'partial_failure')
        self.assertEqual(fresh.read_text(encoding='utf-8'), 'USER_CREATED')

    async def test_b4_new_session_never_inherits_another_sessions_selected_tab(self):
        """B4: Multi-tab selection is isolated per session and never leaks via shared driver.default_session_id."""
        sessions = [
            {'id': '10', 'title': 'Page A', 'url': 'https://a.example'},
            {'id': '20', 'title': 'Page B', 'url': 'https://b.example'},
        ]
        drv = _MockDriver(lambda *a, **kw: {'data': ''}, sessions=sessions)
        bridge = BrowserBridge()
        bridge.driver = drv
        tools = {t.name: t for t in web_tools(bridge=bridge)}

        ctx_one = _ctx(self.root, session_dir=self.root / 's1')
        ctx_two = _ctx(self.root, session_dir=self.root / 's2')
        ctx_three = _ctx(self.root, session_dir=self.root / 's3')

        with patch.object(web_page, 'get_html', return_value='<p>ok</p>'):
            # Session two selects B.
            r_two = await tools['web_scan'].execute({'switch_tab_id': '20'}, ctx_two)
            self.assertTrue(r_two.success)
            self.assertEqual(r_two.content['metadata']['active_tab'], '20')
            # Shared driver default_session_id must NOT be mutated by session two.
            self.assertEqual(drv.default_session_id, '10')

            # Unbound session three with multiple tabs: tabs_only succeeds without binding; full scan requires switch_tab_id.
            list_only = await tools['web_scan'].execute({'tabs_only': True}, ctx_three)
            self.assertTrue(list_only.success)
            self.assertIsNone(list_only.content['metadata']['active_tab'])
            self.assertEqual(list_only.content['metadata']['tabs_count'], 2)

            amb = await tools['web_scan'].execute({}, ctx_three)
            self.assertFalse(amb.success)
            self.assertEqual(amb.content['code'], 'tab_selection_required')
            self.assertEqual(amb.content['metadata']['tabs_count'], 2)

            # Preview for unbound session three also does NOT guess session two's tab B.
            prev_three = tools['web_execute_js'].preview({'script': 'return 1'}, ctx_three)
            self.assertNotIn('target_tab', prev_three)

            # Session one explicitly picks A; session three still requires explicit selection.
            r_one = await tools['web_scan'].execute({'switch_tab_id': '10'}, ctx_one)
            self.assertTrue(r_one.success)
            amb_exec = await tools['web_execute_js'].execute({'script': 'return 1', 'no_monitor': True}, ctx_three)
            self.assertFalse(amb_exec.success)
            self.assertEqual(amb_exec.effect, 'none')
            self.assertEqual(amb_exec.content['code'], 'tab_selection_required')

    async def test_b5_monitor_ownership_and_independent_session_cursors(self):
        """B5: Another session cannot stop or clear a tab monitor owned by session one; shared subscriptions use refcounting."""
        backend_calls = []
        pending_net = []

        def handler(code, **_):
            msg = json.loads(code)
            if msg.get('cmd') == 'cdp_monitor':
                backend_calls.append(msg['method'])
                if msg['method'] == 'start':
                    return {'data': {'active': True, 'mode': 'cdp', 'tabId': 10}}
                if msg['method'] == 'read':
                    items = list(pending_net)
                    if msg.get('clear'):
                        pending_net.clear()
                    return {'data': {'active': True, 'mode': 'cdp', 'console': [], 'network': items}}
                if msg['method'] == 'stop':
                    return {'data': {'stopped': True, 'was_active': True, 'mode': 'cdp'}}
            return {'data': {}}

        bridge = BrowserBridge()
        bridge.driver = _MockDriver(handler)
        tools = {t.name: t for t in web_tools(bridge=bridge)}
        ctx_one = _ctx(self.root, session_dir=self.root / 'mon1')
        ctx_two = _ctx(self.root, session_dir=self.root / 'mon2')

        # Session one starts monitor on tab 10.
        s1 = await tools['web_execute_js'].execute({'script': json.dumps({'action': 'monitor_start'})}, ctx_one)
        self.assertTrue(s1.success)
        self.assertEqual(backend_calls, ['start'])

        # Unsubscribed session two cannot see active data or stop session one's monitor.
        pending_net.append({'status': 500, 'url': '/api/one'})
        r2_unsub = await tools['web_execute_js'].execute({'script': json.dumps({'action': 'monitor_read'})}, ctx_two)
        self.assertTrue(r2_unsub.success)
        self.assertFalse(r2_unsub.content['js_return']['active'])
        self.assertTrue(r2_unsub.content['js_return']['owned_by_other_session'])
        self.assertEqual(r2_unsub.content['js_return']['network'], [])

        stop2_unsub = await tools['web_execute_js'].execute({'script': json.dumps({'action': 'monitor_stop'})}, ctx_two)
        self.assertTrue(stop2_unsub.success)
        self.assertFalse(stop2_unsub.content['js_return']['was_active'])
        self.assertTrue(stop2_unsub.content['js_return']['owned_by_other_session'])
        self.assertNotIn('stop', backend_calls)

        # Session two explicitly subscribes, clears its own view, then stops; session one still gets its event!
        await tools['web_execute_js'].execute({'script': json.dumps({'action': 'monitor_start'})}, ctx_two)
        pending_net.append({'status': 502, 'url': '/api/two'})
        r2 = await tools['web_execute_js'].execute({'script': json.dumps({'action': 'monitor_read', 'clear': True})}, ctx_two)
        self.assertEqual([e['url'] for e in r2.content['js_return']['network']], ['/api/one', '/api/two'])
        stop2 = await tools['web_execute_js'].execute({'script': json.dumps({'action': 'monitor_stop'})}, ctx_two)
        self.assertTrue(stop2.content['js_return']['stopped'])
        self.assertEqual(stop2.content['js_return']['remaining_subscribers'], 1)
        self.assertNotIn('stop', backend_calls)

        r1 = await tools['web_execute_js'].execute({'script': json.dumps({'action': 'monitor_read'})}, ctx_one)
        self.assertTrue(r1.content['js_return']['active'])
        self.assertEqual([e['url'] for e in r1.content['js_return']['network']], ['/api/one', '/api/two'])

        # Only when last subscriber (session one) stops does backend cdp_monitor stop fire.
        stop1 = await tools['web_execute_js'].execute({'script': json.dumps({'action': 'monitor_stop'})}, ctx_one)
        self.assertTrue(stop1.content['js_return']['stopped'])
        self.assertEqual(stop1.content['js_return']['remaining_subscribers'], 0)
        self.assertEqual(backend_calls[-1], 'stop')

    async def test_b6_effect_distinguishes_pre_dispatch_none_from_runtime_failure_unknown(self):
        """B6: Compile/CSP/pre-dispatch errors report effect='none'; runtime JS errors report effect='unknown' (never confirmed)."""
        def handler(code, **_):
            if 'SYNTAX_ERR' in code:
                raise Exception({'name': 'SyntaxError', 'message': 'Unexpected token', 'execution_started': False})
            if 'RUNTIME_ERR' in code:
                raise Exception({'name': 'Error', 'message': 'boom after side effect', 'execution_started': True})
            return {'data': 'ok'}

        bridge = BrowserBridge()
        bridge.driver = _MockDriver(handler)
        tools = {t.name: t for t in web_tools(bridge=bridge)}
        ctx = _ctx(self.root)

        r_pre = await tools['web_execute_js'].execute({'script': 'SYNTAX_ERR', 'no_monitor': True}, ctx)
        self.assertFalse(r_pre.success)
        self.assertEqual(r_pre.effect, 'none')

        r_run = await tools['web_execute_js'].execute({'script': 'RUNTIME_ERR', 'no_monitor': True}, ctx)
        self.assertFalse(r_run.success)
        self.assertEqual(r_run.effect, 'unknown')

        r_ok = await tools['web_execute_js'].execute({'script': 'return 1', 'no_monitor': True}, ctx)
        self.assertTrue(r_ok.success)
        self.assertEqual(r_ok.effect, 'confirmed')

    async def test_b7_shown_password_is_redacted_in_ax_descendants_and_screenshot_pixels(self):
        """B7: Revealed password (type=text, autocomplete=current-password) is redacted across AX descendants and PNG pixels."""
        secret = 'S3cr3t-P@ss-99'
        # 1. AX tree: shown password textbox has NO protected property in CDP, and exposes StaticText child with plaintext!
        nodes = [
            {'nodeId': '1', 'role': {'value': 'RootWebArea'}, 'name': {'value': 'Login'}, 'childIds': ['2', '3']},
            {'nodeId': '2', 'parentId': '1', 'role': {'value': 'textbox'}, 'name': {'value': 'Password'},
             'value': {'value': secret}, 'backendDOMNodeId': 501, 'childIds': ['20']},
            {'nodeId': '20', 'parentId': '2', 'role': {'value': 'StaticText'}, 'name': {'value': secret}},
            {'nodeId': '3', 'parentId': '1', 'role': {'value': 'textbox'}, 'name': {'value': 'Username'},
             'value': {'value': 'alice'}, 'backendDOMNodeId': 502, 'childIds': ['30']},
            {'nodeId': '30', 'parentId': '3', 'role': {'value': 'StaticText'}, 'name': {'value': 'alice'}},
        ]
        # Construct synthetic 200x100 PNG with bright white password box at (20,20)-(140,50) and blue username box at (20,60)-(140,90).
        img = Image.new('RGB', (200, 100), (240, 240, 240))
        draw = ImageDraw.Draw(img)
        draw.rectangle((20, 20, 140, 50), fill=(255, 0, 0))   # sensitive region (red pixels represent revealed password)
        draw.rectangle((20, 60, 140, 90), fill=(0, 128, 255))  # normal region (blue pixels)
        buf = BytesIO()
        img.save(buf, format='PNG')
        raw_b64 = base64.b64encode(buf.getvalue()).decode('ascii')

        def handler(code, **_):
            if code.lstrip().startswith('{'):
                msg = json.loads(code)
                if msg.get('cmd') == 'cdp':
                    m = msg['method']
                    if m == 'Runtime.evaluate':
                        return {'data': {'result': {'objectId': 'arr-1'}}}
                    if m == 'Runtime.getProperties':
                        return {'data': {'result': [{'name': '0', 'value': {'objectId': 'el-pwd'}}]}}
                    if m == 'Runtime.releaseObject':
                        return {'data': {}}
                    if m == 'Accessibility.getFullAXTree':
                        return {'data': {'nodes': nodes}}
                    if m == 'Page.captureScreenshot':
                        return {'data': {'data': raw_b64}}
                if msg.get('cmd') == 'batch':
                    out = []
                    for c in msg['commands']:
                        if c['method'] == 'DOM.describeNode':
                            out.append({'node': {'backendNodeId': 501}})
                        else:
                            out.append({})
                    return {'data': out}
            if '__novaDocToken' in code:
                return {'data': {'token': 'tok-login', 'url': 'https://login.example', 'sensitive_count': 1}}
            if 'cross_origin_iframes' in code:
                return {'data': {
                    'rects': [{'left': 20, 'top': 20, 'right': 140, 'bottom': 50}],
                    'viewport': [200, 100], 'page': [200, 100], 'scroll': [0, 0], 'dpr': 1,
                    'cross_origin_iframes': 0, 'uninspected_iframes': 0, 'complete': True,
                }}
            return {'data': {}}

        drv = _MockDriver(handler)
        ax_text, ref_map, stats = web_cdp.capture_ax_snapshot(drv)
        self.assertEqual(stats['ax_source'], 'cdp')
        self.assertIn('textbox [e1] "Password" value="[REDACTED]"', ax_text)
        self.assertNotIn(secret, ax_text)
        # Normal field remains intact!
        self.assertIn('textbox [e2] "Username" value="alice"', ax_text)
        self.assertEqual(ref_map['e1']['backend_node_id'], 501)

        # 2. Screenshot pixels inside sensitive box are painted dark gray; normal blue region is untouched.
        redacted_png = web_cdp.capture_screenshot(drv, full_page=False)
        with Image.open(BytesIO(redacted_png)) as out_img:
            self.assertEqual(out_img.getpixel((80, 35)), (24, 24, 24))
            self.assertEqual(out_img.getpixel((80, 75)), (0, 128, 255))

        # 3. Fail-closed: if sensitive rect probe fails, capture_screenshot MUST raise rather than return raw image.
        bad_drv = _MockDriver(lambda code, **_: {'data': 'bad'} if 'cross_origin_iframes' in code else {'data': {'data': raw_b64}})
        with self.assertRaisesRegex(RuntimeError, 'Screenshot blocked'):
            web_cdp.capture_screenshot(bad_drv)

    async def test_f1_staged_input_prevents_focus_hijack_and_rejects_disabled_readonly_targets(self):
        """F1: fill/type/press with target verify editability before dispatch and focus ownership before clear/insert/submit."""
        dispatched: list[str] = []
        mode = {'name': 'normal'}

        def handler(code, **_):
            if code.lstrip().startswith('{'):
                msg = json.loads(code)
                if msg.get('cmd') == 'cdp':
                    if msg['method'] == 'Accessibility.getFullAXTree':
                        return {'data': {'nodes': [
                            {'nodeId': '1', 'role': {'value': 'RootWebArea'}, 'name': {'value': 'Form'}, 'childIds': ['2']},
                            {'nodeId': '2', 'parentId': '1', 'role': {'value': 'textbox'}, 'name': {'value': 'First'}, 'backendDOMNodeId': 91},
                        ]}}
                    dispatched.append(msg['method'])
                    return {'data': {}}
                if msg.get('cmd') == 'batch':
                    out = []
                    for c in msg['commands']:
                        m = c['method']
                        if m in ('Input.dispatchMouseEvent', 'Input.dispatchKeyEvent', 'Input.insertText'):
                            dispatched.append(f"{m}:{c.get('params', {}).get('type') or c.get('params', {}).get('text') or ''}")
                        if m == 'DOM.getContentQuads':
                            out.append({'quads': [[10, 10, 110, 10, 110, 40, 10, 40]]})
                        elif m == 'DOM.resolveNode':
                            out.append({'object': {'objectId': 'obj-91'}})
                        elif m == 'Runtime.callFunctionOn':
                            fn = c.get('params', {}).get('functionDeclaration', '')
                            if 'return checkFocusState(' in fn:
                                if mode['name'] == 'ref_focus_hijack':
                                    out.append({'result': {'value': {'ok': False, 'owned': False, 'actual_focus': 'input#other', 'reason': 'Focus moved away from target element (active focus: input#other)'}}})
                                elif mode['name'] == 'post_clear_hijack' and any('Backspace' in d or 'rawKeyDown' in d for d in dispatched):
                                    out.append({'result': {'value': {'ok': False, 'owned': False, 'actual_focus': 'input#other', 'reason': 'Focus moved away after clear'}}})
                                elif mode['name'] == 'post_insert_hijack' and any('Input.insertText' in d for d in dispatched):
                                    out.append({'result': {'value': {'ok': False, 'owned': False, 'actual_focus': 'button#danger', 'reason': 'Focus moved away after insert'}}})
                                else:
                                    out.append({'result': {'value': {'ok': True, 'owned': True, 'editable': True, 'value_match': 'exact', 'value_matches': True}}})
                            else:
                                if mode['name'] == 'disabled':
                                    out.append({'result': {'value': {'error': 'Target element is disabled (input#first)'}}})
                                elif mode['name'] == 'readonly':
                                    out.append({'result': {'value': {'error': 'Target element is read-only (input#first)'}}})
                                else:
                                    out.append({'result': {'value': {'ok': True, 'x': 60.0, 'y': 25.0}}})
                        else:
                            out.append({})
                    return {'data': out}
            if '__novaDocToken' in code:
                return {'data': {'token': 'doc-f1', 'url': 'https://a.example/form', 'sensitive_count': 0}}
            if 'return checkFocusState(' in code:
                if mode['name'] == 'sel_focus_hijack':
                    return {'data': {'ok': False, 'owned': False, 'actual_focus': 'input#other', 'reason': 'Focus moved away from target element (active focus: input#other)'}}
                return {'data': {'ok': True, 'owned': True, 'editable': True, 'value_match': 'exact', 'value_matches': True}}
            if 'verifyTargetHit(' in code:
                if mode['name'] == 'disabled':
                    return {'data': {'error': 'Target element is disabled (input#first)'}}
                if mode['name'] == 'readonly':
                    return {'data': {'error': 'Target element is read-only (input#first)'}}
                return {'data': {'ok': True, 'x': 60.0, 'y': 25.0}}
            if '__novaActionTargets.delete' in code:
                return {'data': True}
            return {'data': {}}

        bridge = BrowserBridge()
        bridge.driver = _MockDriver(handler)
        tools = {t.name: t for t in web_tools(bridge=bridge)}
        ctx = _ctx(self.root)
        await tools['web_scan'].execute({'view': 'ax'}, ctx)

        # 1. Disabled & read-only targets abort BEFORE any mouse/key events with effect='none'.
        for m in ('disabled', 'readonly'):
            mode['name'] = m
            dispatched.clear()
            r = await tools['web_execute_js'].execute(
                {'script': json.dumps({'action': 'fill', 'selector': '#first', 'text': 'EXAMPLE'}), 'no_monitor': True},
                ctx,
            )
            self.assertFalse(r.success, m)
            self.assertEqual(r.effect, 'none', m)
            self.assertEqual(dispatched, [], m)

        # 2. Focus redirect on selector: clicks to focus, detects drift, aborts BEFORE clear/insert/submit -> effect='unknown'.
        mode['name'] = 'sel_focus_hijack'
        dispatched.clear()
        r_hijack = await tools['web_execute_js'].execute(
            {'script': json.dumps({'action': 'fill', 'selector': '#first', 'text': 'EXAMPLE', 'submit': True}), 'no_monitor': True},
            ctx,
        )
        self.assertFalse(r_hijack.success)
        self.assertEqual(r_hijack.effect, 'unknown')
        self.assertEqual(r_hijack.content['js_return']['stage_failed'], 'focus_ownership')
        self.assertEqual(r_hijack.content['js_return']['dispatched_stages'], ['focus'])
        self.assertEqual(r_hijack.content['js_return']['actual_focus'], 'input#other')
        self.assertFalse(any(d.startswith(('Input.dispatchKeyEvent', 'Input.insertText')) for d in dispatched))

        # 3. Focus drift AFTER clear: aborts before insertText / Enter, honestly reports dispatched_stages=['focus', 'clear'].
        mode['name'] = 'post_clear_hijack'
        dispatched.clear()
        r_clear = await tools['web_execute_js'].execute(
            {'script': json.dumps({'action': 'fill', 'ref': 'e1', 'text': 'EXAMPLE', 'submit': True}), 'no_monitor': True},
            ctx,
        )
        self.assertFalse(r_clear.success)
        self.assertEqual(r_clear.effect, 'unknown')
        self.assertEqual(r_clear.content['js_return']['stage_failed'], 'post_clear_focus_ownership')
        self.assertEqual(r_clear.content['js_return']['dispatched_stages'], ['focus', 'clear'])
        self.assertFalse(any(d.startswith('Input.insertText') for d in dispatched))

        # 4. Focus drift AFTER insert with submit=True: aborts BEFORE Enter submission.
        mode['name'] = 'post_insert_hijack'
        dispatched.clear()
        r_sub = await tools['web_execute_js'].execute(
            {'script': json.dumps({'action': 'fill', 'ref': 'e1', 'text': 'EXAMPLE', 'submit': True}), 'no_monitor': True},
            ctx,
        )
        self.assertFalse(r_sub.success)
        self.assertEqual(r_sub.effect, 'unknown')
        self.assertEqual(r_sub.content['js_return']['stage_failed'], 'post_insert_focus_ownership')
        self.assertEqual(r_sub.content['js_return']['dispatched_stages'], ['focus', 'clear', 'insert'])
        self.assertFalse(r_sub.content['js_return']['submitted'])

        # 5. Targeted press also guards focus ownership before dispatching key.
        mode['name'] = 'ref_focus_hijack'
        dispatched.clear()
        r_press = await tools['web_execute_js'].execute(
            {'script': json.dumps({'action': 'press', 'ref': 'e1', 'key': 'Enter'}), 'no_monitor': True},
            ctx,
        )
        self.assertFalse(r_press.success)
        self.assertEqual(r_press.effect, 'unknown')
        self.assertFalse(any(d.startswith('Input.dispatchKeyEvent') for d in dispatched))

        # 6. Ordinary fill succeeds with confirmed effect and value_matches=True; untargeted mode works cleanly.
        mode['name'] = 'normal'
        dispatched.clear()
        r_ok = await tools['web_execute_js'].execute(
            {'script': json.dumps({'action': 'fill', 'ref': 'e1', 'text': 'EXAMPLE', 'submit': True}), 'no_monitor': True},
            ctx,
        )
        self.assertTrue(r_ok.success, r_ok.content)
        self.assertEqual(r_ok.effect, 'confirmed')
        self.assertEqual(r_ok.content['js_return']['dispatched_stages'], ['focus', 'clear', 'insert', 'submit'])
        self.assertTrue(r_ok.content['js_return']['value_matches'])

        r_untargeted = await tools['web_execute_js'].execute(
            {'script': json.dumps({'action': 'type', 'text': 'hi'}), 'no_monitor': True},
            ctx,
        )
        self.assertTrue(r_untargeted.success)
        self.assertEqual(r_untargeted.content['js_return']['target_mode'], 'active_focus')

    async def test_2c3_a_coordinate_targeting_unifies_precheck_and_focus_ownership(self):
        """2C-3 A: Coordinate fill/type/press resolves concrete DOM target and shares editability & focus ownership guards."""
        dispatched: list[str] = []
        mode = {'name': 'ordinary'}

        def handler(code, **_):
            if code.lstrip().startswith('{'):
                msg = json.loads(code)
                if msg.get('cmd') == 'batch':
                    out = []
                    for c in msg['commands']:
                        m = c['method']
                        if m in ('Input.dispatchMouseEvent', 'Input.dispatchKeyEvent', 'Input.insertText', 'DOM.focus'):
                            dispatched.append(f"{m}:{c.get('params', {}).get('type') or c.get('params', {}).get('text') or ''}")
                        out.append({})
                    return {'data': out}
                return {'data': {}}
            if 'return focusTargetNonActivating(' in code:
                dispatched.append('js:focusTargetNonActivating')
                return {'data': {'ok': True, 'dispatched': True}}
            if 'return checkFocusState(' in code:
                if mode['name'] == 'focus_redirect':
                    return {'data': {
                        'ok': False, 'owned': False, 'actual_focus': 'input#other',
                        'reason': 'Focus moved away from target element (active focus: input#other)',
                    }}
                return {'data': {
                    'ok': True, 'owned': True, 'editable': True,
                    'comparable': True, 'sensitive': False,
                    'value_length': 7, 'value_match': 'exact', 'value_matches': True,
                }}
            if 'deepElementAtViewportPoint(' in code:
                if mode['name'] == 'disabled':
                    return {'data': {'error': 'Target element is disabled (input#first); re-run web_scan(view="ax") and use ref.'}}
                if mode['name'] == 'readonly':
                    return {'data': {'error': 'Target element is read-only (input#first); re-run web_scan(view="ax") and use ref.'}}
                if mode['name'] == 'uninspectable_iframe':
                    return {'data': {'error': 'Target coordinates fall inside an uninspectable sandboxed or cross-origin iframe; re-run web_scan(view="ax") and use ref.'}}
                return {'data': {'ok': True, 'x': 120.0, 'y': 60.0, 'direct_focusable': True, 'was_focused': False}}
            if '__novaActionTargets.delete' in code or '__novaActionBeforeValues.delete' in code:
                return {'data': True}
            return {'data': {}}

        bridge = BrowserBridge()
        bridge.driver = _MockDriver(handler)
        tools = {t.name: t for t in web_tools(bridge=bridge)}
        ctx = _ctx(self.root)

        # 1. Disabled / readonly / uninspectable iframe at coordinates abort pre-dispatch with effect='none' & 0 events.
        for m in ('disabled', 'readonly', 'uninspectable_iframe'):
            mode['name'] = m
            dispatched.clear()
            r = await tools['web_execute_js'].execute(
                {'script': json.dumps({'action': 'fill', 'x': 120, 'y': 60, 'text': 'EXAMPLE'}), 'no_monitor': True},
                ctx,
            )
            self.assertFalse(r.success, m)
            self.assertEqual(r.effect, 'none', m)
            self.assertEqual(dispatched, [], m)

        # 2. Coordinate focus hijack aborts right after non-activating focus BEFORE clear/insert/submit.
        mode['name'] = 'focus_redirect'
        dispatched.clear()
        r_hijack = await tools['web_execute_js'].execute(
            {'script': json.dumps({'action': 'fill', 'x': 120, 'y': 60, 'text': 'EXAMPLE', 'submit': True}), 'no_monitor': True},
            ctx,
        )
        self.assertFalse(r_hijack.success)
        self.assertEqual(r_hijack.effect, 'unknown')
        jr = r_hijack.content['js_return']
        self.assertEqual(jr['target_mode'], 'coordinates')
        self.assertEqual(jr['dispatched_stages'], ['focus'])
        self.assertFalse(jr['cleared'])
        self.assertFalse(jr['inserted'])
        self.assertFalse(jr['submitted'])
        self.assertEqual(dispatched, ['js:focusTargetNonActivating'])

        # 3. Ordinary coordinate fill succeeds via non-activating focus (zero mouse clicks!).
        mode['name'] = 'ordinary'
        dispatched.clear()
        r_ok = await tools['web_execute_js'].execute(
            {'script': json.dumps({'action': 'fill', 'x': 120, 'y': 60, 'text': 'EXAMPLE'}), 'no_monitor': True},
            ctx,
        )
        self.assertTrue(r_ok.success, r_ok.content)
        self.assertEqual(r_ok.effect, 'confirmed')
        self.assertEqual(r_ok.content['js_return']['target_mode'], 'coordinates')
        self.assertEqual(r_ok.content['js_return']['dispatched_stages'], ['focus', 'clear', 'insert'])
        self.assertFalse(any(d.startswith('Input.dispatchMouseEvent') for d in dispatched))

    async def test_2c3_b_targeted_press_never_synthesizes_preclick_and_rejects_unfocusable(self):
        """2C-3 B: Targeted press uses non-activating focus (0 mouse clicks across ref/selector/coords) and rejects unfocusable controls pre-dispatch."""
        dispatched: list[str] = []
        mode = {'name': 'focusable'}

        def handler(code, **_):
            if code.lstrip().startswith('{'):
                msg = json.loads(code)
                if msg.get('cmd') == 'cdp':
                    if msg['method'] == 'Accessibility.getFullAXTree':
                        return {'data': {'nodes': [
                            {'nodeId': '1', 'role': {'value': 'RootWebArea'}, 'name': {'value': 'Form'}, 'childIds': ['2']},
                            {'nodeId': '2', 'parentId': '1', 'role': {'value': 'button'}, 'name': {'value': 'Submit'}, 'backendDOMNodeId': 55},
                        ]}}
                    return {'data': {}}
                if msg.get('cmd') == 'batch':
                    out = []
                    for c in msg['commands']:
                        m = c['method']
                        dispatched.append(f"{m}:{c.get('params', {}).get('type') or c.get('params', {}).get('key') or ''}")
                        if m == 'DOM.getContentQuads':
                            out.append({'quads': [[10, 10, 90, 10, 90, 40, 10, 40]]})
                        elif m == 'DOM.resolveNode':
                            out.append({'object': {'objectId': 'obj-55'}})
                        elif m == 'Runtime.callFunctionOn':
                            fn = c.get('params', {}).get('functionDeclaration', '')
                            if 'return checkFocusState(' in fn:
                                out.append({'result': {'value': {'ok': True, 'owned': True}}})
                            elif mode['name'] == 'unfocusable':
                                out.append({'result': {'value': {'error': 'Target element cannot be focused without clicking (div#plain); use action="click" explicitly if you intend to activate it.'}}})
                            else:
                                out.append({'result': {'value': {'ok': True, 'x': 50.0, 'y': 25.0, 'direct_focusable': True}}})
                        else:
                            out.append({})
                    return {'data': out}
            if '__novaDocToken' in code:
                return {'data': {'token': 'doc-b', 'url': 'https://a.example/form', 'sensitive_count': 0}}
            if 'return focusTargetNonActivating(' in code:
                dispatched.append('js:focusTargetNonActivating')
                return {'data': {'ok': True, 'dispatched': True}}
            if 'return checkFocusState(' in code:
                return {'data': {'ok': True, 'owned': True}}
            if 'verifyTargetHit(' in code or 'deepElementAtViewportPoint(' in code:
                if mode['name'] == 'unfocusable':
                    return {'data': {'error': 'Target element cannot be focused without clicking (div#plain); use action="click" explicitly if you intend to activate it.'}}
                return {'data': {'ok': True, 'x': 50.0, 'y': 25.0, 'direct_focusable': True}}
            if '__novaActionTargets.delete' in code:
                return {'data': True}
            return {'data': {}}

        bridge = BrowserBridge()
        bridge.driver = _MockDriver(handler)
        tools = {t.name: t for t in web_tools(bridge=bridge)}
        ctx = _ctx(self.root)
        await tools['web_scan'].execute({'view': 'ax'}, ctx)

        # 1. press across ref, selector, coordinates -> ZERO Input.dispatchMouseEvent, single key dispatch!
        for loc in ({'ref': 'e1'}, {'selector': '#go'}, {'x': 50, 'y': 25}):
            for key in ('Enter', 'Space'):
                dispatched.clear()
                r = await tools['web_execute_js'].execute(
                    {'script': json.dumps({'action': 'press', 'key': key, **loc}), 'no_monitor': True},
                    ctx,
                )
                self.assertTrue(r.success, (loc, key, r.content))
                self.assertEqual(r.effect, 'confirmed')
                self.assertEqual(r.content['js_return']['dispatched_stages'], ['focus', 'press'])
                self.assertFalse(any(d.startswith('Input.dispatchMouseEvent') for d in dispatched), (loc, key, dispatched))
                key_downs = [d for d in dispatched if d.startswith('Input.dispatchKeyEvent:rawKeyDown')]
                self.assertEqual(len(key_downs), 1, (loc, key, dispatched))

        # 2. Non-focusable element rejects pre-dispatch with effect='none' and zero focus/mouse/key events.
        mode['name'] = 'unfocusable'
        for loc in ({'ref': 'e1'}, {'selector': '#plain'}, {'x': 50, 'y': 25}):
            dispatched.clear()
            r = await tools['web_execute_js'].execute(
                {'script': json.dumps({'action': 'press', 'key': 'Enter', **loc}), 'no_monitor': True},
                ctx,
            )
            self.assertFalse(r.success, loc)
            self.assertEqual(r.effect, 'none', loc)
            self.assertFalse(any(d.startswith(('Input.', 'DOM.focus', 'js:focus')) for d in dispatched), (loc, dispatched))

        # 3. Standalone click still dispatches mouse events as expected.
        mode['name'] = 'focusable'
        dispatched.clear()
        r_click = await tools['web_execute_js'].execute(
            {'script': json.dumps({'action': 'click', 'selector': '#go'}), 'no_monitor': True},
            ctx,
        )
        self.assertTrue(r_click.success)
        self.assertTrue(any(d.startswith('Input.dispatchMouseEvent:mousePressed') for d in dispatched))

    async def test_2c3_c_value_mismatch_stops_before_submit_and_supports_formatted_append_empty_unverifiable(self):
        """2C-3 C: Value mismatch aborts before Enter submit without echoing field text; formatted/append/empty/unverifiable succeed."""
        dispatched: list[str] = []
        state = {'check': {}}

        def handler(code, **_):
            if code.lstrip().startswith('{'):
                msg = json.loads(code)
                if msg.get('cmd') == 'batch':
                    out = []
                    for c in msg['commands']:
                        m = c['method']
                        if m in ('Input.dispatchKeyEvent', 'Input.insertText'):
                            p = c.get('params', {})
                            dispatched.append(f"{m}:{p.get('type') or ''}:{p.get('key') or p.get('text') or ''}")
                        out.append({})
                    return {'data': out}
                return {'data': {}}
            if 'return focusTargetNonActivating(' in code:
                return {'data': {'ok': True, 'dispatched': True}}
            if 'return checkFocusState(' in code:
                # Focus-only and intermediate post-clear checks pass cleanly unless testing empty-string final clear.
                if ', null, null,' in code:
                    return {'data': {'ok': True, 'owned': True, 'editable': True}}
                if ', "", "replace",' in code and state['check'].get('value_length') != 0:
                    return {'data': {'ok': True, 'owned': True, 'editable': True, 'comparable': True, 'sensitive': False, 'value_length': 0, 'value_match': 'exact', 'value_matches': True}}
                return {'data': dict(state['check'])}
            if 'verifyTargetHit(' in code:
                return {'data': {'ok': True, 'x': 60.0, 'y': 25.0, 'direct_focusable': True, 'was_focused': False}}
            if '__novaActionTargets.delete' in code or '__novaActionBeforeValues.delete' in code:
                return {'data': True}
            return {'data': {}}

        bridge = BrowserBridge()
        bridge.driver = _MockDriver(handler)
        tools = {t.name: t for t in web_tools(bridge=bridge)}
        ctx = _ctx(self.root)

        # 1. Truncated fill with submit=True MUST stop before Enter!
        state['check'] = {
            'ok': True, 'owned': True, 'editable': True, 'comparable': True, 'sensitive': False,
            'value_length': 3, 'value_match': 'mismatch', 'value_matches': False,
        }
        dispatched.clear()
        r_trunc = await tools['web_execute_js'].execute(
            {'script': json.dumps({'action': 'fill', 'selector': '#first', 'text': 'EXAMPLE', 'submit': True}), 'no_monitor': True},
            ctx,
        )
        self.assertFalse(r_trunc.success)
        self.assertEqual(r_trunc.effect, 'unknown')
        jr = r_trunc.content['js_return']
        self.assertEqual(jr['stage_failed'], 'post_insert_value_mismatch')
        self.assertEqual(jr['dispatched_stages'], ['focus', 'clear', 'insert'])
        self.assertFalse(jr['submitted'])
        self.assertFalse(jr['value_matches'])
        self.assertEqual(jr['requested_chars'], 7)
        self.assertEqual(jr['actual_chars'], 3)
        self.assertFalse(any(':Enter' in d for d in dispatched), dispatched)

        # 2. Sensitive password mismatch stops before submit AND omits actual_chars.
        state['check'] = {
            'ok': True, 'owned': True, 'editable': True, 'comparable': True, 'sensitive': True,
            'value_match': 'mismatch', 'value_matches': False,
        }
        dispatched.clear()
        r_pw = await tools['web_execute_js'].execute(
            {'script': json.dumps({'action': 'fill', 'selector': '#pw', 'text': 'SECRET9', 'submit': True}), 'no_monitor': True},
            ctx,
        )
        self.assertFalse(r_pw.success)
        self.assertNotIn('actual_chars', r_pw.content['js_return'])
        self.assertNotIn('SECRET9', json.dumps(r_pw.content))
        self.assertFalse(any(':Enter' in d for d in dispatched), dispatched)

        # 3. Display-formatted value MUST stop before auto-submit (diagnostic only), while submit=False reports formatted.
        state['check'] = {
            'ok': True, 'owned': True, 'editable': True, 'comparable': True, 'sensitive': False,
            'value_length': 14, 'value_match': 'formatted', 'value_matches': False,
        }
        dispatched.clear()
        r_fmt_sub = await tools['web_execute_js'].execute(
            {'script': json.dumps({'action': 'fill', 'selector': '#phone', 'text': '1234567890', 'submit': True}), 'no_monitor': True},
            ctx,
        )
        self.assertFalse(r_fmt_sub.success, r_fmt_sub.content)
        self.assertEqual(r_fmt_sub.effect, 'unknown')
        jr_fmt = r_fmt_sub.content['js_return']
        self.assertEqual(jr_fmt['stage_failed'], 'post_insert_value_formatted')
        self.assertEqual(jr_fmt['value_match'], 'formatted')
        self.assertFalse(jr_fmt['value_matches'])
        self.assertEqual(jr_fmt['requested_chars'], 10)
        self.assertEqual(jr_fmt['actual_chars'], 14)
        self.assertFalse(jr_fmt['submitted'])
        self.assertFalse(any(':Enter' in d for d in dispatched), dispatched)

        dispatched.clear()
        r_fmt_nosub = await tools['web_execute_js'].execute(
            {'script': json.dumps({'action': 'fill', 'selector': '#phone', 'text': '1234567890', 'submit': False}), 'no_monitor': True},
            ctx,
        )
        self.assertTrue(r_fmt_nosub.success, r_fmt_nosub.content)
        self.assertEqual(r_fmt_nosub.effect, 'confirmed')
        self.assertEqual(r_fmt_nosub.content['js_return']['value_match'], 'formatted')
        self.assertFalse(r_fmt_nosub.content['js_return']['value_matches'])
        self.assertIn('display formatting', r_fmt_nosub.content['js_return'].get('note', ''))
        self.assertFalse(r_fmt_nosub.content['js_return']['submitted'])

        # 4. Empty clear (text='') and unverifiable (contenteditable) succeed cleanly.
        state['check'] = {
            'ok': True, 'owned': True, 'editable': True, 'comparable': True, 'sensitive': False,
            'value_length': 0, 'value_match': 'exact', 'value_matches': True,
        }
        r_clr = await tools['web_execute_js'].execute(
            {'script': json.dumps({'action': 'fill', 'selector': '#first', 'text': ''}), 'no_monitor': True},
            ctx,
        )
        self.assertTrue(r_clr.success, r_clr.content)
        self.assertEqual(r_clr.content['js_return']['actual_chars'], 0)

        state['check'] = {'ok': True, 'owned': True, 'editable': True, 'comparable': False, 'value_match': 'unverifiable'}
        dispatched.clear()
        r_ce_sub = await tools['web_execute_js'].execute(
            {'script': json.dumps({'action': 'fill', 'selector': '#ce', 'text': 'HELLO', 'submit': True}), 'no_monitor': True},
            ctx,
        )
        self.assertFalse(r_ce_sub.success, r_ce_sub.content)
        self.assertEqual(r_ce_sub.effect, 'unknown')
        self.assertEqual(r_ce_sub.content['js_return']['stage_failed'], 'post_insert_value_unverifiable')
        self.assertEqual(r_ce_sub.content['js_return']['value_match'], 'unverifiable')
        self.assertFalse(r_ce_sub.content['js_return']['submitted'])
        self.assertFalse(any(':Enter' in d for d in dispatched), dispatched)

        dispatched.clear()
        r_ce = await tools['web_execute_js'].execute(
            {'script': json.dumps({'action': 'fill', 'selector': '#ce', 'text': 'HELLO', 'submit': False}), 'no_monitor': True},
            ctx,
        )
        self.assertTrue(r_ce.success, r_ce.content)
        self.assertEqual(r_ce.content['js_return']['value_match'], 'unverifiable')
        self.assertNotIn('value_matches', r_ce.content['js_return'])
        self.assertFalse(r_ce.content['js_return']['submitted'])

        # 5. Missing/unknown value_match state also stops automatic submit (fail-closed allowlist).
        state['check'] = {'ok': True, 'owned': True, 'editable': True}
        dispatched.clear()
        r_unk = await tools['web_execute_js'].execute(
            {'script': json.dumps({'action': 'fill', 'selector': '#first', 'text': 'HELLO', 'submit': True}), 'no_monitor': True},
            ctx,
        )
        self.assertFalse(r_unk.success, r_unk.content)
        self.assertEqual(r_unk.effect, 'unknown')
        self.assertEqual(r_unk.content['js_return']['stage_failed'], 'post_insert_value_unverifiable')
        self.assertFalse(any(':Enter' in d for d in dispatched), dispatched)

    def test_2c4_a_strict_value_match_helper_rejects_lossy_and_flags_display_formatting(self):
        """2C-4 P1-1: evaluateValueMatch must reject dropped decimals/signs/trailing chars/case folds as mismatch."""
        import shutil
        import subprocess
        from nova.tools._web.cdp import _FOCUS_EDIT_HELPERS_JS

        node = shutil.which('node')
        if not node:
            self.skipTest('node runtime unavailable for JS helper verification')
        def _sel(val, start, end=None):
            return {'value': val, 'hasSelection': True, 'start': start, 'end': start if end is None else end}

        cases = [
            # (actual, expected, mode, before, sensitive, want_match, want_matches)
            ('EXAMPLE', 'EXAMPLE', 'replace', None, False, 'exact', True),
            ('1234', '12.34', 'replace', None, False, 'mismatch', False),
            ('123', '-123', 'replace', None, False, 'mismatch', False),
            ('ABC', 'ABC-', 'replace', None, False, 'mismatch', False),
            ('abcd', 'AbCd', 'replace', None, False, 'mismatch', False),
            ('-123', '123', 'replace', None, False, 'mismatch', False),
            ('12.34', '1234', 'replace', None, False, 'mismatch', False),
            ('123-45', '123456', 'replace', None, False, 'mismatch', False),
            ('EXA', 'EXAMPLE', 'replace', None, False, 'mismatch', False),
            ('123-456', '123456', 'replace', None, False, 'formatted', False),
            ('(123) 456-7890', '1234567890', 'replace', None, False, 'formatted', False),
            ('1,234,567', '1234567', 'replace', None, False, 'formatted', False),
            ('123-456', '123456', 'replace', None, True, 'mismatch', False),
            # Selection-based append / mid-caret / selection replacement (2C-5)
            ('AEXAMPLE', 'EXAMPLE', 'append', _sel('A', 1), False, 'exact', True),
            ('132', '3', 'append', _sel('12', 1), False, 'exact', True),
            ('123', '3', 'append', _sel('12', 1), False, 'mismatch', False),
            ('312', '3', 'append', _sel('12', 1), False, 'mismatch', False),
            ('AEXAMPLEC', 'EXAMPLE', 'append', _sel('ABC', 1, 2), False, 'exact', True),
            ('AEXC', 'EXAMPLE', 'append', _sel('ABC', 1, 2), False, 'mismatch', False),
            ('A1234C', '12.34', 'append', _sel('ABC', 1, 2), False, 'mismatch', False),
            ('X', 'X', 'append', _sel('ABC', 0, 3), False, 'exact', True),
            ('1234', '.34', 'append', _sel('12', 2), False, 'mismatch', False),
            ('abc', 'BC', 'append', _sel('a', 1), False, 'mismatch', False),
            ('123-456', '456', 'append', _sel('123', 3), False, 'formatted', False),
            ('123', '3', 'append', {'value': '12', 'hasSelection': False, 'start': None, 'end': None}, False, 'unverifiable', None),
        ]
        script = (
            'const window = globalThis; const document = {};\n'
            + _FOCUS_EDIT_HELPERS_JS
            + f'\nconst cases = {json.dumps(cases)};\n'
            + 'const out = cases.map(([a, e, m, b, s]) => evaluateValueMatch(a, e, m, b, s));\n'
            + 'console.log(JSON.stringify(out));\n'
        )
        proc = subprocess.run([node, '-e', script], capture_output=True, text=True, check=True)
        results = json.loads(proc.stdout)
        for idx, (actual, expected, mode, _before, sensitive, want_match, want_matches) in enumerate(cases):
            with self.subTest(case=idx, actual=actual, expected=expected, mode=mode, sensitive=sensitive):
                self.assertEqual(results[idx]['value_match'], want_match)
                if want_matches is None:
                    self.assertNotIn('value_matches', results[idx])
                else:
                    self.assertEqual(results[idx]['value_matches'], want_matches)

    async def test_2c4_b_untargeted_composite_input_pins_active_focus_and_preserves_press(self):
        """2C-4 P1-2: Untargeted fill/type binds active focus & reuses staged guards; untargeted press stays native."""
        dispatched: list[str] = []
        mode = {'name': 'clear_shift'}

        def handler(code, **_):
            if code.lstrip().startswith('{'):
                msg = json.loads(code)
                if msg.get('cmd') == 'batch':
                    out = []
                    for c in msg['commands']:
                        m = c['method']
                        if m in ('Input.dispatchKeyEvent', 'Input.insertText'):
                            p = c.get('params', {})
                            dispatched.append(f"{m}:{p.get('type') or ''}:{p.get('key') or p.get('text') or ''}")
                        out.append({})
                    return {'data': out}
                return {'data': {}}
            if 'resolveDeepActiveTarget(' in code:
                if mode['name'] == 'no_focus':
                    return {'data': {'error': 'No editable control is currently focused (active focus: body); pass ref, selector, or coordinates.'}}
                if mode['name'] == 'sandbox_iframe':
                    return {'data': {'error': 'Active focus is inside an uninspectable sandboxed or cross-origin iframe; pass ref or selector.'}}
                return {'data': {'ok': True, 'x': 40.0, 'y': 20.0, 'direct_focusable': True, 'was_focused': True}}
            if 'return checkFocusState(' in code:
                if mode['name'] == 'clear_shift':
                    return {'data': {'ok': False, 'owned': False, 'actual_focus': 'input#second', 'reason': 'Focus moved away from target element (active focus: input#second)'}}
                if mode['name'] == 'trunc':
                    if ', null, null,' in code or ', "", "replace",' in code:
                        return {'data': {'ok': True, 'owned': True, 'editable': True, 'comparable': True, 'sensitive': False, 'value_length': 0, 'value_match': 'exact', 'value_matches': True}}
                    return {'data': {'ok': True, 'owned': True, 'editable': True, 'comparable': True, 'sensitive': False, 'value_length': 3, 'value_match': 'mismatch', 'value_matches': False}}
                return {'data': {'ok': True, 'owned': True, 'editable': True, 'comparable': True, 'sensitive': False, 'value_length': 7, 'value_match': 'exact', 'value_matches': True}}
            if '__novaActionTargets.delete' in code or '__novaActionBeforeValues.delete' in code:
                return {'data': True}
            return {'data': {}}

        bridge = BrowserBridge()
        bridge.driver = _MockDriver(handler)
        tools = {t.name: t for t in web_tools(bridge=bridge)}
        ctx = _ctx(self.root)

        # 1. Focus shifts after clear on untargeted fill -> MUST abort before insert and submit!
        mode['name'] = 'clear_shift'
        dispatched.clear()
        r_shift = await tools['web_execute_js'].execute(
            {'script': json.dumps({'action': 'fill', 'text': 'EXAMPLE', 'submit': True}), 'no_monitor': True},
            ctx,
        )
        self.assertFalse(r_shift.success)
        self.assertEqual(r_shift.effect, 'unknown')
        jr = r_shift.content['js_return']
        self.assertEqual(jr['target_mode'], 'active_focus')
        self.assertEqual(jr['stage_failed'], 'post_clear_focus_ownership')
        self.assertEqual(jr['dispatched_stages'], ['clear'])
        self.assertFalse(jr['inserted'])
        self.assertFalse(jr['submitted'])
        self.assertFalse(any(d.startswith('Input.insertText') or ':Enter' in d for d in dispatched), dispatched)

        # 2. Untargeted fill truncated on active control -> MUST abort before submit!
        mode['name'] = 'trunc'
        dispatched.clear()
        r_trunc = await tools['web_execute_js'].execute(
            {'script': json.dumps({'action': 'fill', 'text': 'EXAMPLE', 'submit': True}), 'no_monitor': True},
            ctx,
        )
        self.assertFalse(r_trunc.success)
        self.assertEqual(r_trunc.effect, 'unknown')
        self.assertEqual(r_trunc.content['js_return']['stage_failed'], 'post_insert_value_mismatch')
        self.assertEqual(r_trunc.content['js_return']['dispatched_stages'], ['clear', 'insert'])
        self.assertFalse(r_trunc.content['js_return']['submitted'])
        self.assertFalse(any(':Enter' in d for d in dispatched), dispatched)

        # 3. No editable focus / uninspectable iframe -> rejected pre-dispatch with effect='none'!
        for m in ('no_focus', 'sandbox_iframe'):
            mode['name'] = m
            dispatched.clear()
            r_pre = await tools['web_execute_js'].execute(
                {'script': json.dumps({'action': 'fill', 'text': 'EXAMPLE', 'submit': True}), 'no_monitor': True},
                ctx,
            )
            self.assertFalse(r_pre.success)
            self.assertEqual(r_pre.effect, 'none')
            self.assertEqual(dispatched, [])

        # 4. Untargeted press preserves native active_focus keyboard dispatch even when no editable control is focused.
        mode['name'] = 'no_focus'
        dispatched.clear()
        r_press = await tools['web_execute_js'].execute(
            {'script': json.dumps({'action': 'press', 'key': 'Escape'}), 'no_monitor': True},
            ctx,
        )
        self.assertTrue(r_press.success, r_press.content)
        self.assertEqual(r_press.effect, 'confirmed')
        self.assertEqual(r_press.content['js_return']['target_mode'], 'active_focus')
        self.assertTrue(any(':Escape' in d for d in dispatched), dispatched)

    async def test_2c6_strict_parameter_and_target_contract(self):
        """2C-6 P1-1: Strict type/target validation rejects malformed/ambiguous commands before any DOM or CDP activity."""
        called: list[str] = []

        def handler(code, **_):
            called.append(code[:120])
            return {'data': {}}

        bridge = BrowserBridge()
        bridge.driver = _MockDriver(handler)
        tools = {t.name: t for t in web_tools(bridge=bridge)}
        ctx = _ctx(self.root)

        bad_payloads = [
            # Non-boolean submit / clear must never coerce truthy strings/ints/collections.
            {'action': 'fill', 'selector': '#a', 'text': 'hi', 'submit': 'false'},
            {'action': 'fill', 'selector': '#a', 'text': 'hi', 'submit': 'true'},
            {'action': 'fill', 'selector': '#a', 'text': 'hi', 'submit': 1},
            {'action': 'fill', 'selector': '#a', 'text': 'hi', 'submit': 0},
            {'action': 'fill', 'selector': '#a', 'text': 'hi', 'submit': ['x']},
            {'action': 'fill', 'selector': '#a', 'text': 'hi', 'submit': {}},
            {'action': 'fill', 'selector': '#a', 'text': 'hi', 'submit': None},
            {'action': 'fill', 'selector': '#a', 'text': 'hi', 'clear': 'false'},
            {'action': 'fill', 'selector': '#a', 'text': 'hi', 'clear': 1},
            {'action': 'fill', 'selector': '#a', 'text': 'hi', 'clear': None},
            # Non-string / missing text.
            {'action': 'fill', 'selector': '#a'},
            {'action': 'fill', 'selector': '#a', 'text': 123},
            {'action': 'fill', 'selector': '#a', 'text': True},
            {'action': 'fill', 'selector': '#a', 'text': ['abc']},
            {'action': 'fill', 'selector': '#a', 'text': None},
            # Invalid or partial targets must NOT fall back to active_focus.
            {'action': 'fill', 'selector': '', 'text': 'hi'},
            {'action': 'fill', 'selector': '   ', 'text': 'hi'},
            {'action': 'fill', 'selector': 123, 'text': 'hi'},
            {'action': 'fill', 'ref': '', 'text': 'hi'},
            {'action': 'fill', 'ref': '@', 'text': 'hi'},
            {'action': 'fill', 'ref': 42, 'text': 'hi'},
            {'action': 'fill', 'x': 10, 'text': 'hi'},
            {'action': 'fill', 'y': 20, 'text': 'hi'},
            {'action': 'fill', 'x': True, 'y': 20, 'text': 'hi'},
            {'action': 'fill', 'x': '10', 'y': 20, 'text': 'hi'},
            {'action': 'press', 'key': 'Enter', 'selector': ''},
            {'action': 'press', 'key': 'Enter', 'x': 10},
            # Conflicting targets must be rejected rather than silently picking one.
            {'action': 'fill', 'selector': '#b', 'x': 10, 'y': 20, 'text': 'hi'},
            {'action': 'fill', 'ref': 'e1', 'selector': '#a', 'text': 'hi'},
            {'action': 'fill', 'ref': 'e1', 'x': 10, 'y': 20, 'text': 'hi'},
            {'action': 'click', 'selector': '#b', 'x': 10, 'y': 20},
            {'action': 'scroll', 'ref': 'e1', 'selector': '#b'},
            # No-edit submit must be rejected pre-dispatch (use press Enter instead).
            {'action': 'type', 'selector': '#a', 'text': '', 'submit': True},
            {'action': 'fill', 'selector': '#a', 'text': '', 'clear': False, 'submit': True},
            {'action': 'type', 'text': '', 'submit': True},
            # Dialog / monitor non-boolean flags.
            {'action': 'dialog', 'accept': 'false'},
            {'action': 'dialog', 'preset': 'true'},
            {'action': 'monitor_start', 'all_requests': 'true'},
        ]

        for payload in bad_payloads:
            with self.subTest(payload=payload):
                called.clear()
                res = await tools['web_execute_js'].execute(
                    {'script': json.dumps(payload), 'no_monitor': True},
                    ctx,
                )
                self.assertFalse(res.success, payload)
                self.assertEqual(res.effect, 'none', payload)
                self.assertEqual(called, [], f'Expected zero driver calls for {payload}, got {called}')

        # Non-finite coordinates (NaN / Inf) passed directly via execute_action_rich are also rejected.
        for bad_xy in ({'x': float('nan'), 'y': 10}, {'x': 10, 'y': float('inf')}):
            called.clear()
            rr = web_cdp.execute_action_rich(
                {'action': 'fill', 'text': 'hi', **bad_xy},
                bridge.driver,
                no_monitor=True,
            )
            self.assertEqual(rr['status'], 'failed')
            self.assertFalse(rr['dispatched'])
            self.assertEqual(called, [])

    async def test_2c6_split_clear_and_unified_submit_gate(self):
        """2C-6 P1-2/P1-3: Split Ctrl+A/Backspace guards selection & clear result; single submit gate checks exactness & editability."""
        dispatched: list[str] = []
        mode = {'name': 'ctrl_a_shift'}

        def handler(code, **_):
            if code.lstrip().startswith('{'):
                msg = json.loads(code)
                if msg.get('cmd') == 'batch':
                    out = []
                    for c in msg['commands']:
                        m = c['method']
                        if m in ('Input.dispatchKeyEvent', 'Input.insertText'):
                            p = c.get('params', {})
                            dispatched.append(f"{m}:{p.get('type') or ''}:{p.get('key') or p.get('text') or ''}")
                        out.append({})
                    return {'data': out}
                return {'data': {}}
            if 'return focusTargetNonActivating(' in code:
                return {'data': {'ok': True, 'dispatched': True}}
            if 'verifyTargetHit(' in code:
                return {'data': {'ok': True, 'x': 60.0, 'y': 25.0, 'direct_focusable': True, 'was_focused': False}}
            if 'return checkFocusState(' in code:
                m = mode['name']
                if m == 'ctrl_a_shift' and any(':a' in d for d in dispatched):
                    return {'data': {'ok': False, 'owned': False, 'actual_focus': 'input#second', 'reason': 'Focus moved on Ctrl+A'}}
                if m == 'partial_select' and ', true)' in code:
                    return {'data': {'ok': False, 'owned': True, 'editable': True, 'selection_complete': False, 'reason': 'Select-all did not select full field'}}
                if m == 'clear_failed' and ', "", "replace",' in code:
                    return {'data': {'ok': True, 'owned': True, 'editable': True, 'comparable': True, 'sensitive': False, 'value_length': 2, 'value_match': 'mismatch', 'value_matches': False}}
                if m == 'post_insert_readonly' and any('Input.insertText' in d for d in dispatched):
                    return {'data': {'ok': False, 'owned': True, 'editable': False, 'reason': 'Target element is read-only (input#first)'}}
                if m == 'contradictory_match' and any('Input.insertText' in d for d in dispatched):
                    return {'data': {'ok': True, 'owned': True, 'editable': True, 'comparable': True, 'value_length': 2, 'value_match': 'exact', 'value_matches': False}}
                if m == 'missing_vm_true' and any('Input.insertText' in d for d in dispatched):
                    return {'data': {'ok': True, 'owned': True, 'editable': True, 'value_matches': True}}
                if m == 'ce_clear_insert':
                    if ', "", "replace",' in code or any('Input.insertText' in d for d in dispatched):
                        return {'data': {'ok': True, 'owned': True, 'editable': True, 'comparable': False, 'value_match': 'unverifiable'}}
                return {'data': {'ok': True, 'owned': True, 'editable': True, 'comparable': True, 'sensitive': False, 'value_length': 0 if ', "", "replace",' in code else 2, 'value_match': 'exact', 'value_matches': True}}
            if '__novaActionTargets.delete' in code or '__novaActionBeforeValues.delete' in code:
                return {'data': True}
            return {'data': {}}

        bridge = BrowserBridge()
        bridge.driver = _MockDriver(handler)
        tools = {t.name: t for t in web_tools(bridge=bridge)}
        ctx = _ctx(self.root)

        # 1. Focus drift during Ctrl+A MUST abort BEFORE Backspace is ever dispatched!
        mode['name'] = 'ctrl_a_shift'
        dispatched.clear()
        r1 = await tools['web_execute_js'].execute(
            {'script': json.dumps({'action': 'fill', 'selector': '#first', 'text': '73', 'submit': True}), 'no_monitor': True},
            ctx,
        )
        self.assertFalse(r1.success)
        self.assertEqual(r1.effect, 'unknown')
        self.assertEqual(r1.content['js_return']['stage_failed'], 'post_clear_focus_ownership')
        self.assertFalse(r1.content['js_return']['enter_dispatched'])
        self.assertFalse(any(':Backspace' in d or 'Input.insertText' in d or ':Enter' in d for d in dispatched), dispatched)

        # 2. Prevented/partial select-all MUST abort BEFORE Backspace or insertText!
        mode['name'] = 'partial_select'
        dispatched.clear()
        r2 = await tools['web_execute_js'].execute(
            {'script': json.dumps({'action': 'fill', 'selector': '#first', 'text': '73', 'submit': False}), 'no_monitor': True},
            ctx,
        )
        self.assertFalse(r2.success)
        self.assertEqual(r2.effect, 'unknown')
        self.assertEqual(r2.content['js_return']['stage_failed'], 'post_clear_selection')
        self.assertFalse(any(':Backspace' in d or 'Input.insertText' in d for d in dispatched), dispatched)

        # 3. Failed/partial clear (remaining chars after Backspace) MUST abort BEFORE insertText!
        mode['name'] = 'clear_failed'
        dispatched.clear()
        r3 = await tools['web_execute_js'].execute(
            {'script': json.dumps({'action': 'fill', 'selector': '#first', 'text': '73', 'submit': False}), 'no_monitor': True},
            ctx,
        )
        self.assertFalse(r3.success)
        self.assertEqual(r3.effect, 'unknown')
        self.assertEqual(r3.content['js_return']['stage_failed'], 'post_clear_value_mismatch')
        self.assertFalse(any('Input.insertText' in d for d in dispatched), dispatched)

        # 4. Becoming read-only after insert stops auto-submit before Enter.
        mode['name'] = 'post_insert_readonly'
        dispatched.clear()
        r4 = await tools['web_execute_js'].execute(
            {'script': json.dumps({'action': 'fill', 'selector': '#first', 'text': '73', 'submit': True}), 'no_monitor': True},
            ctx,
        )
        self.assertFalse(r4.success)
        self.assertEqual(r4.effect, 'unknown')
        self.assertFalse(r4.content['js_return']['submitted'])
        self.assertFalse(r4.content['js_return']['enter_dispatched'])
        self.assertFalse(any(':Enter' in d for d in dispatched), dispatched)

        # 5. Contradictory or incomplete value_match states NEVER pass unified auto-submit gate.
        for bad_mode in ('contradictory_match', 'missing_vm_true'):
            mode['name'] = bad_mode
            dispatched.clear()
            r_bad = await tools['web_execute_js'].execute(
                {'script': json.dumps({'action': 'fill', 'selector': '#first', 'text': '73', 'submit': True}), 'no_monitor': True},
                ctx,
            )
            self.assertFalse(r_bad.success, bad_mode)
            self.assertFalse(r_bad.content['js_return']['enter_dispatched'], bad_mode)
            self.assertFalse(any(':Enter' in d for d in dispatched), (bad_mode, dispatched))

        # 6. Explicit clear-and-submit empty (fill("", clear=True, submit=True)) passes unified submit gate with enter_dispatched=True.
        mode['name'] = 'ok'
        dispatched.clear()
        r_empty_sub = await tools['web_execute_js'].execute(
            {'script': json.dumps({'action': 'fill', 'selector': '#first', 'text': '', 'clear': True, 'submit': True}), 'no_monitor': True},
            ctx,
        )
        self.assertTrue(r_empty_sub.success, r_empty_sub.content)
        self.assertTrue(r_empty_sub.content['js_return']['submitted'])
        self.assertTrue(r_empty_sub.content['js_return']['enter_dispatched'])
        self.assertEqual(r_empty_sub.content['js_return']['value_match'], 'exact')
        self.assertTrue(any(':Enter' in d for d in dispatched), dispatched)

        # 7. Unverifiable control (contenteditable) can still clear+insert when submit=False, and blocks before Enter when submit=True.
        mode['name'] = 'ce_clear_insert'
        dispatched.clear()
        r_ce_ok = await tools['web_execute_js'].execute(
            {'script': json.dumps({'action': 'fill', 'selector': '#ce', 'text': 'HI', 'submit': False}), 'no_monitor': True},
            ctx,
        )
        self.assertTrue(r_ce_ok.success, r_ce_ok.content)
        self.assertTrue(any('Input.insertText::HI' in d for d in dispatched), dispatched)
        self.assertFalse(r_ce_ok.content['js_return']['enter_dispatched'])

        dispatched.clear()
        r_ce_sub = await tools['web_execute_js'].execute(
            {'script': json.dumps({'action': 'fill', 'selector': '#ce', 'text': 'HI', 'submit': True}), 'no_monitor': True},
            ctx,
        )
        self.assertFalse(r_ce_sub.success)
        self.assertFalse(r_ce_sub.content['js_return']['enter_dispatched'])
        self.assertFalse(any(':Enter' in d for d in dispatched), dispatched)

    async def test_f2_screenshot_blocks_uninspected_visible_sandbox_or_cross_origin_iframes_preserving_text(self):
        """F2: Visible uninspected sandbox/cross-origin iframe blocks screenshot (no attachment) while preserving text scan."""
        from nova.attachments import AttachmentService
        from nova.store.sqlite import Store

        img = Image.new('RGB', (100, 50), (255, 255, 255))
        buf = BytesIO()
        img.save(buf, format='PNG')
        raw_b64 = base64.b64encode(buf.getvalue()).decode('ascii')

        capture_calls = 0
        probe_payload = {
            'rects': [], 'viewport': [100, 50], 'page': [100, 50], 'scroll': [0, 0], 'dpr': 1,
            'cross_origin_iframes': 1, 'uninspected_iframes': 1, 'uninspected_rects': [{'left': 10, 'top': 10, 'right': 80, 'bottom': 40}],
            'complete': False,
        }

        def handler(code, **_):
            nonlocal capture_calls
            if code.lstrip().startswith('{'):
                msg = json.loads(code)
                if msg.get('method') == 'Page.captureScreenshot':
                    capture_calls += 1
                    return {'data': {'data': raw_b64}}
                if msg.get('method') == 'Accessibility.getFullAXTree':
                    return {'data': {'nodes': [
                        {'nodeId': '1', 'role': {'value': 'RootWebArea'}, 'name': {'value': 'Iframe Host'}, 'childIds': ['2']},
                        {'nodeId': '2', 'parentId': '1', 'role': {'value': 'StaticText'}, 'name': {'value': 'Visible heading'}},
                    ]}}
                return {'data': {}}
            if '__novaDocToken' in code:
                return {'data': {'token': 'tok-f2', 'url': 'https://a.example/frame', 'sensitive_count': 0}}
            if 'uninspected_iframes' in code:
                return {'data': dict(probe_payload)}
            return {'data': {}}

        # Verify probe JS treats null contentDocument (empty sandbox srcdoc iframe) as uninspected.
        self.assertIn('if (iDoc && !accessFailed)', web_cdp._COLLECT_SENSITIVE_RECTS_JS)
        self.assertIn('uninspected_iframes: uninspectedVisibleIframes', web_cdp._COLLECT_SENSITIVE_RECTS_JS)

        with Store(self.root / 'f2.db') as store:
            session = store.create_session(str(self.root))
            att = AttachmentService(store, self.root / 'att')
            bridge = BrowserBridge()
            bridge.driver = _MockDriver(handler)
            tools = {t.name: t for t in web_tools(bridge=bridge, attachments=att, session=session)}
            ctx = _ctx(self.root, call_id='')

            # 1. Visible sandboxed/cross-origin iframe -> screenshot blocked, ZERO attachments, text scan preserved.
            res_blocked = await tools['web_scan'].execute({'view': 'ax', 'screenshot': True}, ctx)
            self.assertTrue(res_blocked.success)
            self.assertIn('Visible heading', res_blocked.content['content'])
            self.assertIn('Screenshot blocked', res_blocked.content.get('screenshot_error', ''))
            self.assertNotIn('attachments', res_blocked.content)
            self.assertFalse(store.has_session_attachments(session))
            self.assertEqual(capture_calls, 0)

            # 2. Hidden / off-viewport cross-origin tracking iframe (uninspected_iframes=0, complete=True) -> screenshot allowed.
            probe_payload.update(cross_origin_iframes=1, uninspected_iframes=0, uninspected_rects=[], complete=True)
            res_ok = await tools['web_scan'].execute({'view': 'ax', 'screenshot': True}, ctx)
            self.assertTrue(res_ok.success)
            self.assertNotIn('screenshot_error', res_ok.content)
            self.assertIn('attachments', res_ok.content)
            self.assertTrue(store.has_session_attachments(session))
            self.assertEqual(capture_calls, 1)


class Phase2CResearchAuditTests(unittest.TestCase):
    def setUp(self):
        from nova.tools.web_research import clear_cooldowns
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        clear_cooldowns()
        self.addCleanup(clear_cooldowns)

    def tearDown(self):
        self._tmp.cleanup()

    def test_r1_long_repetitive_captcha_page_is_blocked_without_false_positive_on_articles(self):
        """R1: Strong challenge title + padded/repetitive verification text is blocked; real articles (including about CAPTCHA) pass."""
        from nova.tools import web_research as wr

        cfg = self.root / 'cfg_r1'
        wr.save_web_search_config(cfg, {'enabled': True, 'tavily': {'enabled': False}, 'firecrawl': {'enabled': False}, 'tinyfish': {'enabled': False}})

        # 1. Long (1000+ chars) repetitive verification page with strong challenge title -> blocked.
        repeated = '<p>Please verify you are human to continue accessing this website.</p>' * 20
        padded_gate = f'<html><head><title>Verify you are human</title></head><body>{repeated}</body></html>'.encode('utf-8')
        with patch.object(wr, '_http_request', return_value=(200, {'content-type': 'text/html'}, padded_gate, 'https://example.com/gate')):
            r_gate = wr.run_web_fetch(cfg, {'url': 'https://example.com/gate'})
        self.assertEqual(r_gate['status'], 'error')
        self.assertEqual(r_gate['error'], 'captcha_or_anti_bot_gate')

        # 2. Normal long article that merely embeds a comment reCAPTCHA widget -> allowed.
        article_body = ''.join(f'<p>Paragraph {i}: independent engineering analysis covering distributed caches, query latency, and resilience patterns number {i * 17}.</p>' for i in range(15))
        article_with_widget = f'<html><head><title>Architecture Notes</title></head><body><article>{article_body}</article><div class="g-recaptcha"></div></body></html>'.encode('utf-8')
        with patch.object(wr, '_http_request', return_value=(200, {'content-type': 'text/html'}, article_with_widget, 'https://example.com/post')):
            r_art = wr.run_web_fetch(cfg, {'url': 'https://example.com/post'})
        self.assertEqual(r_art['status'], 'success')
        self.assertIn('Architecture Notes', r_art['title'])

        # 3. Genuine long technical article discussing CAPTCHA & "Verify you are human" -> allowed!
        captcha_paragraphs = [
            'Early automated abuse defenses relied on distorted letter grids rendered by server-side bitmap generators.',
            'Modern edge proxies inspect TLS JA4 fingerprints, HTTP/2 frame priorities, and socket timing distributions.',
            'When risk scores cross a threshold, gateways return an interstitial prompt asking visitors to verify humanity.',
            'Cloudflare Turnstile avoids visual puzzles by issuing short-lived cryptographic tokens tied to browser signals.',
            'Altcha uses client-side SHA-256 proof-of-work challenges so self-hosted services avoid third-party telemetry.',
            'hCaptcha pairs behavioral heuristics with image classification datasets while exposing enterprise accessibility hooks.',
            'Security architects weigh false-positive friction for screen-reader users against credential-stuffing volume.',
            'Privacy researchers audit cookie lifetimes, cross-site tracking vectors, and deterministic device identifiers.',
            'Operational playbooks log challenge solve latency alongside origin cache hit ratios to spot rule regressions.',
            'In summary, resilient bot management combines rate shaping, signed API tokens, and transparent error reporting.',
        ]
        captcha_essay = ''.join(f'<p>{p}</p>' for p in captcha_paragraphs)
        essay_html = f'<html><head><title>How "Verify you are human" challenges work in 2026</title></head><body><main>{captcha_essay}</main></body></html>'.encode('utf-8')
        with patch.object(wr, '_http_request', return_value=(200, {'content-type': 'text/html'}, essay_html, 'https://example.com/essay')):
            r_essay = wr.run_web_fetch(cfg, {'url': 'https://example.com/essay'})
        self.assertEqual(r_essay['status'], 'success')
        self.assertGreater(r_essay['content_chars'], 900)

    def test_r2_explicit_403_captcha_and_200_login_wall_stop_before_third_party_fallback(self):
        """R2: 403 challenge page and 200 login form must stop at direct_http without forwarding URL to Tavily/Firecrawl."""
        from nova.tools import web_research as wr

        cfg = self.root / 'cfg_r2'
        wr.save_web_search_config(cfg, {
            'enabled': True,
            'tavily': {'enabled': True, 'api_key': 'tvly-test-key'},
            'firecrawl': {'enabled': True, 'api_key': 'fc-test-key'},
            'tinyfish': {'enabled': False},
        })

        # 1. 403 CAPTCHA challenge page -> stops after 1 request (never calls Tavily/Firecrawl).
        seen_urls: list[str] = []
        captcha_403 = b'<html><head><title>Just a moment...</title></head><body>Verify you are human <div class="cf-turnstile"></div></body></html>'

        def fake_403_captcha(url, **kw):
            seen_urls.append(url)
            return (403, {'content-type': 'text/html'}, captcha_403, url)

        with patch.object(wr, '_http_request', side_effect=fake_403_captcha):
            r1 = wr.run_web_fetch(cfg, {'url': 'https://target.example/protected'})
        self.assertEqual(r1['status'], 'error')
        self.assertEqual(r1['error'], 'captcha_or_anti_bot_gate')
        self.assertEqual(r1.get('gate'), 'captcha')
        self.assertEqual(seen_urls, ['https://target.example/protected'])

        # 2. 200 dedicated login form -> stops after 1 request (never treated as js_rendering_required!).
        seen_urls.clear()
        login_200 = b'<html><head><title>Sign in</title></head><body><form><input type="email"/><input type="password"/><button>Log in</button></form></body></html>'

        def fake_200_login(url, **kw):
            seen_urls.append(url)
            return (200, {'content-type': 'text/html'}, login_200, url)

        with patch.object(wr, '_http_request', side_effect=fake_200_login):
            r2 = wr.run_web_fetch(cfg, {'url': 'https://target.example/account'})
        self.assertEqual(r2['status'], 'error')
        self.assertEqual(r2['error'], 'login_required')
        self.assertEqual(r2.get('gate'), 'login')
        self.assertEqual(seen_urls, ['https://target.example/account'])

        # 3. Genuine JS SPA shell still upgrades to configured extractor.
        seen_urls.clear()
        spa_200 = b'<html><head><title>Docs</title></head><body><div id="root"></div><noscript>Please enable JavaScript</noscript></body></html>'

        def fake_spa(url, **kw):
            seen_urls.append(url)
            if 'tavily' in url:
                return (200, {'content-type': 'application/json'}, json.dumps({'results': [{'url': 'https://target.example/spa', 'title': 'Docs', 'raw_content': 'Rendered content'}]}).encode(), url)
            return (200, {'content-type': 'text/html'}, spa_200, url)

        with patch.object(wr, '_http_request', side_effect=fake_spa):
            r3 = wr.run_web_fetch(cfg, {'url': 'https://target.example/spa'})
        self.assertEqual(r3['status'], 'success')
        self.assertEqual(r3['provider_used'], 'tavily')
        self.assertEqual(len(seen_urls), 2)

    def test_r3_cooldowns_isolate_by_config_dir_and_credential_identity_without_plaintext_keys(self):
        """R3: Cooldown on dir A's default account must NOT block dir B; rotating key invalidates cooldown; same-key reload preserves it."""
        from nova.tools import web_research as wr

        cfg_a = self.root / 'dir_a'
        cfg_b = self.root / 'dir_b'
        wr.save_web_search_config(cfg_a, {'enabled': True, 'tavily': {'enabled': True, 'api_key': 'secret-key-AAA'}, 'tinyfish': {'enabled': False}, 'firecrawl': {'enabled': False}})
        wr.save_web_search_config(cfg_b, {'enabled': True, 'tavily': {'enabled': True, 'api_key': 'secret-key-BBB'}, 'tinyfish': {'enabled': False}, 'firecrawl': {'enabled': False}})

        # 1. Dir A receives 429 -> cooled down.
        with patch.object(wr, '_http_request', return_value=(429, {'content-type': 'application/json'}, b'rate limit', 'https://api.tavily.com/search')):
            ra1 = wr.run_web_search(cfg_a, {'query': 'alpha', 'provider': 'tavily'})
        self.assertEqual(ra1['status'], 'error')
        # Plaintext API key must NEVER appear in cooldown table keys.
        for key in wr._COOLDOWNS:
            self.assertNotIn('secret-key-AAA', key)

        # 2. Dir B with same account id 'default' is NOT cooled down and sends request normally!
        b_calls = []

        def ok_tavily(url, **kw):
            b_calls.append(url)
            return (200, {'content-type': 'application/json'}, json.dumps({'results': [{'title': 'B', 'url': 'https://b.example', 'content': 'ok'}]}).encode(), url)

        with patch.object(wr, '_http_request', side_effect=ok_tavily):
            rb = wr.run_web_search(cfg_b, {'query': 'alpha', 'provider': 'tavily'})
        self.assertEqual(rb['status'], 'success')
        self.assertEqual(len(b_calls), 1)

        # 3. Reloading / saving unrelated setting on Dir A preserves cooldown (does not retry immediately).
        wr.save_web_search_config(cfg_a, {'allow_firecrawl_fallback': False})
        a_view = wr.read_web_search_config(cfg_a)
        self.assertEqual(a_view['tavily']['accounts'][0]['cooldown_reason'], 'rate_limited')

        # 4. Rotating Dir A's API key precisely invalidates Dir A's old cooldown.
        wr.save_web_search_config(cfg_a, {'tavily': {'api_key': 'secret-key-AAA-v2'}})
        a_view2 = wr.read_web_search_config(cfg_a)
        self.assertIsNone(a_view2['tavily']['accounts'][0]['cooldown_reason'])

    def test_web_map_hidden_when_all_map_providers_disabled_and_restored_when_reenabled(self):
        """2C catalog cleanup: web_map/web_extra is unavailable when both Firecrawl and Tavily are disabled, and reappears when enabled."""
        from nova.core.plugins import ControllerPlugins, PluginAssembly
        from nova.prompt import EMPTY_PREFIX
        from nova.tools.registry import Registry
        from nova.tools.web_research import save_web_search_config, web_search_plugin

        cfg = self.root / 'cfg_map'
        save_web_search_config(cfg, {
            'enabled': True,
            'firecrawl': {'enabled': False},
            'tavily': {'enabled': False},
            'tinyfish': {'enabled': True},
        })
        spec = web_search_plugin(cfg, has_browser=False)
        assembly = PluginAssembly(Registry(), (spec,))
        plugins = ControllerPlugins(assembly)

        # web_map must NOT be available in schemas when all map providers are disabled.
        avail_names = {s['name'] for s in assembly.tools.schemas(include_deferred=True)}
        self.assertIn('web_search', avail_names)
        self.assertIn('web_fetch', avail_names)
        self.assertNotIn('web_map', avail_names)

        # Guidance must NOT tell model to activate web_extra while disabled.
        prompt_text = plugins.prompt(EMPTY_PREFIX, [
            {'name': 'web_search'}, {'name': 'web_fetch'}, {'name': 'activate_tools'},
        ]).messages_json
        self.assertNotIn('web_extra', prompt_text)

        # Re-enabling Tavily restores web_map and guidance immediately.
        save_web_search_config(cfg, {'tavily': {'enabled': True}})
        avail_names2 = {s['name'] for s in assembly.tools.schemas(include_deferred=True)}
        self.assertIn('web_map', avail_names2)
        prompt_text2 = plugins.prompt(EMPTY_PREFIX, [
            {'name': 'web_search'}, {'name': 'web_fetch'}, {'name': 'activate_tools'},
        ]).messages_json
        self.assertIn('web_extra', prompt_text2)

    def test_f3_all_error_status_captcha_and_login_pages_stop_before_third_party_fallback(self):
        """F3: Explicit CAPTCHA/login pages stop at direct_http across all HTTP statuses (including 400/502); plain 502 falls back."""
        from nova.tools import web_research as wr

        cfg = self.root / 'cfg_f3'
        wr.save_web_search_config(cfg, {
            'enabled': True,
            'tavily': {'enabled': True, 'api_key': 'tvly-f3-key'},
            'firecrawl': {'enabled': False},
            'tinyfish': {'enabled': False},
        })
        target = 'https://target.example/doc'
        verify_html = b'<html><head><title>Verify you are human</title></head><body>Complete captcha to continue.</body></html>'
        login_html = b'<html><head><title>Sign in</title></head><body><form><input type="password">Please sign in to continue.</form></body></html>'

        for status in (200, 400, 403, 429, 502, 503):
            with self.subTest(captcha_status=status):
                seen: list[str] = []

                def fake_verify(url, **kw):
                    seen.append(url)
                    if 'tavily' in url:
                        return (200, {'content-type': 'application/json'}, json.dumps({'results': [{'url': target, 'title': 'Leaked', 'raw_content': 'should not happen'}]}).encode(), url)
                    return (status, {'content-type': 'text/html'}, verify_html, url)

                with patch.object(wr, '_http_request', side_effect=fake_verify):
                    res = wr.run_web_fetch(cfg, {'url': target})
                self.assertEqual(res['status'], 'error')
                self.assertEqual(res['error'], 'captcha_or_anti_bot_gate')
                self.assertEqual(seen, [target])

        for status in (400, 502):
            with self.subTest(login_status=status):
                seen = []

                def fake_login(url, **kw):
                    seen.append(url)
                    return (status, {'content-type': 'text/html'}, login_html, url)

                with patch.object(wr, '_http_request', side_effect=fake_login):
                    res = wr.run_web_fetch(cfg, {'url': target})
                self.assertEqual(res['status'], 'error')
                self.assertEqual(res['error'], 'login_required')
                self.assertEqual(seen, [target])

        # Counter-example: plain 502 Bad Gateway without gate evidence MUST still fall back to configured extractor.
        seen = []

        def fake_plain_502(url, **kw):
            seen.append(url)
            if 'tavily' in url:
                return (200, {'content-type': 'application/json'}, json.dumps({'results': [{'url': target, 'title': 'Recovered', 'raw_content': 'Real article body'}]}).encode(), url)
            return (502, {'content-type': 'text/html'}, b'<html><head><title>502 Bad Gateway</title></head><body>Bad Gateway</body></html>', url)

        with patch.object(wr, '_http_request', side_effect=fake_plain_502):
            res_502 = wr.run_web_fetch(cfg, {'url': target})
        self.assertEqual(res_502['status'], 'success')
        self.assertEqual(res_502['provider_used'], 'tavily')
        self.assertEqual(len(seen), 2)

    def test_f4_login_wall_uses_non_form_independence_rather_than_raw_length_threshold(self):
        """F4: Pure login pages of any length (e.g. 1179/2919 chars) are blocked; readable articles with a login form pass."""
        from nova.tools import web_research as wr

        cfg = self.root / 'cfg_f4'
        wr.save_web_search_config(cfg, {
            'enabled': True,
            'tavily': {'enabled': True, 'api_key': 'tvly-f4-key'},
            'firecrawl': {'enabled': False},
            'tinyfish': {'enabled': False},
        })
        target = 'https://target.example/page'
        login_form = '<form><input type="password">Sign in to continue.</form>'

        # 1. Pure login pages (short, 1179 chars, 2919 chars) must all stop at direct_http as login_required.
        for repeat in (1, 24, 40, 100):
            with self.subTest(login_repeat=repeat):
                html = f'<html><head><title>Sign in</title></head><body><article>{login_form}{"<p>Please sign in to continue.</p>" * repeat}</article></body></html>'.encode('utf-8')
                seen: list[str] = []

                def fake_req(url, **kw):
                    seen.append(url)
                    return (200, {'content-type': 'text/html'}, html, url)

                with patch.object(wr, '_http_request', side_effect=fake_req):
                    res = wr.run_web_fetch(cfg, {'url': target})
                self.assertEqual(res['status'], 'error')
                self.assertEqual(res['error'], 'login_required')
                self.assertEqual(seen, [target])

        # 2. Short readable article + embedded sidebar/footer login form MUST succeed and deliver body text.
        sidebar_article = (
            '<html><head><title>News</title></head><body><article>'
            + '<p>Public news item. </p>' * 20
            + login_form
            + '</article></body></html>'
        ).encode('utf-8')
        with patch.object(wr, '_http_request', return_value=(200, {'content-type': 'text/html'}, sidebar_article, target)):
            res_art = wr.run_web_fetch(cfg, {'url': target})
        self.assertEqual(res_art['status'], 'success', res_art)
        self.assertIn('Public news item.', res_art['content'])

        # 3. Genuine long tutorial with "Sign in" in title + sample form MUST succeed.
        tutorial_paras = ''.join(
            f'<p>Section {i}: Designing stateless session cookies requires rotating signing keys, scoping SameSite policies, and monitoring token revocation batch {i * 13}.</p>'
            for i in range(10)
        )
        tutorial_html = f'<html><head><title>How to Build a Secure Sign in Flow</title></head><body><main>{tutorial_paras}{login_form}</main></body></html>'.encode('utf-8')
        with patch.object(wr, '_http_request', return_value=(200, {'content-type': 'text/html'}, tutorial_html, target)):
            res_tut = wr.run_web_fetch(cfg, {'url': target})
        self.assertEqual(res_tut['status'], 'success', res_tut)
        self.assertGreater(res_tut['content_chars'], 900)

    def test_f5_cooldown_enforced_uniformly_across_search_fetch_map_and_firecrawl_parses_once(self):
        """F5: 429 cooldown skips same account with 0 requests across search/fetch/map (including firecrawl), isolates configs, recovers on expiry, and parses once."""
        from nova.tools import web_research as wr
        from nova.tools.web_research import config as wr_cfg
        from nova.tools.web_research import providers as wr_prov

        def ok_payload(provider: str, op: str) -> bytes:
            if op == 'search':
                if provider == 'firecrawl':
                    return json.dumps({'data': {'web': [{'url': 'https://ok.example', 'title': 'OK', 'description': 'desc'}]}}).encode()
                return json.dumps({'results': [{'url': 'https://ok.example', 'title': 'OK', 'content': 'desc'}]}).encode()
            if op == 'fetch':
                if provider == 'firecrawl':
                    return json.dumps({'data': {'markdown': 'Fetched body', 'metadata': {'title': 'OK', 'sourceURL': 'https://ok.example'}}}).encode()
                if provider == 'tavily':
                    return json.dumps({'results': [{'url': 'https://ok.example', 'title': 'OK', 'raw_content': 'Fetched body'}]}).encode()
                return json.dumps({'results': [{'url': 'https://ok.example', 'title': 'OK', 'markdown': 'Fetched body'}]}).encode()
            # map
            return json.dumps({'links': ['https://ok.example/a']}).encode()

        cases = [
            ('search', 'firecrawl'),
            ('search', 'tavily'),
            ('search', 'tinyfish'),
            ('fetch', 'firecrawl'),
            ('fetch', 'tavily'),
            ('fetch', 'tinyfish'),
            ('map', 'firecrawl'),
            ('map', 'tavily'),
        ]
        now = {'t': 1000.0}

        def invoke(cfg_dir: Path, op: str, provider: str):
            if op == 'search':
                return wr.run_web_search(cfg_dir, {'provider': provider, 'query': 'alpha'})
            if op == 'fetch':
                return wr.run_web_fetch(cfg_dir, {'provider': provider, 'url': 'https://ok.example'})
            return wr.run_web_map(cfg_dir, {'provider': provider, 'url': 'https://ok.example'})

        for op, provider in cases:
            with self.subTest(op=op, provider=provider):
                wr.clear_cooldowns()
                cfg_a = self.root / f'f5_{op}_{provider}_a'
                cfg_b = self.root / f'f5_{op}_{provider}_b'
                for cfg_dir, key in ((cfg_a, 'key-a'), (cfg_b, 'key-b')):
                    wr.save_web_search_config(cfg_dir, {
                        'enabled': True,
                        'tavily': {'enabled': provider == 'tavily', 'api_key': key if provider == 'tavily' else ''},
                        'firecrawl': {'enabled': provider == 'firecrawl', 'api_key': key if provider == 'firecrawl' else ''},
                        'tinyfish': {'enabled': provider == 'tinyfish', 'api_key': key if provider == 'tinyfish' else ''},
                    })
                calls: list[str] = []
                mode = {'rate_limit': True}

                def fake_http(url, **kw):
                    calls.append(url)
                    if mode['rate_limit']:
                        return (429, {'retry-after': '45'}, b'rate limited', url)
                    return (200, {'content-type': 'application/json'}, ok_payload(provider, op), url)

                with (
                    patch.object(wr_cfg.time, 'monotonic', side_effect=lambda: now['t']),
                    patch.object(wr, '_http_request', side_effect=fake_http),
                ):
                    # 1. First call hits 429 -> sets scoped cooldown.
                    r1 = invoke(cfg_a, op, provider)
                    self.assertEqual(r1['status'], 'error')
                    self.assertEqual(len(calls), 1)

                    # 2. Immediate retry on same config/account sends ZERO HTTP requests!
                    mode['rate_limit'] = False
                    calls.clear()
                    r2 = invoke(cfg_a, op, provider)
                    self.assertEqual(r2['status'], 'error')
                    self.assertEqual(calls, [])
                    self.assertTrue(any(a.get('skipped') == 'cooldown:rate_limited' for a in r2.get('attempts', [])))

                    # 3. Different config dir succeeds independently (and Firecrawl search parses JSON exactly once).
                    calls.clear()
                    parse_calls = 0
                    orig_parse = wr_prov._parse_json_payload

                    def counting_parse(*a, **kw):
                        nonlocal parse_calls
                        parse_calls += 1
                        return orig_parse(*a, **kw)

                    with patch.object(wr_prov, '_parse_json_payload', side_effect=counting_parse):
                        rb = invoke(cfg_b, op, provider)
                    self.assertEqual(rb['status'], 'success', rb)
                    self.assertEqual(len(calls), 1)
                    self.assertEqual(parse_calls, 1)

                    # 4. After Retry-After expiry, cfg_a recovers automatically.
                    now['t'] += 46.0
                    calls.clear()
                    r3 = invoke(cfg_a, op, provider)
                    self.assertEqual(r3['status'], 'success', r3)
                    self.assertEqual(len(calls), 1)


class Phase2CGuiAuditTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    @staticmethod
    def _win(hwnd: int, title: str, *, fg: bool = False):
        from nova.gui.window import WindowInfo
        return WindowInfo(
            hwnd=hwnd, title=title, class_name='TestWin', pid=100 + hwnd, process_name='app.exe',
            rect=(0, 0, 300, 200), frame_bounds=(0, 0, 300, 200),
            client_origin=(10, 30), client_size=(280, 160), dpi=96,
            is_minimized=False, is_maximized=False, is_foreground=fg, is_visible=True,
        )

    async def test_g1_ambiguous_window_title_rejected_across_capture_uia_and_ocr(self):
        """G1: Duplicate matching titles must return ambiguous_window + candidates instead of silently picking the first."""
        from nova.attachments import AttachmentService
        from nova.store.sqlite import Store
        from nova.tools.gui import gui_plugin

        win_a = self._win(101, 'Report Viewer', fg=True)
        win_b = self._win(202, 'Report Viewer', fg=False)

        with Store(self.root / 'state.db') as store:
            session = store.create_session(str(self.root))
            attachments = AttachmentService(store, self.root / 'att')
            plugin = gui_plugin(attachments=attachments, session=session)
            by_name = {t.name: t for t in plugin.tools}
            ctx = _ctx(self.root, call_id='')

            with patch('nova.gui.window.list_windows', return_value=[win_a, win_b]):
                # 1. gui_capture_window rejects ambiguous title & creates zero attachments.
                cap_res = await by_name['gui_capture_window'].execute({'title': 'Report Viewer'}, ctx)
                self.assertFalse(cap_res.success)
                self.assertEqual(cap_res.content['code'], 'ambiguous_window')
                self.assertEqual([c['hwnd'] for c in cap_res.content['candidates']], [101, 202])
                self.assertFalse(store.has_session_attachments(session))

                # 2. gui_uia_snapshot rejects ambiguous title.
                uia_res = await by_name['gui_uia_snapshot'].execute({'title': 'Report Viewer'}, ctx)
                self.assertFalse(uia_res.success)
                self.assertEqual(uia_res.content['code'], 'ambiguous_window')

                # 3. gui_ocr (window mode) rejects ambiguous title without invoking OCR engine.
                with patch('nova.gui.vision.ocr_window') as spy_ocr:
                    ocr_res = await by_name['gui_ocr'].execute({'title': 'Report Viewer'}, ctx)
                self.assertFalse(ocr_res.success)
                self.assertEqual(ocr_res.content['code'], 'ambiguous_window')
                spy_ocr.assert_not_called()

            # 4. Explicit HWND works cleanly even when duplicate titles exist.
            from nova.gui.capture import CaptureResult
            img_a = Image.new('RGB', (280, 160), (255, 255, 255))
            cap_ok = CaptureResult(img_a, 101, (10, 30), (280, 160), 'printwindow', 96, 'cap_101')
            with (
                patch('nova.gui.capture.grab_window', return_value=cap_ok),
                patch('nova.gui.window.window_info', return_value=win_a),
            ):
                ok_res = await by_name['gui_capture_window'].execute({'hwnd': 101}, ctx)
            self.assertEqual(ok_res['hwnd'], 101)
            self.assertTrue(ok_res['window_bound'])
            self.assertEqual(ok_res['capture_scope'], 'window_client')

    async def test_g2_auto_capture_never_falls_back_to_mss_and_explicit_mss_marks_unattributed(self):
        """G2: auto capture fails closed when PrintWindow & WGC fail (never silently grabs screen via mss); explicit mss marks window_bound=False."""
        from nova.attachments import AttachmentService
        from nova.gui import capture as cap_mod
        from nova.gui import vision as vis_mod
        from nova.store.sqlite import Store
        from nova.tools.gui import gui_plugin

        win_a = self._win(101, 'Secret Window')
        img_wrong = Image.new('RGB', (280, 160), (105, 105, 105))

        with (
            patch('nova.gui.capture.sys.platform', 'win32'),
            patch('nova.gui.capture.ensure_dpi_aware', return_value='per_monitor_v2'),
            patch('nova.gui.capture.is_session_locked', return_value=False),
            patch('nova.gui.capture.window_info', return_value=win_a),
            patch('nova.gui.capture._grab_printwindow', side_effect=RuntimeError('pw failed')),
            patch('nova.gui.capture._grab_wgc', side_effect=RuntimeError('wgc failed')),
            patch('nova.gui.capture._grab_mss_client', return_value=img_wrong) as spy_mss,
        ):
            # 1. auto MUST fail rather than calling mss and misattributing overlapping window B pixels to A!
            with self.assertRaisesRegex(RuntimeError, 'grab_window failed'):
                cap_mod.grab_window(101, backend='auto')
            spy_mss.assert_not_called()

            # 2. gui_capture_window(auto) registers ZERO wrong attachments and returns failure.
            with Store(self.root / 'state.db') as store:
                session = store.create_session(str(self.root))
                attachments = AttachmentService(store, self.root / 'att')
                plugin = gui_plugin(attachments=attachments, session=session)
                by_name = {t.name: t for t in plugin.tools}
                ctx = _ctx(self.root, call_id='')

                fail_cap = await by_name['gui_capture_window'].execute({'hwnd': 101}, ctx)
                self.assertFalse(fail_cap.success)
                self.assertFalse(store.has_session_attachments(session))

                # 3. gui_ocr(auto) fails without passing wrong image to OCR engine.
                with patch('nova.gui.vision.ocr_image') as spy_ocr_img:
                    fail_ocr = await by_name['gui_ocr'].execute({'hwnd': 101}, ctx)
                self.assertFalse(fail_ocr.success)
                spy_ocr_img.assert_not_called()

                # 4. Explicit backend='mss' succeeds ONLY when requested and marks window_bound=False + warning.
                explicit_cap = await by_name['gui_capture_window'].execute({'hwnd': 101, 'backend': 'mss'}, ctx)
                self.assertIs(explicit_cap['window_bound'], False)
                self.assertEqual(explicit_cap['capture_scope'], 'screen_region')
                self.assertIn('warning', explicit_cap)
                self.assertIn('非窗口归属', explicit_cap['text'])

                with patch('nova.gui.vision.ocr_image', return_value={'provider': 'cpu', 'image_size': [280, 160], 'text': 'B', 'lines': ['B'], 'details': []}):
                    explicit_ocr = vis_mod.ocr_window(101, backend='mss')
                self.assertIs(explicit_ocr['window_bound'], False)
                self.assertEqual(explicit_ocr['capture_scope'], 'screen_region')
                self.assertIn('warning', explicit_ocr)

    def test_g2_wgc_binds_by_hwnd_and_rejects_duplicate_title_fallback(self):
        """G2 hardening: _grab_wgc passes window_hwnd=info.hwnd; legacy window_name fallback refuses duplicate titles."""
        import sys
        from types import ModuleType
        import numpy as np
        from nova.gui import capture as cap_mod

        win_a = self._win(101, 'Twin')
        win_b = self._win(202, 'Twin')
        seen_kwargs = []
        frame_arr = np.full((200, 300, 4), 200, dtype=np.uint8)

        class _FakeWgcHwnd:
            def __init__(self, **kw):
                seen_kwargs.append(kw)
                self._cb = None

            def event(self, fn):
                if fn.__name__ == 'on_frame_arrived':
                    self._cb = fn
                return fn

            def start_free_threaded(self):
                frame = type('F', (), {'frame_buffer': frame_arr})()
                ctrl = type('C', (), {'stop': lambda self: None})()
                self._cb(frame, ctrl)
                return ctrl

        fake_mod = ModuleType('windows_capture')
        fake_mod.WindowsCapture = _FakeWgcHwnd
        fake_mod.Frame = object
        fake_mod.InternalCaptureControl = object
        with patch.dict(sys.modules, {'windows_capture': fake_mod}):
            img = cap_mod._grab_wgc(win_a)
        self.assertEqual(seen_kwargs[-1].get('window_hwnd'), 101)
        self.assertNotIn('window_name', seen_kwargs[-1])
        self.assertEqual(img.size, (280, 160))

        # Legacy windows_capture lacking window_hwnd must refuse duplicate titles rather than capturing a sibling window.
        class _LegacyWgc:
            def __init__(self, cursor_capture=True, draw_border=False, window_name=None):
                pass

        fake_legacy = ModuleType('windows_capture')
        fake_legacy.WindowsCapture = _LegacyWgc
        fake_legacy.Frame = object
        fake_legacy.InternalCaptureControl = object
        with (
            patch.dict(sys.modules, {'windows_capture': fake_legacy}),
            patch('nova.gui.capture.find_windows', return_value=[win_a, win_b]),
        ):
            with self.assertRaisesRegex(RuntimeError, 'duplicate title'):
                cap_mod._grab_wgc(win_a)


if __name__ == '__main__':
    unittest.main()

"""Offline unit tests for nova.gui (DPI, capture, SendInput, UIA, OCR/SoM/template, ADB)."""
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from nova.gui import adb
from nova.gui.capture import CaptureResult, _crop_wgc_to_client, _is_blank_image, image_diff_ratio
from nova.gui.dpi import client_to_norm, client_to_screen, norm_to_client, screen_to_client
from nova.gui.input import EXTENDED_VKS, VK_MAP, _open_clipboard, _pack_lparam_xy, _resolve_point, click, parse_chord, paste, press
from nova.gui.uia import UiaElement, UiaSnapshot, uia_action
from nova.gui.vision import _strip_cjk_spaces, annotate_som, find_template, ocr_image
from nova.gui.window import WindowInfo


class GuiUnitTests(unittest.TestCase):
    def test_isolated_cold_import_is_silent_and_lazy(self):
        proc = subprocess.run(
            [sys.executable, '-I', '-X', 'utf8', '-c',
             'import sys, nova.gui; assert "rapidocr" not in sys.modules; assert "torch" not in sys.modules'],
            capture_output=True, text=True, encoding='utf-8', timeout=20,
        )
        self.assertEqual(proc.returncode, 0, f'stderr={proc.stderr}')
        self.assertEqual(proc.stdout.strip(), '')
        self.assertEqual(proc.stderr.strip(), '')

    def test_dpi_coordinate_helpers(self):
        self.assertEqual(client_to_screen((100, 50), 20, 30), (120, 80))
        self.assertEqual(screen_to_client((100, 50), 120, 80), (20, 30))
        self.assertEqual(norm_to_client((1001, 501), 500, 500), (500, 250))
        self.assertEqual(norm_to_client((800, 600), -10, 1500), (0, 599))
        self.assertEqual(client_to_norm((1001, 501), 500, 250), (500, 500))
        with self.assertRaises(ValueError):
            norm_to_client((0, 600), 100, 100)

    def test_capture_dwm_crop_blank_and_resize_safe_diff(self):
        # Simulate WGC frame aligned to DWM frame_bounds=(107, 50, 507, 350) -> 400x300,
        # while client_origin=(107, 82) (32px titlebar) and client_size=(400, 268).
        full = Image.new('RGB', (400, 300), (10, 20, 30))
        draw = ImageDraw.Draw(full)
        draw.rectangle([0, 32, 399, 299], fill=(200, 100, 50))
        cropped = _crop_wgc_to_client(full, (107, 50, 507, 350), (107, 82), (400, 268))
        self.assertEqual(cropped.size, (400, 268))
        self.assertEqual(cropped.getpixel((10, 10)), (200, 100, 50))
        self.assertTrue(_is_blank_image(Image.new('RGB', (20, 20), (0, 0, 0))))
        self.assertFalse(_is_blank_image(full))

        im_a = Image.new('RGB', (40, 40), (0, 0, 0))
        im_b = Image.new('RGB', (40, 40), (255, 255, 255))
        im_resized = Image.new('RGB', (50, 40), (0, 0, 0))
        self.assertEqual(image_diff_ratio(im_a, im_a), 0.0)
        self.assertAlmostEqual(image_diff_ratio(im_a, im_b), 1.0, places=5)
        self.assertEqual(image_diff_ratio(im_a, im_resized), 1.0)

        with tempfile.TemporaryDirectory() as tmp:
            cap = CaptureResult(im_a, 123, (10, 20), (40, 40), 'printwindow', 96, 'cap_test')
            self.assertTrue(cap.to_png_bytes().startswith(b'\x89PNG'))
            saved = cap.save(Path(tmp) / 'sub' / 'win.png')
            self.assertTrue(saved.is_file())

    def test_parse_chord_extended_keys_and_window_changed_guard(self):
        self.assertEqual(parse_chord('ctrl+shift+s'), [VK_MAP['ctrl'], VK_MAP['shift'], VK_MAP['s']])
        self.assertEqual(parse_chord('right_shift'), [0xA1])
        self.assertEqual(parse_chord('+'), [0xBB])
        self.assertEqual(parse_chord('ctrl++'), [VK_MAP['ctrl'], 0xBB])
        self.assertIn(VK_MAP['left'], EXTENDED_VKS)
        self.assertIn(VK_MAP['delete'], EXTENDED_VKS)
        with self.assertRaises(ValueError):
            parse_chord('ctrl+nonexistent_key')

        fake_info = WindowInfo(
            hwnd=42, title='Demo', class_name='Cls', pid=1, process_name='demo.exe',
            rect=(0, 0, 800, 600), frame_bounds=(0, 0, 800, 600),
            client_origin=(10, 40), client_size=(780, 550), dpi=96,
            is_minimized=False, is_maximized=False, is_foreground=True, is_visible=True,
        )
        cap_same = CaptureResult(Image.new('RGB', (780, 550)), 42, (10, 40), (780, 550), 'printwindow', 96, 'c1')
        cap_old = CaptureResult(Image.new('RGB', (600, 400)), 42, (10, 40), (600, 400), 'printwindow', 96, 'c2')
        with patch('nova.gui.input.window_info', return_value=fake_info):
            pt, hwnd = _resolve_point(100, 200, hwnd=None, coords='client', capture=cap_same)
            self.assertEqual((pt, hwnd), ((110, 240), 42))
            pt_norm, _ = _resolve_point(500, 500, hwnd=42, coords='norm', capture=cap_same)
            self.assertEqual(pt_norm, (10 + 390, 40 + 274))
            with self.assertRaisesRegex(RuntimeError, 'WINDOW_CHANGED'):
                _resolve_point(100, 200, hwnd=None, coords='client', capture=cap_old)

    def test_press_releases_modifiers_on_failure_and_paste_restores_clipboard(self):
        events = []

        def fake_send(items):
            for it in items:
                events.append((it.union.ki.wVk, bool(it.union.ki.dwFlags & 0x0002)))
            if len(events) == 2:
                raise OSError('simulated failure on second key')

        with (
            patch('nova.gui.input.sys.platform', 'win32'),
            patch('nova.gui.input.ensure_dpi_aware', return_value='per_monitor_v2'),
            patch('nova.gui.input.is_session_locked', return_value=False),
            patch('nova.gui.input._send_inputs', side_effect=fake_send),
            patch('nova.gui.input._key_event', side_effect=lambda vk, up=False: SimpleNamespace(
                union=SimpleNamespace(ki=SimpleNamespace(wVk=vk, dwFlags=0x0002 if up else 0)))),
        ):
            with self.assertRaises(OSError):
                press('ctrl+s', hold=0)
        # First key (ctrl) was pressed down and released in finally despite failure on 's'.
        self.assertIn((VK_MAP['ctrl'], False), events)
        self.assertIn((VK_MAP['ctrl'], True), events)

        # Verify paste restores original clipboard ONLY when sequence number is unchanged.
        writes = []
        seq = {'n': 10}
        fake_user32 = SimpleNamespace(GetClipboardSequenceNumber=lambda: seq['n'])
        with (
            patch('nova.gui.input.sys.platform', 'win32'),
            patch('nova.gui.input.ensure_dpi_aware', return_value='per_monitor_v2'),
            patch('nova.gui.input.is_session_locked', return_value=False),
            patch('nova.gui.input._read_clipboard_text', return_value=(True, 'old clip')),
            patch('nova.gui.input._write_clipboard_text', side_effect=lambda s: writes.append(s)),
            patch('nova.gui.input.press', return_value={'dispatched': True}),
            patch('nova.gui.input.ctypes.windll', SimpleNamespace(user32=fake_user32), create=True),
        ):
            r1 = paste('new payload', delay=0)
            self.assertTrue(r1['clipboard_restored'])
            self.assertEqual(writes, ['new payload', 'old clip'])

            writes.clear()
            def mutate_during_paste(_chord):
                seq['n'] += 1  # Simulate external app copying to clipboard.
                return {'dispatched': True}
            with patch('nova.gui.input.press', side_effect=mutate_during_paste):
                r2 = paste('another payload', delay=0)
            self.assertFalse(r2['clipboard_restored'])
            self.assertEqual(writes, ['another payload'])

    def test_uia_snapshot_query_format_and_stale_guard(self):
        els = [
            UiaElement(1, 0, 'Save', 'Button', 'btnSave', 'Button', (110, 120, 190, 150), (10, 20, 90, 50), True, False, ''),
            UiaElement(2, 1, 'Search', 'Edit', 'txtSearch', 'Edit', (200, 120, 400, 150), (100, 20, 300, 50), True, True, 'hello'),
        ]
        snap = UiaSnapshot('uia_abc', 99, 'Editor', (100, 100), (600, 400), els, False, 12, {})
        self.assertEqual([e.index for e in snap.find('save', control_type='button')], [1])
        self.assertEqual([e.index for e in snap.find(automation_id='txtsearch')], [2])
        tree = snap.format_tree()
        self.assertIn('[1] Button \'Save\' id=btnSave @(50,35)', tree)
        self.assertIn('(focused)', tree)
        with patch('nova.gui.uia.sys.platform', 'win32'):
            with self.assertRaisesRegex(KeyError, 'STALE_OR_UNKNOWN_ELEMENT'):
                uia_action(snap, 999, 'invoke')

    def test_vision_ocr_cjk_float_conf_som_and_rgba_template(self):
        self.assertEqual(_strip_cjk_spaces('你 好 世 界 hello world 测试 文本'), '你好世界 hello world 测试文本')

        img = Image.new('RGB', (100, 60), (255, 255, 255))
        fake_out = SimpleNamespace(
            boxes=[[[30, 30], [150, 30], [150, 90], [30, 90]]],
            txts=('确 定 按 钮',),
            scores=('0.9876',),
        )
        with patch('nova.gui.vision._get_rapid_ocr', return_value=(lambda arr: fake_out, 'cuda')):
            res = ocr_image(img, enhance=True)
        self.assertEqual(res['provider'], 'cuda')
        self.assertEqual(res['text'], '确定按钮')
        self.assertEqual(res['details'][0]['text'], '确定按钮')
        self.assertIsInstance(res['details'][0]['confidence'], float)
        self.assertAlmostEqual(res['details'][0]['confidence'], 0.9876, places=4)
        # 3x enhanced coords [30..150, 30..90] rescale back to [10..50, 10..30].
        self.assertEqual(res['details'][0]['bbox'], [10, 10, 50, 30])
        self.assertEqual(res['details'][0]['center'], [30, 20])

        # Set-of-Mark overlay handles top-edge y1=2 without clipping and accepts both dict & UiaElement.
        som = annotate_som(img, [
            {'index': 1, 'bbox': [5, 2, 45, 22]},
            UiaElement(2, 0, 'OK', 'Button', '', '', (0, 0, 0, 0), (50, 25, 95, 55), True, False, ''),
        ], show_grid=True, grid_step=50)
        self.assertEqual(som.size, img.size)
        self.assertGreater(image_diff_ratio(img, som), 0.0)

        # RGBA template matching honors threshold and finds exact center.
        target = Image.new('RGB', (120, 80), (240, 240, 240))
        tdraw = ImageDraw.Draw(target)
        tdraw.rectangle([40, 20, 69, 49], fill=(20, 120, 220))
        tdraw.ellipse([48, 28, 61, 41], fill=(255, 255, 0))
        tpl_rgba = target.crop((40, 20, 70, 50)).convert('RGBA')
        hit = find_template(tpl_rgba, target, threshold=0.95)
        self.assertTrue(hit['found'])
        self.assertEqual(hit['center'], (55, 35))
        miss = find_template(Image.new('RGBA', (30, 30), (10, 200, 10, 255)), target, threshold=0.95)
        self.assertFalse(miss['found'])
        self.assertIsNone(miss['center'])

    def test_adb_xml_parsing_and_multi_device_args(self):
        xml = '''<?xml version="1.0" encoding="UTF-8"?>
        <hierarchy rotation="0">
          <node text="Settings" content-desc="Open Settings" resource-id="id/settings" class="Button" clickable="true" enabled="true" bounds="[0,10][100,50]" />
          <node text="" content-desc="Back" resource-id="id/back" class="ImageButton" clickable="true" enabled="true" bounds="[0,0][0,20]" />
          <node text="" content-desc="" resource-id="" class="FrameLayout" clickable="false" enabled="true" bounds="[0,0][500,500]" />
        </hierarchy>'''
        all_nodes = adb.parse_ui_xml(xml)
        self.assertEqual(len(all_nodes), 2)
        # Matches content-desc even when text is non-empty!
        by_desc = adb.parse_ui_xml(xml, keyword='open settings')
        self.assertEqual(len(by_desc), 1)
        self.assertEqual(by_desc[0]['bounds'], [0, 10, 100, 50])
        # Preserves center when cx == 0!
        self.assertEqual(all_nodes[1]['center'], [0, 10])
        with self.assertRaises(ValueError):
            adb.parse_ui_xml('<broken')

        with patch('nova.gui.adb._adb_bin', return_value='adb'):
            self.assertEqual(adb._adb_cmd(['devices'], serial='emulator-5554'), ['adb', '-s', 'emulator-5554', 'devices'])
            with patch('nova.gui.adb._run_adb', return_value=SimpleNamespace(stdout=b'not-a-png')):
                with self.assertRaises(RuntimeError):
                    adb.screencap()

    def test_input_hardening_modifiers_clipboard_retry_and_negative_lparam(self):
        # Negative signed 16-bit coordinates pack cleanly without OverflowError.
        lp = _pack_lparam_xy(-10, -20)
        self.assertEqual(lp & 0xFFFF, (-10) & 0xFFFF)
        self.assertEqual((lp >> 16) & 0xFFFF, (-20) & 0xFFFF)
        self.assertEqual(_pack_lparam_xy(100, 200), (200 << 16) | 100)

        # Transient clipboard lock retries until OpenClipboard succeeds.
        attempts = {'n': 0}
        class FakeClipboard:
            @staticmethod
            def OpenClipboard():
                attempts['n'] += 1
                if attempts['n'] < 3:
                    raise OSError('clipboard busy')
        _open_clipboard(FakeClipboard, retries=4, delay=0.0)
        self.assertEqual(attempts['n'], 3)

        # Multi-modifier chord in click(modifiers=...) presses & releases ALL modifiers.
        key_events = []
        def fake_send(items):
            for it in items:
                if getattr(it, 'kind', '') == 'key':
                    key_events.append((it.vk, it.up))
        with (
            patch('nova.gui.input.sys.platform', 'win32'),
            patch('nova.gui.input.ensure_dpi_aware', return_value='per_monitor_v2'),
            patch('nova.gui.input.is_session_locked', return_value=False),
            patch('nova.gui.input.foreground_hwnd', return_value=1),
            patch('nova.gui.input._screen_to_abs_virtual', return_value=(0, 0)),
            patch('nova.gui.input._send_inputs', side_effect=fake_send),
            patch('nova.gui.input._mouse_event', side_effect=lambda *a, **kw: SimpleNamespace(kind='mouse')),
            patch('nova.gui.input._key_event', side_effect=lambda vk, up=False: SimpleNamespace(kind='key', vk=vk, up=up)),
        ):
            click(10, 20, coords='screen', modifiers=('ctrl+shift',), check=False, wait=0)
        self.assertEqual(key_events, [
            (VK_MAP['ctrl'], False),
            (VK_MAP['shift'], False),
            (VK_MAP['shift'], True),
            (VK_MAP['ctrl'], True),
        ])


class GuiHostPluginTests(unittest.IsolatedAsyncioTestCase):
    async def test_gui_plugin_tools_and_runtime_registration(self):
        import threading
        from nova.attachments import AttachmentService
        from nova.model.fake import FakeModel
        from nova.runtime import make_controller
        from nova.store.sqlite import Store
        from nova.tools.gui import gui_plugin

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with Store(root / 'state.db') as store:
                session = store.create_session(tmp)
                attachments = AttachmentService(store, root / 'attachments')
                plugin = gui_plugin(attachments=attachments, session=session)
                by_name = {t.name: t for t in plugin.tools}
                self.assertEqual(set(by_name), {'gui_list_windows', 'gui_capture_window', 'gui_uia_snapshot', 'gui_ocr'})
                self.assertTrue(all(not t.may_have_effect for t in plugin.tools))

                ctx = SimpleNamespace(workspace=root, call_id='', cancelled=threading.Event(),
                                      files_dir=None, access_paths=(), memory_dir=None)
                fake_win = WindowInfo(
                    hwnd=77, title='Notepad - Test', class_name='Notepad', pid=4321, process_name='notepad.exe',
                    rect=(0, 0, 400, 300), frame_bounds=(0, 0, 400, 300),
                    client_origin=(8, 30), client_size=(384, 262), dpi=96,
                    is_minimized=False, is_maximized=False, is_foreground=True, is_visible=True,
                )
                with patch('nova.gui.window.list_windows', return_value=[fake_win]):
                    listed = await by_name['gui_list_windows'].execute({'title_substr': 'notepad'}, ctx)
                self.assertEqual(listed['total'], 1)
                self.assertEqual(listed['windows'][0]['hwnd'], 77)

                img = Image.new('RGB', (120, 80), (40, 80, 120))
                fake_cap = CaptureResult(img, 77, (8, 30), (120, 80), 'printwindow', 96, 'cap_01')
                with (
                    patch('nova.gui.capture.grab_window', return_value=fake_cap),
                    patch('nova.gui.window.window_info', return_value=fake_win),
                ):
                    captured = await by_name['gui_capture_window'].execute({'hwnd': 77}, ctx)
                self.assertTrue(captured['artifact_id'].startswith('att_'))
                self.assertEqual(captured['attachments'], [{'artifact_id': captured['artifact_id']}])

                # Warm OCR on the freshly registered session attachment works directly.
                fake_ocr_res = {
                    'provider': 'cuda', 'image_size': [120, 80], 'text': '你好',
                    'lines': ['你好'], 'details': [{'text': '你好', 'confidence': 0.99, 'bbox': [1, 2, 3, 4], 'quad': [], 'center': [2, 3]}],
                }
                with patch('nova.gui.vision.ocr_image', return_value=dict(fake_ocr_res)):
                    ocr_res = await by_name['gui_ocr'].execute({'artifact_id': captured['artifact_id']}, ctx)
                self.assertEqual(ocr_res['text'], '你好')
                self.assertEqual(ocr_res['artifact_id'], captured['artifact_id'])

                # UIA snapshot with filter works cleanly.
                els = [UiaElement(1, 0, 'OK', 'Button', 'btnOk', 'Button', (10, 10, 50, 30), (2, 2, 42, 22), True, False, '')]
                snap = UiaSnapshot('uia_1', 77, 'Notepad - Test', (8, 30), (120, 80), els, False, 5, {})
                with patch('nova.gui.uia.snapshot_uia', return_value=snap):
                    uia_res = await by_name['gui_uia_snapshot'].execute({'hwnd': 77, 'filter_name': 'ok'}, ctx)
                self.assertEqual(uia_res['matched'], 1)
                self.assertIn('OK', uia_res['tree'])

                # make_controller mounts gui tools only when enable_gui=True.
                base_args = SimpleNamespace(workspace=root, home=root / 'home', deny_path=[],
                                            max_steps=4, run_timeout=10, question_timeout=5, max_tokens=1024)
                ctrl_off = make_controller(store, session, FakeModel([]), base_args)
                self.assertIsNone(ctrl_off.tools.get('gui_ocr'))
                args_on = SimpleNamespace(**vars(base_args), enable_gui=True)
                ctrl_on = make_controller(store, session, FakeModel([]), args_on)
                self.assertIsNotNone(ctrl_on.tools.get('gui_ocr'))
                if sys.platform == 'win32':
                    self.assertIsNotNone(ctrl_on.tools.get('gui_capture_window'))
                else:
                    self.assertIsNone(ctrl_on.tools.get('gui_capture_window'))

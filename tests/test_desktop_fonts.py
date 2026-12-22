"""Tests for downloadable optimized font catalog, caching, and DesktopBridge endpoints."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from nova.desktop import DesktopBridge
from nova.fonts import (
    FONT_CATALOG,
    download_font,
    get_font_css,
    list_catalog,
    remove_font,
)
from nova.store.sqlite import Store


class FontManagerTests(unittest.TestCase):
    def test_catalog_contains_curated_categories_and_bundled_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = list_catalog(Path(tmp) / 'fonts')
            ids = {f['id']: f for f in data['fonts']}
            for expected in (
                'instrument-sans',
                'plus-jakarta-sans',
                'geist',
                'system-cjk',
                'noto-sans-sc',
                'noto-serif-sc',
                'misans-vf',
                'chiron-goround-tc',
                'lxgw-wenkai-screen',
                'newsreader',
                'jetbrains-mono',
                'geist-mono',
                'fira-code',
            ):
                self.assertIn(expected, ids)
            self.assertEqual(ids['instrument-sans']['status'], 'bundled')
            self.assertEqual(ids['plus-jakarta-sans']['status'], 'bundled')
            self.assertEqual(ids['dm-sans']['status'], 'available')
            self.assertEqual(ids['noto-serif-sc']['family'], 'Noto Serif SC Variable')
            self.assertEqual(data['cache_bytes'], 0)
            self.assertGreaterEqual(len(FONT_CATALOG), 16)

    def test_download_minified_variable_css_injects_weight_range_and_resolves_subdir(self):
        fake_css = (
            '@font-face{font-family:"MiSans";src:url("MiSans.1.woff2")format("woff2");'
            'font-display:swap;unicode-range:U+4E00-4E10;}'
        ).encode('utf-8')
        fake_woff2 = b'wOF2' + b'\x00' * 32
        fetched_urls: list[str] = []

        def fake_fetch(urls, **kwargs):
            fetched_urls.extend(urls)
            if any(u.endswith('.css') for u in urls):
                return fake_css
            if any(u.endswith('/lib/MiSans.1.woff2') for u in urls):
                return fake_woff2
            raise AssertionError(f'Unexpected URLs: {urls}')

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'fonts'
            with patch('nova.fonts._fetch_bytes', side_effect=fake_fetch):
                res = download_font(root, 'misans-vf')
            self.assertEqual(res['files'], 1)
            css = get_font_css(root, 'misans-vf', inline=False)['css']
            self.assertIn('font-weight: 100 900;', css)
            self.assertIn('http://nova-font.localhost/misans-vf/MiSans.1.woff2', css)

    def test_download_rewrites_woff2_only_validates_magic_and_serves_scheme_or_inline(self):
        fake_css = (
            "/* sample */\n"
            "@font-face {\n"
            "  font-family: 'DM Sans Variable';\n"
            "  font-style: normal;\n"
            "  font-weight: 100 1000;\n"
            "  src: url(./files/sample-latin.woff2) format('woff2-variations'), url(./files/sample-latin.woff) format('woff');\n"
            "  unicode-range: U+0000-00FF;\n"
            "}\n"
        ).encode('utf-8')
        fake_woff2 = b'wOF2' + b'\x00' * 32

        def fake_fetch(urls, **kwargs):
            if any(u.endswith('.css') for u in urls):
                return fake_css
            if any(u.endswith('sample-latin.woff2') for u in urls):
                return fake_woff2
            raise AssertionError(f'Unexpected URLs: {urls}')

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'fonts'
            with patch('nova.fonts._fetch_bytes', side_effect=fake_fetch):
                res = download_font(root, 'dm-sans')
            self.assertEqual(res['id'], 'dm-sans')
            self.assertEqual(res['files'], 1)
            self.assertTrue((root / 'dm-sans' / 'sample-latin.woff2').is_file())
            self.assertEqual(list_catalog(root)['cache_bytes'], res['bytes'])

            scheme_css = get_font_css(root, 'dm-sans', inline=False)
            self.assertTrue(scheme_css['cached'])
            self.assertIn('http://nova-font.localhost/dm-sans/sample-latin.woff2', scheme_css['css'])
            self.assertNotIn('.woff)', scheme_css['css'])

            inline_css = get_font_css(root, 'dm-sans', inline=True)
            self.assertIn('data:font/woff2;base64,', inline_css['css'])

            removed = remove_font(root, 'dm-sans')
            self.assertTrue(removed['removed'])
            self.assertEqual(removed['catalog']['cache_bytes'], 0)

    def test_rejects_bad_woff2_header_and_unknown_font(self):
        fake_css = b"@font-face { font-family: 'X'; src: url(./files/bad.woff2) format('woff2'); }"

        def fake_fetch(urls, **kwargs):
            return fake_css if any(u.endswith('.css') for u in urls) else b'HTML_NOT_WOFF2_DATA'

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'fonts'
            with self.assertRaises(ValueError):
                download_font(root, '../escape')
            with patch('nova.fonts._fetch_bytes', side_effect=fake_fetch):
                with self.assertRaises(ValueError):
                    download_font(root, 'dm-sans')
            self.assertFalse((root / 'dm-sans').exists())


class FontBridgeTests(unittest.IsolatedAsyncioTestCase):
    async def test_desktop_bridge_font_ops(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / 'data'
            home = data_dir / 'state'
            home.mkdir(parents=True)
            args = SimpleNamespace(home=home, data_dir=data_dir, config_dir=data_dir / 'config')
            store = Store(home / 'state.db')
            bridge = DesktopBridge(store, args, demo=True)
            try:
                catalog = await bridge.handle({'op': 'font_catalog'})
                self.assertIn('fonts', catalog)
                css_res = await bridge.handle({'op': 'font_css', 'id': 'dm-sans'})
                self.assertFalse(css_res['cached'])
            finally:
                await bridge.close()
                store.db.close()

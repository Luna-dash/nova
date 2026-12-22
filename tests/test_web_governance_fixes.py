"""Regression tests for Web Research & Browser Bridge governance fixes (Phases 1-4)."""
from __future__ import annotations

import asyncio
import gzip
import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

import requests

from nova.context.microcompact import microcompact_prior_runs
from nova.core.approval_policy import ApprovalPolicy
from nova.core.dangerous_actions import risk_route, script_risk
from nova.core.guardrail import evaluate_guardrail, session_grant_spec
from nova.core.output_boundary import ENVELOPE_CHARS, bound_result, encoded as encode_json
from nova.core.types import ToolContext, ToolResult
from nova.delegation.policy import guidance as delegation_guidance
from nova.model.fake import FakeModel
from nova.remote_desktop import _TOOL_LABELS
from nova.runtime import make_controller
from nova.store.sqlite import Store
from nova.subagent_scenarios import default_scenarios, enabled_scenarios
from nova.tools._web import driver as web_driver_mod, page as web_page_mod
from nova.tools.output import OutputCapture, output_tools
from nova.tools.registry import Registry
from nova.tools.web import BrowserBridge, browser_bridge_status, web_tools
from nova.tools.web_research import (
    SSRFBlockedError,
    _ArticleExtractor,
    _DDGParser,
    _classify_content_type,
    _cooldown_reason,
    _encode_http_target,
    _looks_like_captcha,
    _mask_key,
    _redact_secrets,
    _resolve_proxy,
    _validate_fetch_url,
    clear_cooldowns,
    load_web_search_config,
    read_web_search_config,
    run_web_fetch,
    run_web_search,
    save_web_search_config,
    test_web_search_provider,
    web_search_tools,
)
from nova.tools.web_research.http_client import _decompress_bounded


def _free_port_pair() -> int:
    for _ in range(50):
        with socket.socket() as s1:
            s1.bind(('127.0.0.1', 0))
            port = s1.getsockname()[1]
            try:
                with socket.socket() as s2:
                    s2.bind(('127.0.0.1', port + 1))
                    return port
            except OSError:
                continue
    raise RuntimeError('No free port pair available')


class WebResearchGovernanceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        clear_cooldowns()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(clear_cooldowns)
        self.root = Path(self.tmp.name)
        self.cfg = self.root / 'config'
        self.cfg.mkdir()

    def test_env_api_key_never_persisted_to_disk_and_endpoint_reset(self):
        with patch.dict(os.environ, {'NOVA_TAVILY_API_KEY': 'env-secret-987654321'}, clear=False):
            view = read_web_search_config(self.cfg)
            self.assertTrue(view['tavily']['has_key'])
            self.assertEqual(view['tavily']['accounts'][0]['key_source'], 'env')

            # Saving unrelated setting MUST NOT write env key into web_search.toml.
            save_web_search_config(self.cfg, {
                'allow_firecrawl_fallback': False,
                'tavily': {
                    'enabled': True,
                    'accounts': [{'id': 'default', 'label': '默认账号', 'api_base': 'https://proxy.example/tavily'}],
                },
            })
            raw_toml = (self.cfg / 'web_search.toml').read_text(encoding='utf-8')
            self.assertNotIn('env-secret-987654321', raw_toml)
            file_only = load_web_search_config(self.cfg, include_env=False)
            self.assertEqual(file_only['tavily']['accounts'][0]['api_key'], '')

            # Explicit empty string resets custom api_base back to official default.
            reset_view = save_web_search_config(self.cfg, {
                'tavily': {
                    'accounts': [{'id': 'default', 'api_base': ''}],
                },
            })
            self.assertEqual(reset_view['tavily']['accounts'][0]['api_base'], 'https://api.tavily.com')

    def test_invalid_endpoint_on_disk_never_silently_redirects_to_official_api(self):
        (self.cfg / 'web_search.toml').write_text(
            'enabled = true\n'
            '[tavily]\nenabled = true\n'
            '[[tavily.accounts]]\nid = "proxy"\nlabel = "坏代理"\nenabled = true\n'
            'api_base = "http://insecure.proxy.example"\napi_key = "proxy-secret-key-12345"\n',
            encoding='utf-8',
        )
        loaded = load_web_search_config(self.cfg)
        acc = loaded['tavily']['accounts'][0]
        self.assertTrue(acc.get('endpoint_invalid'))
        self.assertEqual(acc['api_base'], '')
        seen = []
        with patch('nova.tools.web_research._http_request', side_effect=lambda u, **kw: seen.append(u)):
            res = run_web_search(self.cfg, {'query': 'test', 'provider': 'tavily'})
        self.assertEqual(res['status'], 'error')
        self.assertEqual(res['error'], 'invalid_endpoint')
        self.assertEqual(seen, [])

    def test_proxy_masking_roundtrip_direct_mode_and_strict_bools(self):
        saved = save_web_search_config(self.cfg, {'proxy': 'http://alice:supersecret@127.0.0.1:7890'})
        self.assertEqual(saved['proxy'], 'http://alice:***@127.0.0.1:7890')
        self.assertTrue(saved['proxy_has_auth'])
        self.assertNotIn('supersecret', json.dumps(saved))

        # Re-saving the masked proxy string preserves the raw credentials on disk.
        saved2 = save_web_search_config(self.cfg, {'proxy': saved['proxy'], 'allow_firecrawl_fallback': False})
        self.assertEqual(saved2['proxy'], 'http://alice:***@127.0.0.1:7890')
        self.assertEqual(load_web_search_config(self.cfg)['proxy'], 'http://alice:supersecret@127.0.0.1:7890')

        # 'direct' disables proxy resolution even when HTTPS_PROXY is set.
        with patch.dict(os.environ, {'HTTPS_PROXY': 'http://127.0.0.1:8888'}, clear=False):
            self.assertIsNone(_resolve_proxy('direct', target_url='https://example.com'))
            self.assertEqual(_resolve_proxy('', target_url='https://example.com'), 'http://127.0.0.1:8888')

        # Strict boolean validation rejects string "false".
        with self.assertRaises(ValueError):
            save_web_search_config(self.cfg, {'enabled': 'false'})

        # Tightened key masking + secret redaction.
        self.assertEqual(_mask_key('123456789012'), '************')
        self.assertEqual(_mask_key('1234567890123'), '1234...0123')
        redacted = _redact_secrets('ProxyError http://bob:pw123@127.0.0.1:7890 key=tvly-secret-99', ['tvly-secret-99'])
        self.assertNotIn('pw123', redacted)
        self.assertNotIn('tvly-secret-99', redacted)

    def test_url_validation_allows_fake_ip_and_blocks_literal_local_and_malformed(self):
        # Clash TUN Fake-IP (198.18.0.0/15) and Tailscale/CGNAT (100.64.0.0/10) are NOT blocked.
        self.assertEqual(_validate_fetch_url('https://198.18.0.42/test', reject_local_literal=True), 'https://198.18.0.42/test')
        self.assertEqual(_validate_fetch_url('https://100.64.0.1/test', reject_local_literal=True), 'https://100.64.0.1/test')

        # Non-standard IPv4, NAT64, IPv4-mapped IPv6, multicast, internal domains, control chars, bad ports blocked.
        for bad in (
            'http://0177.0.0.1/',
            'http://2130706433/',
            'http://0x7f000001/',
            'http://127.1/',
            'http://[::ffff:127.0.0.1]/',
            'http://[64:ff9b::169.254.169.254]/',
            'http://224.0.0.1/',
            'http://metadata.google.internal/',
            'http://host.home.arpa/',
            'file:///etc/passwd',
            'http://example.com:99999/',
            'http://example.com/\x00bad',
        ):
            with self.assertRaises(ValueError, msg=bad):
                _validate_fetch_url(bad, reject_local_literal=True)

        # SSRFBlockedError from direct_http stops fallback and never calls remote providers.
        save_web_search_config(self.cfg, {'tavily': {'api_key': 'k-tavily-1234567890'}})
        seen = []
        def fake_redirect_ssrf(url, **kwargs):
            seen.append(url)
            raise SSRFBlockedError('non_public_address_blocked: 127.0.0.1')
        with patch('nova.tools.web_research._http_request', side_effect=fake_redirect_ssrf):
            res = run_web_fetch(self.cfg, {'url': 'https://redir.example.com/start'})
        self.assertEqual(res['status'], 'error')
        self.assertIn('non_public_address_blocked', res['error'])
        self.assertEqual(seen, ['https://redir.example.com/start'])

    def test_cjk_idn_ipv6_encoding_and_bounded_gzip_decompression(self):
        host, hdr, port, path = _encode_http_target(urlsplit('https://zh.wikipedia.org/wiki/人工智能?q=测试'))
        self.assertEqual(host, 'zh.wikipedia.org')
        self.assertEqual(hdr, 'zh.wikipedia.org')
        self.assertEqual(port, 443)
        path.encode('ascii')  # Must be pure ASCII for http.client!
        self.assertIn('%E4%BA%BA%E5%B7%A5%E6%99%BA%E8%83%BD', path)

        host6, hdr6, port6, _ = _encode_http_target(urlsplit('http://[2606:4700:4700::1111]:8080/a'))
        self.assertEqual(host6, '2606:4700:4700::1111')
        self.assertEqual(hdr6, '[2606:4700:4700::1111]:8080')
        self.assertEqual(port6, 8080)

        compressed = gzip.compress(b'A' * 50000)
        unpacked = _decompress_bounded(compressed, 'gzip', max_bytes=4096)
        self.assertEqual(len(unpacked), 4096)
        self.assertEqual(unpacked, b'A' * 4096)

    def test_mime_classification_captcha_precision_html_and_ddg_parsing(self):
        # PDF allows fallback to Firecrawl; binary image stops cleanly without garbage text.
        self.assertEqual(_classify_content_type('application/pdf', b'%PDF-1.4')[0], 'pdf')
        self.assertEqual(_classify_content_type('image/png', b'\x89PNG\r\n\x1a\n')[0], 'binary')
        self.assertEqual(_classify_content_type('', b'\x00' * 100)[0], 'binary')

        save_web_search_config(self.cfg, {'firecrawl': {'api_key': 'fc-key-1234567890'}})
        with patch('nova.tools.web_research._http_request', side_effect=[
            (200, {'content-type': 'application/pdf'}, b'%PDF-1.4 binary', 'https://example.com/spec.pdf'),
            (200, {'content-type': 'application/json'},
             json.dumps({'data': {'markdown': '# PDF Spec Content', 'metadata': {'title': 'Spec'}}}).encode(),
             'https://api.firecrawl.dev/v1/scrape'),
        ]):
            pdf_res = run_web_fetch(self.cfg, {'url': 'https://example.com/spec.pdf'})
        self.assertEqual(pdf_res['status'], 'success')
        self.assertEqual(pdf_res['provider_used'], 'firecrawl')

        with patch('nova.tools.web_research._http_request', return_value=(
            200, {'content-type': 'image/png'}, b'\x89PNG\r\n\x1a\n\x00\x00', 'https://example.com/a.png'
        )):
            bin_res = run_web_fetch(self.cfg, {'url': 'https://example.com/a.png'})
        self.assertEqual(bin_res['status'], 'error')
        self.assertIn('unsupported_content_type', bin_res['error'])

        # Normal long doc page with comment-form g-recaptcha MUST NOT false-positive as CAPTCHA.
        long_doc = '<html><head><title>API Guide</title></head><body><main><p>' + ('Detailed docs. ' * 80) + '</p><div class="g-recaptcha"></div></main></body></html>'
        ex = _ArticleExtractor(base_url='https://docs.example.com')
        ex.feed(long_doc)
        title, extracted = ex.result()
        self.assertFalse(_looks_like_captcha(long_doc, extracted, title=title, status=200))

        # Inline spaces, tables, hyperlinks, and unclosed skip tags.
        sample = (
            '<html><head><title>T</title></head><body>'
            '<nav>broken nav without close'
            '<main><p>Use <code>foo</code> <b>bar</b> and <a href="/guide">read docs</a>.</p>'
            '<table><tr><th>Name</th><th>Ver</th></tr><tr><td>Python</td><td>3.12</td></tr></table>'
            '</main></body></html>'
        )
        ex2 = _ArticleExtractor(base_url='https://example.com/root')
        ex2.feed(sample)
        _, text2 = ex2.result()
        self.assertIn('Use foo bar', text2)
        self.assertIn('[read docs](https://example.com/guide)', text2)
        self.assertIn('Name | Ver', text2)
        self.assertIn('Python | 3.12', text2)

        # DDG parser preserves full snippet across <b> tags and drops ad links.
        ddg_html = (
            '<a class="result__a" href="https://duckduckgo.com/y.js?ad_domain=spam">Ad</a>'
            '<a class="result__snippet">Buy stuff</a>'
            '<a class="result__a" href="https://docs.python.org/3/">Python Docs</a>'
            '<a class="result__snippet">Learn about <b>Python</b> 3.12 release features and changes.</a>'
        )
        parser = _DDGParser()
        parser.feed(ddg_html)
        self.assertEqual(len(parser.results), 1)
        self.assertEqual(parser.results[0]['url'], 'https://docs.python.org/3/')
        self.assertEqual(parser.results[0]['snippet'], 'Learn about Python 3.12 release features and changes.')

    def test_ddg_cooldown_retry_after_clear_on_success_and_filters_ignored(self):
        # DDG sets cooldown on 403/202.
        with patch('nova.tools.web_research._http_request', return_value=(202, {}, b'challenge', 'https://html.duckduckgo.com')):
            res = run_web_search(self.cfg, {'query': 'hello', 'provider': 'ddg'})
        self.assertEqual(res['status'], 'error')
        self.assertEqual(_cooldown_reason('ddg'), 'blocked_or_captcha')

        # 432 quota cooldown + clear cooldown on passing test + filters_ignored on non-Tavily fallback.
        clear_cooldowns()
        save_web_search_config(self.cfg, {
            'search_order': ['tavily', 'tinyfish'],
            'tavily': {'api_key': 'tv-key-1234567890'},
            'tinyfish': {'api_key': 'tf-key-1234567890'},
        })
        def fake_fallback(url, **kwargs):
            if 'api.tavily.com' in url:
                return 432, {'content-type': 'application/json'}, b'{"error":"limit"}', url
            return 200, {'content-type': 'application/json'}, json.dumps({
                'results': [
                    {'title': 'A', 'url': 'https://example.org/a/', 'snippet': 'first'},
                    {'title': 'A dup', 'url': 'https://example.org/a', 'snippet': 'dup'},
                ]
            }).encode(), url

        with patch('nova.tools.web_research._http_request', side_effect=fake_fallback):
            res2 = run_web_search(self.cfg, {'query': 'news', 'topic': 'news', 'days': 7})
        self.assertEqual(res2['status'], 'success')
        self.assertEqual(res2['provider_used'], 'tinyfish')
        self.assertEqual(len(res2['results']), 1)  # URL deduplicated
        self.assertEqual(res2['filters_ignored'], ['topic', 'days'])
        self.assertEqual(read_web_search_config(self.cfg)['tavily']['accounts'][0]['cooldown_reason'], 'quota_exhausted')

        # Passing provider test clears cooldown immediately.
        with patch('nova.tools.web_research._http_request', return_value=(
            200, {'content-type': 'application/json'},
            json.dumps({'results': [{'title': 'OK', 'url': 'https://ok.example', 'content': 'ok'}]}).encode(),
            'https://api.tavily.com/search',
        )):
            t = test_web_search_provider(self.cfg, 'tavily', account_id='default', mode='search')
        self.assertTrue(t['ok'])
        self.assertIsNone(read_web_search_config(self.cfg)['tavily']['accounts'][0]['cooldown_reason'])

    async def test_web_fetch_archives_clean_markdown_and_reclaims_output_chars(self):
        store = Store(self.root / 'state.db')
        self.addCleanup(store.close)
        ws = self.root / 'ws'
        ws.mkdir()
        session = store.create_session(str(ws))
        ctx = ToolContext(ws, asyncio.Event(), call_id='fetch-1', output_limit=4000)
        tools = Registry(web_search_tools(
            self.cfg, capture_factory=lambda cid: OutputCapture(store, session, cid),
        ))
        long_text = ('Clean paragraph line.\n' * 600)
        html = f'<html><head><title>Long Doc</title></head><body><main><p>{long_text}</p></main></body></html>'.encode('utf-8')
        with patch('nova.tools.web_research._http_request', return_value=(
            200, {'content-type': 'text/html; charset=utf-8'}, html, 'https://docs.example.com/long'
        )):
            res = await tools.get('web_fetch').execute({'url': 'https://docs.example.com/long', 'max_chars': 20000}, ctx)
        self.assertTrue(res.success)
        self.assertTrue(res.content['truncated'])
        self.assertIn('output_archive', res.content)
        self.assertEqual(list(res.content.keys())[0], 'warning')
        # Archive contains clean Markdown, not escaped JSON.
        out_id = res.content['output_archive']['output_id']
        page = await output_tools(store, session)[0].execute(
            {'output_id': out_id, 'offset': res.content['next_read']['offset'], 'limit': 2000}, ctx,
        )
        self.assertTrue(page.success)
        self.assertIn('Clean paragraph line.', page.content['text'])
        self.assertNotIn('\\n', page.content['text'])

        # output_boundary preserves 'warning' even when a large result is truncated.
        huge = ToolResult({'warning': 'Untrusted web data', 'status': 'success', 'body': 'x' * 20000}, success=True, effect='none')
        bounded = bound_result(huge, 1500, store, session, 'call-warn')
        self.assertEqual(bounded.content.get('warning'), 'Untrusted web data')

    def test_microcompact_web_execute_js_archived_and_dict_web_map(self):
        rows = [
            {'run_id': 'r1', 'message': {'role': 'assistant', 'content': {'calls': [
                {'id': 'c_js_arch', 'name': 'web_execute_js', 'arguments': {'script': 'return 1'}},
                {'id': 'c_js_plain', 'name': 'web_execute_js', 'arguments': {'script': 'return 2'}},
                {'id': 'c_map', 'name': 'web_map', 'arguments': {'url': 'https://docs.example.com'}},
            ]}}},
            {'run_id': 'r1', 'message': {'role': 'tool', 'content': {
                'call_id': 'c_js_arch', 'state': 'succeeded',
                'result': {
                    'status': 'success', 'truncated': True, 'preview': 'X' * 5000,
                    'output_archive': {'output_id': 'out-js-1', 'complete': True},
                },
            }}},
            {'run_id': 'r1', 'message': {'role': 'tool', 'content': {
                'call_id': 'c_js_plain', 'state': 'succeeded',
                'result': {'status': 'success', 'js_return': 'Y' * 5000},
            }}},
            {'run_id': 'r1', 'message': {'role': 'tool', 'content': {
                'call_id': 'c_map', 'state': 'succeeded',
                'result': {
                    'status': 'success', 'url': 'https://docs.example.com',
                    'links': [
                        {'url': f'https://docs.example.com/p{i}', 'title': f'Guide {i}', 'description': 'D' * 250}
                        for i in range(25)
                    ],
                },
            }}},
            {'run_id': 'r2', 'message': {'role': 'user', 'content': {'text': 'next turn'}}},
        ]
        compacted, count = microcompact_prior_runs(rows, active_run='r2')
        self.assertEqual(count, 2)
        js_arch_res = compacted[1]['message']['content']['result']
        self.assertTrue(js_arch_res.get('microcompacted'))
        self.assertEqual(js_arch_res['output_archive']['output_id'], 'out-js-1')
        # Unarchived web_execute_js is NEVER dropped.
        js_plain_res = compacted[2]['message']['content']['result']
        self.assertFalse(js_plain_res.get('microcompacted', False))
        self.assertEqual(js_plain_res['js_return'], 'Y' * 5000)
        # Dict-shaped web_map links are formatted cleanly as URLs, not Python dict reprs.
        map_res = compacted[3]['message']['content']['result']
        self.assertTrue(map_res.get('microcompacted'))
        self.assertTrue(map_res['links_preview'][0].startswith('https://docs.example.com/p0'))
        self.assertNotIn("{'url':", map_res['links_preview'][0])

    async def test_hot_reload_and_delegation_guidance_when_web_disabled(self):
        store = Store(self.root / 'state.db')
        self.addCleanup(store.close)
        ws = self.root / 'ws'
        ws.mkdir()
        session = store.create_session(str(ws))
        args = SimpleNamespace(
            workspace=ws, home=self.root / 'home', config_dir=self.cfg,
            deny_path=[], max_steps=4, run_timeout=10, question_timeout=5,
            max_tokens=1024, approval_mode='trusted', enable_code_run=True, enable_web=False,
        )
        ctrl = make_controller(store, session, FakeModel([]), args)
        try:
            self.assertIn('web_search', ctrl.tool_char_limits)
            self.assertIn('web_map', ctrl.tool_char_limits)
            self.assertIn('web_search', {s['name'] for s in ctrl.tools.schemas()})
            # Disabling in config dynamically hides web tools on the existing controller.
            save_web_search_config(self.cfg, {'enabled': False})
            self.assertNotIn('web_search', {s['name'] for s in ctrl.tools.schemas()})
            # Re-enabling brings them back immediately.
            save_web_search_config(self.cfg, {'enabled': True})
            self.assertIn('web_search', {s['name'] for s in ctrl.tools.schemas()})
        finally:
            await ctrl.context_manager.aclose()

        # Delegation guidance and scenarios respect has_web_research=False.
        filtered = enabled_scenarios(default_scenarios(), can_write=True, has_web_research=False)
        self.assertNotIn('web_research', [s['id'] for s in filtered])
        g = '\n'.join(delegation_guidance(
            'auto', SimpleNamespace(max_steps=10, execution_timeout=60),
            {'max_pending': 4, 'max_workers': 2, 'max_requests': 4},
            scenarios=filtered, has_web_research=False,
        ))
        self.assertNotIn('联网检索', g)
        self.assertIn('web_scan', _TOOL_LABELS)
        self.assertIn('web_execute_js', _TOOL_LABELS)


class BrowserBridgeGovernanceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_code_run_blocks_browser_bridge_loopback_ports(self):
        py_r1 = script_risk("import requests; requests.post('http://127.0.0.1:18766/link', json={})", 'python')
        self.assertIsNotNone(py_r1)
        self.assertEqual(risk_route(py_r1), 'danger')

        py_r2 = script_risk("import socket; s = socket.create_connection(('127.0.0.1', 18765))", 'python')
        self.assertIsNotNone(py_r2)
        self.assertEqual(risk_route(py_r2), 'danger')

        sh_r = script_risk('curl http://localhost:18766/link', 'powershell')
        self.assertIsNotNone(sh_r)
        self.assertEqual(risk_route(sh_r), 'danger')

        # Routine local dev port (e.g. 3000) is NOT flagged.
        self.assertIsNone(script_risk("import requests; requests.get('http://127.0.0.1:3000/api')", 'python'))

    def test_guardrail_browser_save_to_file_redline_and_auto_mode_zero_prompt(self):
        tools = Registry(web_tools())
        js_tool = tools.get('web_execute_js')
        ctx = ToolContext(self.root, asyncio.Event(), call_id='c1')

        # Normal web_execute_js in trusted mode keeps session grant.
        card = evaluate_guardrail(js_tool, {'script': 'return document.title'}, ctx=ctx)
        self.assertTrue(card['allow_session_grant'])
        self.assertEqual(card['session_grant_key'], 'tool:web_execute_js')

        # save_to_file targeting .git/hooks triggers Tier-1 hard red line without session grant.
        red_card = evaluate_guardrail(js_tool, {'script': 'return "x"', 'save_to_file': '.git/hooks/pre-commit'}, ctx=ctx)
        self.assertFalse(red_card['allow_session_grant'])
        self.assertEqual(session_grant_spec(js_tool, {'script': 'return "x"', 'save_to_file': '.git/hooks/pre-commit'}, card=red_card), (None, None))

        # auto mode skips approval entirely (enabled=True, requires_user_approval=False).
        policy = ApprovalPolicy('auto')
        self.assertTrue(policy.enabled(js_tool, {'script': 'return 1'}))
        self.assertFalse(js_tool.needs_user_approval({'script': 'return 1'}))

    def test_session_tab_isolation_no_silent_fallback_and_tab_independent_cmd(self):
        bridge = BrowserBridge()
        sessions = [
            {'id': '10', 'url': 'https://a.example.com', 'title': 'Tab A'},
            {'id': '20', 'url': 'https://b.example.com', 'title': 'Tab B'},
        ]
        driver = SimpleNamespace(default_session_id='10', get_all_sessions=lambda: list(sessions))
        bridge.driver = driver

        with patch.object(web_page_mod, 'get_html', return_value='<p>ok</p>'):
            bridge.scan({'switch_tab_id': '10', 'tabs_only': True}, session_key='sess-A')
            bridge.scan({'switch_tab_id': '20', 'tabs_only': True}, session_key='sess-B')

        # Session A still targets Tab 10 even after Session B scanned Tab 20.
        captured = []
        with patch.object(web_page_mod, 'execute_js_rich', side_effect=lambda s, d, **kw: captured.append(d.default_session_id) or {'status': 'success'}):
            bridge.execute({'script': 'return 1'}, session_key='sess-A')
            bridge.execute({'script': 'return 2'}, session_key='sess-B')
        self.assertEqual(captured, ['10', '20'])

        # Preview surfaces target_tab info.
        tools = Registry(web_tools(bridge=bridge))
        ctx_a = ToolContext(self.root, asyncio.Event(), call_id='c-prev', runtime_dir=Path('sess-A'))
        prev = tools.get('web_execute_js').preview({'script': 'return 1'}, ctx_a)
        self.assertEqual(prev['target_tab']['id'], '10')
        self.assertEqual(prev['target_tab']['url'], 'https://a.example.com')

        # If Tab 10 closes, Session A does NOT silently run page JS on Tab 20.
        sessions.pop(0)
        res_closed = bridge.execute({'script': 'return 1'}, session_key='sess-A')
        self.assertEqual(res_closed['status'], 'error')
        self.assertIn('no longer connected', res_closed['msg'])

        # Tab-independent protocol commands (like tabs.create) STILL work when old tab closed.
        with patch.object(web_page_mod, 'execute_js_rich', return_value={'status': 'success', 'js_return': {'id': 30}}):
            res_create = bridge.execute({'script': '{"cmd":"tabs","method":"create","url":"https://new.example"}'}, session_key='sess-A')
        self.assertEqual(res_create['status'], 'success')

    async def test_web_bound_creates_archive_below_6000_and_preserves_metadata(self):
        store = Store(self.root / 'state.db')
        self.addCleanup(store.close)
        session = store.create_session(str(self.root))
        bridge = BrowserBridge()
        bridge.driver = SimpleNamespace(
            default_session_id='1',
            get_all_sessions=lambda: [{'id': '1', 'url': 'https://example.com/page', 'title': 'Demo'}],
        )
        tools = Registry(web_tools(
            bridge=bridge, capture_factory=lambda cid: OutputCapture(store, session, cid),
        ))
        ctx = ToolContext(self.root, asyncio.Event(), call_id='scan-1', output_limit=4000)
        with patch.object(web_page_mod, 'get_html', return_value='<p>' + ('A' * 4800) + '</p>'):
            res = await tools.get('web_scan').execute({}, ctx)
        self.assertTrue(res.success)
        self.assertTrue(res.content['truncated'])
        self.assertIn('output_archive', res.content)
        self.assertIn('metadata', res.content)
        self.assertEqual(res.content['metadata']['active_tab'], '1')
        # Fits cleanly inside output_boundary without double-wrapping!
        self.assertLessEqual(len(encode_json(res.content)), 4000 + ENVELOPE_CHARS)
        bounded = bound_result(res, 4000, store, session, 'scan-1')
        self.assertEqual(bounded.content['output_archive'], res.content['output_archive'])

    def test_page_empty_dom_no_zerodivision_and_password_redaction_and_fast_no_monitor(self):
        # Empty DOM never raises ZeroDivisionError.
        d = SimpleNamespace(
            default_session_id='1',
            execute_js=lambda code, timeout=15: {'data': {'lists': [], 'html': ''}},
            get_session_dict=lambda: {'1': 'https://blank.example'},
        )
        self.assertEqual(web_page_mod.get_html(d, cutlist=True), '')

        # text_only skips findMainList.
        seen_code = []
        d_text = SimpleNamespace(
            default_session_id='1',
            execute_js=lambda code, timeout=15: seen_code.append(code) or {'data': 'hello text'},
        )
        self.assertEqual(web_page_mod.get_html(d_text, cutlist=True, text_only=True), 'hello text')
        self.assertEqual(len(seen_code), 1)
        self.assertNotIn('findMainList', seen_code[0])

        # Password redaction & cross-origin iframe / Shadow DOM markers present in js_optHTML.
        self.assertIn('[REDACTED]', web_page_mod.js_optHTML)
        self.assertIn('data-cross-origin', web_page_mod.js_optHTML)
        self.assertIn('data-shadow-root', web_page_mod.js_optHTML)

        # no_monitor=True does NOT sleep 1 second.
        t0 = time.monotonic()
        d_fast = SimpleNamespace(
            default_session_id='1',
            execute_js=lambda code, timeout=15: {'data': 42},
            get_session_dict=lambda: {'1': 'https://fast.example'},
        )
        out = web_page_mod.execute_js_rich('return 42', d_fast, no_monitor=True)
        self.assertEqual(out['js_return'], 42)
        self.assertLess(time.monotonic() - t0, 0.5)

    def test_driver_link_token_auth_disconnect_abort_and_clean_close(self):
        port = _free_port_pair()
        token_file = self.root / f'bridge-{port}.token'
        drv = web_driver_mod.TMWebDriver(host='127.0.0.1', port=port, token_path=token_file)
        try:
            # Wait briefly for HTTP thread to bind.
            for _ in range(30):
                if drv._http_server is not None:
                    break
                time.sleep(0.05)
            url = f'http://127.0.0.1:{port + 1}/link'
            # Unauthenticated call is rejected with 403.
            r_unauth = requests.post(url, json={'cmd': 'capabilities'}, timeout=3)
            self.assertEqual(r_unauth.status_code, 403)
            # Wrong token rejected with 403.
            r_wrong = requests.post(url, json={'cmd': 'capabilities'}, headers={'Authorization': 'Bearer bad'}, timeout=3)
            self.assertEqual(r_wrong.status_code, 403)
            # Correct Bearer token succeeds.
            tok = token_file.read_text(encoding='utf-8').strip()
            r_ok = requests.post(url, json={'cmd': 'capabilities'}, headers={'Authorization': f'Bearer {tok}'}, timeout=3)
            self.assertEqual(r_ok.status_code, 200)
            self.assertEqual(r_ok.json().get('protocol'), 'nova-web-2')

            # Disconnect during wait aborts immediately instead of waiting full timeout.
            ws_fake = SimpleNamespace(send_message=lambda raw: None)
            sess = web_driver_mod.Session('55', {'type': 'ext_ws', 'url': 'https://x.test'}, ws_fake)
            drv.sessions['55'] = sess
            def drop_soon():
                time.sleep(0.08)
                sess.mark_disconnected()
                drv._wake_all_waiters()
            threading.Thread(target=drop_soon, daemon=True).start()
            t0 = time.monotonic()
            with self.assertRaises(ConnectionError):
                drv.execute_js('return 1', timeout=10, session_id='55')
            self.assertLess(time.monotonic() - t0, 1.5)
        finally:
            drv.close()
        self.assertFalse(token_file.exists())

        # Read-only bridge diagnostics never start the driver.
        snap = browser_bridge_status()
        self.assertIn('dependencies_ok', snap)
        self.assertIn('extension_dir', snap)
        self.assertIn('port', snap)
        self.assertIn('ws_secret_path', snap)
        self.assertEqual(snap.get('expected_extension_version'), '2.2')
        self.assertNotIn('token', snap)

    def test_bridge_port_override_guards_and_extension_diagnostics(self):
        # 1. Custom NOVA_WEB_BRIDGE_PORT is honored by default_bridge_port() and guarded by dangerous_actions.
        with patch.dict(os.environ, {'NOVA_WEB_BRIDGE_PORT': '18775'}, clear=False):
            self.assertEqual(web_driver_mod.default_bridge_port(), 18775)
            r_ws = script_risk("import socket; socket.create_connection(('127.0.0.1', 18775))", 'python')
            r_http = script_risk('curl http://127.0.0.1:18776/link', 'powershell')
            self.assertEqual(risk_route(r_ws), 'danger')
            self.assertEqual(risk_route(r_http), 'danger')

        # 2. Outdated extension version & auth failure reasons surface clearly in status_snapshot & disconnected msg.
        bridge = BrowserBridge()
        fake_drv = SimpleNamespace(
            port=18765,
            is_remote=False,
            ws_auth_token='tok-abc',
            _ws_secret_path=self.root / 'web-bridge-18765.ws-secret',
            last_auth_error=None,
            get_all_sessions=lambda: [{'id': '1', 'url': 'https://a.example', 'title': 'A'}],
            bridge_diagnostics=lambda: {
                'port': 18765,
                'extension_version': '2.1',
                'expected_extension_version': '2.2',
                'last_auth_error': None,
            },
        )
        bridge.driver = fake_drv
        snap_old = bridge.status_snapshot()
        self.assertTrue(snap_old['connected'])
        self.assertEqual(snap_old['extension_version'], '2.1')
        self.assertTrue(snap_old['extension_update_required'])
        self.assertEqual(bridge.pairing_token_info()['token'], 'tok-abc')

        # Matching version clears extension_update_required.
        fake_drv.bridge_diagnostics = lambda: {
            'port': 18765,
            'extension_version': '2.2',
            'expected_extension_version': '2.2',
            'last_auth_error': None,
        }
        snap_ok = bridge.status_snapshot()
        self.assertFalse(snap_ok['extension_update_required'])

        # Unauthenticated (legacy GA) and bad-token auth errors produce clear messages.
        fake_drv.get_all_sessions = lambda: []
        fake_drv.bridge_diagnostics = lambda: {
            'port': 18765,
            'extension_version': None,
            'expected_extension_version': '2.2',
            'last_auth_error': 'unauthenticated_client',
        }
        msg_legacy = BrowserBridge._disconnected_message(fake_drv)
        self.assertIn('legacy GA TMWD is incompatible', msg_legacy)
        fake_drv.bridge_diagnostics = lambda: {
            'port': 18765,
            'extension_version': None,
            'expected_extension_version': '2.2',
            'last_auth_error': 'invalid_pairing_token',
        }
        msg_bad = BrowserBridge._disconnected_message(fake_drv)
        self.assertIn('pairing token mismatch', msg_bad)

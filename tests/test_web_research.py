"""Offline unit and integration tests for read-only web_search, web_fetch, web_map, and multi-account pools."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from nova.core.types import ModelReply, ToolCall
from nova.delegation.service import DelegationService, READ_TOOLS, WorkerProfile
from nova.model.fake import FakeModel
from nova.runtime import make_controller
from nova.store.sqlite import Store
from nova.tools.web_research import (
    WebSearchConfigConflictError,
    clear_cooldowns,
    load_web_search_config,
    read_web_search_config,
    run_web_fetch,
    run_web_map,
    run_web_search,
    save_web_search_config,
    test_web_search_provider,
)


class WebResearchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        clear_cooldowns()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(clear_cooldowns)
        self.root = Path(self.tmp.name)
        self.cfg = self.root / 'config'
        self.cfg.mkdir()

    def test_config_save_read_masks_preserves_clears_and_migrates_legacy(self):
        # Legacy single-key payload remains fully supported.
        saved = save_web_search_config(self.cfg, {
            'enabled': True,
            'search_order': ['tavily', 'tinyfish', 'firecrawl', 'ddg'],
            'fetch_order': ['direct_http', 'tavily', 'tinyfish', 'firecrawl'],
            'allow_firecrawl_fallback': False,
            'tavily': {
                'enabled': True,
                'api_base': 'https://tavily.example.com/api/tavily',
                'api_key': 'th-secret-1234567890',
                'search_depth': 'basic',
            },
            'tinyfish': {'enabled': True, 'api_key': 'tf-secret-abcdef'},
            'firecrawl': {'enabled': True, 'api_key': 'fc-secret-xyz987'},
        })
        self.assertTrue(saved['tavily']['has_key'])
        self.assertEqual(saved['tavily']['configured_count'], 1)
        self.assertNotIn('1234567890', json.dumps(saved))
        self.assertEqual(saved['tavily']['key_masked'], 'th-s...7890')
        self.assertEqual(load_web_search_config(self.cfg)['tavily']['api_key'], 'th-secret-1234567890')

        # Updating without api_key preserves existing secret; clear_key removes it.
        updated = save_web_search_config(self.cfg, {
            'tavily': {'api_base': 'https://api.tavily.com'},
            'tinyfish': {'clear_key': True},
        })
        self.assertTrue(updated['tavily']['has_key'])
        self.assertEqual(load_web_search_config(self.cfg)['tavily']['api_key'], 'th-secret-1234567890')
        self.assertFalse(updated['tinyfish']['has_key'])
        self.assertEqual(load_web_search_config(self.cfg)['tinyfish']['api_key'], '')

        # Multi-account pool preserves untouched key by id while adding a second account with its own endpoint.
        pooled = save_web_search_config(self.cfg, {
            'tavily': {
                'enabled': True,
                'accounts': [
                    {'id': 'default', 'label': '公益代理', 'api_base': 'https://tavily.example.com/api/tavily'},
                    {'id': 'official', 'label': '官方免费号', 'api_base': 'https://api.tavily.com', 'api_key': 'tvly-official-9999'},
                ],
            },
        })
        self.assertEqual(pooled['tavily']['configured_count'], 2)
        self.assertEqual(len(pooled['tavily']['accounts']), 2)
        self.assertEqual(pooled['tavily']['accounts'][0]['key_masked'], 'th-s...7890')
        self.assertEqual(pooled['tavily']['accounts'][1]['key_masked'], 'tvly...9999')
        self.assertNotIn('official-9999', json.dumps(pooled))
        raw_loaded = load_web_search_config(self.cfg)['tavily']['accounts']
        self.assertEqual(raw_loaded[0]['api_key'], 'th-secret-1234567890')
        self.assertEqual(raw_loaded[1]['api_key'], 'tvly-official-9999')

        # Legacy flat TOML written by older version loads seamlessly into accounts[0].
        (self.cfg / 'web_search.toml').write_text(
            'enabled = true\n[tavily]\nenabled = true\napi_base = "https://tavily.example/api"\napi_key = "legacy-key-1234"\n',
            encoding='utf-8',
        )
        migrated = load_web_search_config(self.cfg)
        self.assertEqual(len(migrated['tavily']['accounts']), 1)
        self.assertEqual(migrated['tavily']['accounts'][0]['api_key'], 'legacy-key-1234')
        self.assertEqual(migrated['tavily']['accounts'][0]['api_base'], 'https://tavily.example/api')

        with self.assertRaises(ValueError):
            save_web_search_config(self.cfg, {'tavily': {'api_base': 'http://insecure.example.com'}})

    def test_multi_account_pool_failover_and_per_account_cooldown(self):
        save_web_search_config(self.cfg, {
            'search_order': ['tavily', 'tinyfish', 'ddg'],
            'tavily': {
                'enabled': True,
                'accounts': [
                    {'id': 'proxy', 'label': '公益代理', 'api_base': 'https://proxy.example/api/tavily', 'api_key': 'k-proxy'},
                    {'id': 'official', 'label': '官方备胎', 'api_base': 'https://api.tavily.com', 'api_key': 'k-official'},
                ],
            },
        })
        seen = []

        def fake_http(url, *, headers=None, **kwargs):
            seen.append((url, headers.get('Authorization')))
            if 'proxy.example' in url:
                return 402, {'content-type': 'application/json'}, b'{"error":"quota exceeded"}', url
            if 'api.tavily.com/search' in url:
                return 200, {'content-type': 'application/json'}, json.dumps({
                    'results': [{'title': 'Official Hit', 'url': 'https://example.org/ok', 'content': 'verified'}],
                }).encode(), url
            raise AssertionError(f'unexpected url {url}')

        with patch('nova.tools.web_research._http_request', side_effect=fake_http):
            res = run_web_search(self.cfg, {'query': 'multi account failover', 'limit': 2})
        self.assertEqual(res['status'], 'success')
        self.assertEqual(res['provider_used'], 'tavily')
        self.assertEqual(res['account_used'], '官方备胎')
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[0], ('https://proxy.example/api/tavily/search', 'Bearer k-proxy'))
        self.assertEqual(seen[1], ('https://api.tavily.com/search', 'Bearer k-official'))

        # Cooldown badge reflects ONLY the exhausted proxy account; official remains active.
        view = read_web_search_config(self.cfg)['tavily']
        self.assertEqual(view['active_count'], 1)
        self.assertEqual(view['accounts'][0]['cooldown_reason'], 'quota_exhausted')
        self.assertIsNone(view['accounts'][1]['cooldown_reason'])

        # Second search skips cooled-down proxy account and hits official directly.
        seen.clear()
        with patch('nova.tools.web_research._http_request', side_effect=fake_http):
            res2 = run_web_search(self.cfg, {'query': 'second call'})
        self.assertEqual(res2['status'], 'success')
        self.assertEqual(res2['account_used'], '官方备胎')
        self.assertEqual(len(seen), 1)
        self.assertEqual(res2['attempts'][0]['skipped'], 'cooldown:quota_exhausted')

        # Testing a specific account_id targets ONLY that account.
        seen.clear()
        with patch('nova.tools.web_research._http_request', side_effect=fake_http):
            t_res = test_web_search_provider(self.cfg, 'tavily', account_id='official', mode='search')
        self.assertTrue(t_res['ok'])
        self.assertEqual(t_res['account_used'], '官方备胎')
        self.assertEqual(len(seen), 1)

    def test_search_auto_ladder_firecrawl_search_and_explicit_no_fallback(self):
        save_web_search_config(self.cfg, {
            'search_order': ['tinyfish', 'firecrawl', 'tavily', 'ddg'],
            'tavily': {'api_base': 'https://tavily.example.com/api/tavily', 'api_key': 'th-key'},
            'tinyfish': {'api_key': 'tf-key'},
            'firecrawl': {'api_key': 'fc-key'},
        })
        calls = []

        def fake_http(url, *, method='GET', headers=None, json_body=None, **kwargs):
            calls.append((method, url, headers, json_body))
            if 'api.search.tinyfish.ai' in url:
                return 429, {'content-type': 'application/json'}, b'{"error":"slow down"}', url
            if 'api.firecrawl.dev/v1/search' in url:
                payload = {'success': True, 'data': [{'title': 'FC Hit', 'url': 'https://example.org/fc', 'description': 'from firecrawl'}]}
                return 200, {'content-type': 'application/json'}, json.dumps(payload).encode(), url
            raise AssertionError(f'unexpected url {url}')

        with patch('nova.tools.web_research._http_request', side_effect=fake_http):
            res = run_web_search(self.cfg, {'query': 'nova search', 'limit': 3})
        self.assertEqual(res['status'], 'success')
        self.assertEqual(res['provider_used'], 'firecrawl')
        self.assertEqual(res['results'][0]['url'], 'https://example.org/fc')
        self.assertEqual(calls[0][2]['X-API-Key'], 'tf-key')
        self.assertEqual(calls[1][2]['Authorization'], 'Bearer fc-key')

        # Second call skips cooled-down tinyfish immediately without hitting network.
        calls.clear()
        with patch('nova.tools.web_research._http_request', side_effect=fake_http):
            res2 = run_web_search(self.cfg, {'query': 'nova search 2', 'limit': 2})
        self.assertEqual(res2['provider_used'], 'firecrawl')
        self.assertEqual(len(calls), 1)
        self.assertEqual(res2['attempts'][0]['skipped'], 'cooldown:rate_limited')

        # Explicit provider never silently falls back to another provider.
        clear_cooldowns()
        calls.clear()
        with patch('nova.tools.web_research._http_request', side_effect=fake_http):
            res3 = run_web_search(self.cfg, {'query': 'only tinyfish', 'provider': 'tinyfish'})
        self.assertEqual(res3['status'], 'error')
        self.assertEqual(res3['provider_used'], 'tinyfish')
        self.assertEqual(len(calls), 1)

    def test_search_structured_filters_prioritize_tavily(self):
        save_web_search_config(self.cfg, {
            'search_order': ['tinyfish', 'tavily', 'ddg'],
            'tavily': {'api_key': 'th-key'},
            'tinyfish': {'api_key': 'tf-key'},
        })
        seen = []

        def fake_http(url, **kwargs):
            seen.append(url)
            return 200, {'content-type': 'application/json'}, json.dumps(
                {'results': [{'title': 'News', 'url': 'https://news.example/1', 'content': 'body'}]}).encode(), url

        with patch('nova.tools.web_research._http_request', side_effect=fake_http):
            res = run_web_search(self.cfg, {'query': 'release', 'topic': 'news', 'days': 7})
        self.assertEqual(res['provider_used'], 'tavily')
        self.assertEqual(len(seen), 1)
        self.assertIn('/search', seen[0])

    def test_fetch_modes_fast_rendered_auto_and_ssrf_blocked(self):
        save_web_search_config(self.cfg, {
            'allow_firecrawl_fallback': True,
            'tavily': {'api_key': 'th-key'},
            'tinyfish': {'api_key': 'tf-key'},
            'firecrawl': {'api_key': 'fc-key'},
        })
        html = (
            '<html><head><title>Doc Page</title><script>var x=1;</script></head>'
            '<body><nav>menu</nav><main><h1>Overview</h1>'
            '<p>' + ('Clean readable article content. ' * 20) + '</p></main></body></html>'
        ).encode('utf-8')
        called = []

        def fake_http(url, **kwargs):
            called.append(url)
            if 'api.firecrawl.dev/v1/scrape' in url:
                return 200, {'content-type': 'application/json'}, json.dumps(
                    {'data': {'markdown': '# Rendered SPA Doc', 'metadata': {'title': 'Rendered'}}}).encode(), url
            return 200, {'content-type': 'text/html; charset=utf-8'}, html, url

        with patch('nova.tools.web_research._http_request', side_effect=fake_http):
            res = run_web_fetch(self.cfg, {'url': 'https://docs.example.com/guide'})
        self.assertEqual(res['status'], 'success')
        self.assertEqual(res['provider_used'], 'direct_http')
        self.assertEqual(res['title'], 'Doc Page')
        self.assertIn('# Overview', res['content'])
        self.assertNotIn('var x=1', res['content'])
        self.assertEqual(called, ['https://docs.example.com/guide'])

        # mode="rendered" skips direct_http and hits Firecrawl directly.
        called.clear()
        with patch('nova.tools.web_research._http_request', side_effect=fake_http):
            res_r = run_web_fetch(self.cfg, {'url': 'https://spa.example.com/docs', 'mode': 'rendered'})
        self.assertEqual(res_r['status'], 'success')
        self.assertEqual(res_r['provider_used'], 'firecrawl')
        self.assertEqual(called, ['https://api.firecrawl.dev/v1/scrape'])

        # mode="fast" never escalates past direct_http even on JS shell.
        called.clear()
        def fake_shell(url, **kwargs):
            called.append(url)
            return 200, {'content-type': 'text/html'}, b'<html><body><div id="root"></div></body></html>', url
        with patch('nova.tools.web_research._http_request', side_effect=fake_shell):
            res_f = run_web_fetch(self.cfg, {'url': 'https://spa.example.com/docs', 'mode': 'fast'})
        self.assertEqual(res_f['status'], 'error')
        self.assertEqual(res_f['error'], 'js_rendering_required')
        self.assertEqual(called, ['https://spa.example.com/docs'])

        # SSRF guard blocks loopback / private IPs before opening sockets or calling remote providers.
        for bad in ('http://127.0.0.1/admin', 'http://192.168.1.1/status', 'http://169.254.169.254/latest', 'http://localhost:8080/x'):
            res_bad = run_web_fetch(self.cfg, {'url': bad, 'provider': 'direct_http'})
            self.assertEqual(res_bad['status'], 'error')
            self.assertIn('non_public_address_blocked', res_bad['error'])
            res_bad_remote = run_web_fetch(self.cfg, {'url': bad, 'mode': 'rendered'})
            self.assertEqual(res_bad_remote['status'], 'error')
            self.assertIn('non_public_address_blocked', res_bad_remote['error'])

    def test_fetch_stops_on_401_and_captcha_falls_back_on_403_and_respects_firecrawl_toggle(self):
        save_web_search_config(self.cfg, {
            'allow_firecrawl_fallback': False,
            'tavily': {'api_key': 'th-key'},
            'tinyfish': {'api_key': 'tf-key'},
            'firecrawl': {'api_key': 'fc-key'},
        })
        seen = []

        # 401 login-required stops fallback immediately without burning remote extractors.
        def fake_401(url, **kwargs):
            seen.append(url)
            return 401, {'content-type': 'text/html'}, b'Unauthorized', url

        with patch('nova.tools.web_research._http_request', side_effect=fake_401):
            res = run_web_fetch(self.cfg, {'url': 'https://private.example.com'})
        self.assertEqual(res['status'], 'error')
        self.assertEqual(res['error'], 'http_401_login_required')
        self.assertEqual(seen, ['https://private.example.com'])

        # direct_http 403 falls back to configured extractors (still respecting allow_firecrawl_fallback=False).
        seen.clear()
        def fake_403_fallback(url, **kwargs):
            seen.append(url)
            if 'gated.example.com' in url:
                return 403, {'content-type': 'text/html'}, b'Forbidden', url
            if 'api.tavily.com/extract' in url:
                return 200, {'content-type': 'application/json'}, json.dumps(
                    {'results': [{'url': 'https://gated.example.com', 'title': 'Public Docs', 'raw_content': 'Fetched via Tavily'}]}
                ).encode(), url
            raise AssertionError(f'unexpected url: {url}')

        with patch('nova.tools.web_research._http_request', side_effect=fake_403_fallback):
            res_403 = run_web_fetch(self.cfg, {'url': 'https://gated.example.com'})
        self.assertEqual(res_403['status'], 'success')
        self.assertEqual(res_403['provider_used'], 'tavily')
        self.assertEqual(seen, ['https://gated.example.com', 'https://api.tavily.com/extract'])

        seen.clear()
        def fake_captcha(url, **kwargs):
            seen.append(url)
            return 200, {'content-type': 'text/html'}, b'<html><title>Just a moment...</title><div>Verify you are human cf-turnstile</div></html>', url
        with patch('nova.tools.web_research._http_request', side_effect=fake_captcha):
            res_cap = run_web_fetch(self.cfg, {'url': 'https://challenge.example.com'})
        self.assertEqual(res_cap['status'], 'error')
        self.assertEqual(res_cap['error'], 'captcha_or_anti_bot_gate')
        self.assertEqual(seen, ['https://challenge.example.com'])

        # When allow_firecrawl_fallback=False, auto upgrades through tavily/tinyfish without touching firecrawl.
        seen.clear()
        def fake_spa(url, **kwargs):
            seen.append(url)
            if 'spa.example.com' in url:
                return 200, {'content-type': 'text/html'}, b'<html><body><div id="root"></div><noscript>Enable JavaScript to run this app</noscript></body></html>', url
            if 'api.tavily.com/extract' in url:
                return 200, {'content-type': 'application/json'}, b'{"results":[]}', url
            if 'api.fetch.tinyfish.ai' in url:
                return 200, {'content-type': 'application/json'}, json.dumps({'results': [{'markdown': 'Rendered SPA body text', 'title': 'SPA'}]}).encode(), url
            raise AssertionError(f'firecrawl must not run when disabled: {url}')
        with patch('nova.tools.web_research._http_request', side_effect=fake_spa):
            res_spa = run_web_fetch(self.cfg, {'url': 'https://spa.example.com'})
        self.assertEqual(res_spa['status'], 'success')
        self.assertEqual(res_spa['provider_used'], 'tinyfish')

        # Explicit provider="firecrawl" still works even if auto fallback is disabled.
        with patch('nova.tools.web_research._http_request', return_value=(
            200, {'content-type': 'application/json'},
            json.dumps({'data': {'markdown': '# Firecrawl MD', 'metadata': {'title': 'FC'}}}).encode(),
            'https://api.firecrawl.dev/v1/scrape',
        )):
            res_fc = run_web_fetch(self.cfg, {'url': 'https://spa.example.com', 'provider': 'firecrawl'})
        self.assertEqual(res_fc['status'], 'success')
        self.assertEqual(res_fc['provider_used'], 'firecrawl')
        self.assertEqual(res_fc['content'], '# Firecrawl MD')

    def test_web_map_firecrawl_to_tavily_fallback_and_ssrf(self):
        save_web_search_config(self.cfg, {
            'firecrawl': {'api_key': 'fc-key'},
            'tavily': {'api_base': 'https://tavily.example/api/tavily', 'api_key': 'th-key'},
        })
        seen = []

        def fake_map(url, *, json_body=None, **kwargs):
            seen.append((url, json_body))
            if 'api.firecrawl.dev/v1/map' in url:
                return 429, {'content-type': 'application/json'}, b'{"error":"concurrency limit"}', url
            if 'tavily.example/api/tavily/map' in url:
                return 200, {'content-type': 'application/json'}, json.dumps({
                    'results': ['https://docs.example.com/auth', 'https://docs.example.com/oauth'],
                }).encode(), url
            raise AssertionError(f'unexpected map url {url}')

        with patch('nova.tools.web_research._http_request', side_effect=fake_map):
            res = run_web_map(self.cfg, {'url': 'https://docs.example.com', 'search': 'auth', 'limit': 20})
        self.assertEqual(res['status'], 'success')
        self.assertEqual(res['provider_used'], 'tavily')
        self.assertEqual(res['count'], 2)
        self.assertEqual(res['links'][0]['url'], 'https://docs.example.com/auth')
        self.assertEqual(seen[0][1]['search'], 'auth')
        self.assertEqual(seen[1][1]['instructions'], 'auth')

        # Firecrawl v2 structured link objects work too.
        clear_cooldowns()
        with patch('nova.tools.web_research._http_request', return_value=(
            200, {'content-type': 'application/json'},
            json.dumps({'links': [{'url': 'https://docs.example.com/a', 'title': 'Guide A'}]}).encode(),
            'https://api.firecrawl.dev/v1/map',
        )):
            res_fc = run_web_map(self.cfg, {'url': 'https://docs.example.com', 'provider': 'firecrawl'})
        self.assertEqual(res_fc['status'], 'success')
        self.assertEqual(res_fc['links'][0]['title'], 'Guide A')

        # Local/private URLs blocked cleanly.
        res_local = run_web_map(self.cfg, {'url': 'http://127.0.0.1:3000/'})
        self.assertEqual(res_local['status'], 'error')
        self.assertIn('non_public_address_blocked', res_local['error'])

    async def test_controller_and_readonly_subagent_mount_web_research(self):
        store = Store(self.root / 'state.db')
        self.addCleanup(store.close)
        ws = self.root / 'ws'
        ws.mkdir()
        session = store.create_session(str(ws))
        args = SimpleNamespace(
            workspace=ws,
            home=self.root / 'home',
            config_dir=self.cfg,
            deny_path=[],
            max_steps=4,
            run_timeout=10,
            question_timeout=5,
            max_tokens=1024,
            approval_mode='trusted',
            enable_code_run=True,
        )
        ctrl = make_controller(store, session, FakeModel([]), args)
        try:
            active_schemas = {s['name']: s['parameters'].get('properties', {}) for s in ctrl._schemas()}
            all_schemas = {
                s['name']: s['parameters'].get('properties', {})
                for s in ctrl.approval_policy.augment_schemas(
                    ctrl.tools.schemas(include_deferred=True), tools=ctrl.tools)
            }
            for name in ('web_search', 'web_fetch'):
                self.assertIn(name, active_schemas)
            for name in ('web_search', 'web_fetch', 'web_map'):
                self.assertIn(name, all_schemas)
                self.assertNotIn('approval_appeal', all_schemas[name])
                self.assertFalse(ctrl.tools.get(name).requires_approval)
            self.assertIn('mode', active_schemas['web_fetch'])
        finally:
            await ctrl.context_manager.aclose()

        # Verify readonly subagent inherits web_search, web_fetch, and web_map when parent provides them.
        svc = DelegationService(
            store,
            [WorkerProfile('readonly', 'worker')],
            parent_tools=lambda _: READ_TOOLS | {'web_search', 'web_fetch', 'web_map'},
            budget_scope=lambda r: 'd:' + r,
            config_dir=self.cfg,
        )
        store.enqueue(session, 'research')
        run = store.claim(session)
        step = store.start_step(run, {})
        store.commit_reply(step, ModelReply(calls=(ToolCall('provider', 'subagent_run', {'task': 'research online'}),)), {})
        call = store.calls(run)[-1]['id']
        store.dispatch(call, may_have_effect=True)
        rec = svc.create(origin_run_id=run, origin_call_id=call, task='research online', profile='readonly')
        for name in ('web_search', 'web_fetch', 'web_map'):
            self.assertIn(name, rec['effective_policy']['tools'])
        child_ctrl = svc.make_controller(rec['id'], FakeModel([]))
        child_names = {s['name'] for s in child_ctrl.tools.schemas()}
        for name in ('web_search', 'web_fetch', 'web_map'):
            self.assertIn(name, child_names)

        # Disabling in config removes all 3 tools from controller.
        save_web_search_config(self.cfg, {'enabled': False})
        ctrl2 = make_controller(store, session, FakeModel([]), args)
        try:
            names2 = {s['name'] for s in ctrl2.tools.schemas()}
            for name in ('web_search', 'web_fetch', 'web_map'):
                self.assertNotIn(name, names2)
        finally:
            await ctrl2.context_manager.aclose()

    def test_proxy_config_validation_and_persistence(self):
        saved = save_web_search_config(self.cfg, {'proxy': 'http://127.0.0.1:10808'})
        self.assertEqual(saved['proxy'], 'http://127.0.0.1:10808')
        self.assertEqual(load_web_search_config(self.cfg)['proxy'], 'http://127.0.0.1:10808')
        self.assertEqual(save_web_search_config(self.cfg, {'proxy': 'env'})['proxy'], 'env')
        with self.assertRaisesRegex(ValueError, 'proxy'):
            save_web_search_config(self.cfg, {'proxy': 'ftp://bad-scheme.example'})

    def test_save_config_enforces_expected_revision_optimistic_lock(self):
        initial = read_web_search_config(self.cfg)
        rev0 = initial['revision']
        self.assertIsInstance(rev0, str)
        self.assertTrue(len(rev0) >= 8)

        saved1 = save_web_search_config(
            self.cfg,
            {'proxy': 'http://127.0.0.1:18001'},
            expected_revision=rev0,
        )
        rev1 = saved1['revision']
        self.assertNotEqual(rev0, rev1)
        self.assertEqual(saved1['proxy'], 'http://127.0.0.1:18001')

        # Stale form saving against rev0 must be rejected without clobbering the newer proxy.
        with self.assertRaises(WebSearchConfigConflictError):
            save_web_search_config(
                self.cfg,
                {'enabled': False, 'proxy': ''},
                expected_revision=rev0,
            )
        after_conflict = read_web_search_config(self.cfg)
        self.assertEqual(after_conflict['proxy'], 'http://127.0.0.1:18001')
        self.assertEqual(after_conflict['revision'], rev1)

        # Saving against the fresh rev1 succeeds and preserves updated fields.
        saved2 = save_web_search_config(
            self.cfg,
            {'enabled': False, 'proxy': 'http://127.0.0.1:18001'},
            expected_revision=rev1,
        )
        self.assertFalse(saved2['enabled'])
        self.assertEqual(saved2['proxy'], 'http://127.0.0.1:18001')
        self.assertNotEqual(saved2['revision'], rev1)

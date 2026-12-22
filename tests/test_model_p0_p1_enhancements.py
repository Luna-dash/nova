"""Tests for P0/P1 model-layer enhancements borrowed from GA, DSH, pi, deva, and kiki."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

import httpx
from openai import AsyncOpenAI
from PIL import Image

from model_fixture import data as fixture_data
from nova.attachments import AttachmentService
from nova.context.media import MediaProjector
from nova.context.metering import is_context_limit_error, is_quota_error
from nova.core.errors import ModelError
from nova.core.media import index_text
from nova.core.types import ModelReply, ModelRequest
from nova.model.anthropic import AnthropicConfig, AnthropicModel, anthropic_projection
from nova.model.credentials import read_credential
from nova.model.fallback import FallbackModel
from nova.model.oai_chat import OAIChatConfig, OAIChatModel, messages_for_chat
from nova.model.oai_responses import OAIResponsesConfig, OAIResponsesModel, messages_for_responses
from nova.model.profiles import ModelConfigError, parse_model_config
from nova.model.replay import replay_source
from nova.model.resolve import resolve_model
from nova.model.retry import recover_request
from nova.model.transport import (
    auth_header_for_key,
    classify_http_status,
    resolve_endpoint_url,
    sanitize_surrogates,
    sanitize_tool_call_id,
)
from nova.store.sqlite import Store


class ErrorTaxonomyAndAuthTests(unittest.IsolatedAsyncioTestCase):
    def test_quota_vs_rate_limit_and_throttling_non_overflow(self):
        self.assertEqual(classify_http_status(402, 'payment required'), ('quota', False))
        self.assertEqual(
            classify_http_status(429, {'error': {'code': 'insufficient_quota', 'message': 'You exceeded your current quota'}}),
            ('quota', False),
        )
        self.assertEqual(
            classify_http_status(429, 'Insufficient available balance, please recharge'),
            ('quota', False),
        )
        self.assertEqual(classify_http_status(429, 'Too many requests, retry later'), ('rate_limit', True))
        self.assertTrue(is_quota_error(402))
        self.assertFalse(is_quota_error(429, 'rate limit exceeded'))
        # Bedrock throttling containing "too many tokens" must NOT be classified as context_limit.
        self.assertFalse(is_context_limit_error(400, 'Throttling error: Too many tokens per minute'))
        self.assertTrue(is_context_limit_error(400, 'prompt is too long: 210000 tokens > 200000'))
        # Effort rejection must NOT be shadowed by context_limit even if error mentions "thinking/length".
        self.assertEqual(
            classify_http_status(400, 'Invalid reasoning_effort: xhigh is not supported; maximum length', effort_sent=True),
            ('request', False),
        )

    async def test_quota_error_triggers_immediate_fallback_without_primary_retry(self):
        class Stub:
            def __init__(self, pid, outcome):
                self.spec = type('S', (), {'profile_id': pid, 'vision': True, 'context_window': 128000,
                                           'output_reserve': 1024, 'context_safety': 1024})()
                self.config = OAIChatConfig(model=pid, base_url='https://fixture.invalid/v1')
                self.outcome = outcome
                self.calls = 0

            async def generate(self, req):
                self.calls += 1
                if isinstance(self.outcome, Exception):
                    raise self.outcome
                return self.outcome

            async def aclose(self):
                pass

        a = Stub('primary', ModelError('out of balance', category='quota', retryable=False))
        b = Stub('backup', ModelReply(text='backup-ok'))
        model = FallbackModel([a, b], cooldown=300)
        events = []
        reply = await recover_request(
            model, ModelRequest('q', ({'role': 'user', 'content': 'hi'},), ()),
            retries=3, timeout=10, emit=lambda k, f: events.append(k),
        )
        self.assertEqual(reply.text, 'backup-ok')
        self.assertEqual((a.calls, b.calls), (1, 1))
        self.assertEqual(events, ['fallback', 'started', 'succeeded'])
        self.assertIsNotNone(model.failed_at)

    def test_credential_ascii_hygiene_trims_and_rejects_bad_chars_redacted(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'channels.toml'
            spec = type('Cfg', (), {'credential_file': str(path), 'credential_channel': 'gw'})()

            path.write_text('[channels.gw]\napi_key = "  sk-clean-key-123\\n"\n', encoding='utf-8')
            self.assertEqual(read_credential(spec), 'sk-clean-key-123')

            for bad in ('sk-secret\u200bzero', 'sk-secret with space', 'sk-密钥-123'):
                with self.subTest(bad=bad):
                    path.write_text(f'[channels.gw]\napi_key = "{bad}"\n', encoding='utf-8')
                    with self.assertRaises(ModelError) as caught:
                        read_credential(spec)
                    self.assertEqual(caught.exception.category, 'authentication')
                    self.assertNotIn(bad, str(caught.exception))

    async def test_anthropic_auth_modes_and_verbatim_url_escape(self):
        self.assertEqual(auth_header_for_key('cr_123', mode='x-api-key'), ('x-api-key', 'cr_123'))
        self.assertEqual(auth_header_for_key('cr_123', mode='bearer'), ('Authorization', 'Bearer cr_123'))
        self.assertEqual(auth_header_for_key('sk-ant-api03-abc', mode='auto'), ('x-api-key', 'sk-ant-api03-abc'))
        self.assertEqual(auth_header_for_key('sk-ant-oat01-xyz', mode='auto'), ('Authorization', 'Bearer sk-ant-oat01-xyz'))
        self.assertEqual(auth_header_for_key('cr_relay_key', mode='auto'), ('Authorization', 'Bearer cr_relay_key'))
        self.assertEqual(resolve_endpoint_url('https://relay.example/custom/claude$', 'messages'),
                         'https://relay.example/custom/claude')
        self.assertEqual(resolve_endpoint_url('https://api.anthropic.com/v1', 'messages'),
                         'https://api.anthropic.com/v1/messages')

        raw = fixture_data()
        raw['channels']['gateway']['base_url'] = 'https://relay.invalid/custom/anthropic$'
        raw['models']['main']['protocol'] = 'anthropic_messages'
        raw['models']['main']['parameters'] = {'api_key_header': 'auto'}
        cfg = parse_model_config(raw)
        self.assertEqual(cfg.channels['gateway'].base_url, 'https://relay.invalid/custom/anthropic$')

        bad = fixture_data()
        bad['models']['main']['parameters'] = {'api_key_header': 'cookie'}
        with self.assertRaises(ModelConfigError):
            parse_model_config(bad)

        seen_urls = []
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda req: (seen_urls.append(str(req.url)), httpx.Response(200, json={
                'content': [{'type': 'text', 'text': 'ok'}], 'stop_reason': 'end_turn', 'usage': {},
            }))[1]
        )) as client:
            acfg = AnthropicConfig(model='claude-sonnet-4-6',
                                   base_url='https://relay.invalid/custom/anthropic$',
                                   parameters={'stream': False})
            self.assertEqual(replay_source(acfg)['endpoint'], 'https://relay.invalid:443/custom/anthropic')
            model = AnthropicModel(acfg, client=client)
            reply = await model.generate(ModelRequest('u', ({'role': 'user', 'content': 'hi'},), ()))
        self.assertEqual(reply.text, 'ok')
        self.assertEqual(seen_urls, ['https://relay.invalid/custom/anthropic'])


class MultimodalCoordAndWireHygieneTests(unittest.IsolatedAsyncioTestCase):
    async def test_resized_image_emits_coordinate_scale_hint_only_when_resized(self):
        with tempfile.TemporaryDirectory() as root, Store(Path(root) / 'state.db') as store:
            session = store.create_session(root)
            Image.new('RGB', (3200, 1800), (10, 20, 30)).save(Path(root) / 'big.png')
            Image.new('RGB', (40, 30), (10, 20, 30)).save(Path(root) / 'small.png')
            service = AttachmentService(store, Path(root) / 'attachments')
            big = service.import_image(session, 'big.png', workspace=root)
            small = service.import_image(session, 'small.png', workspace=root)
            projector = MediaProjector(service)
            plan = projector.plan(
                [{'role': 'user', 'content': {'text': 'click', 'attachments': [
                    {'artifact_id': big['id']}, {'artifact_id': small['id']},
                ]}}],
                {'vision': True}, session=session, budget=100_000,
            )
            materialized = await projector.materialize_async(plan, session=session)
            big_ref, small_ref = materialized[0]['content']['attachments']
            self.assertEqual((big_ref['projected_width'], big_ref['projected_height']), (1568, 882))
            self.assertIn('displayed=1568x882 (multiply coordinates by 2.04 for original)', index_text(big_ref))
            self.assertNotIn('projected_width', small_ref)
            self.assertNotIn('displayed=', index_text(small_ref))
            # Collapsed index on Turn 2+ never emits displayed=
            collapsed = {**big_ref, 'projection': 'index', 'reason': 'accepted'}
            self.assertNotIn('displayed=', index_text(collapsed))

    def test_cross_protocol_tool_call_id_sanitization_and_surrogates(self):
        foreign_id = 'call_abc|fc_' + ('x' * 70) + '/bad:id'
        surrogate_text = 'ok 🚀 bad:\ud83d end'
        messages = [
            {'role': 'user', 'content': surrogate_text},
            {'role': 'assistant', 'content': {
                'text': 'calling \ud800',
                'calls': [{'id': foreign_id, 'name': 'echo', 'args': {'x': 1}}],
            }},
            {'role': 'tool', 'content': {
                'call_id': foreign_id, 'state': 'succeeded',
                'result': {'text': 'res \udfff'},
            }},
        ]
        # Anthropic: [A-Za-z0-9_-]{1,64} and paired
        anth = anthropic_projection(messages, tool_result_view='off')['messages']
        anth_call_id = anth[1]['content'][1]['id']
        anth_res_id = anth[2]['content'][0]['tool_use_id']
        self.assertEqual(anth_call_id, anth_res_id)
        self.assertRegex(anth_call_id, r'^[A-Za-z0-9_-]{1,64}$')
        self.assertNotIn('\ud83d', json.dumps(anth, ensure_ascii=False))
        self.assertIn('🚀', json.dumps(anth, ensure_ascii=False))

        # OAI Chat: <= 40 chars, '|' split, paired
        chat = messages_for_chat(messages, 'off')
        chat_call_id = chat[1]['tool_calls'][0]['id']
        chat_res_id = chat[2]['tool_call_id']
        self.assertEqual(chat_call_id, chat_res_id)
        self.assertLessEqual(len(chat_call_id), 40)
        self.assertEqual(chat_call_id, 'call_abc')
        self.assertNotIn('\ud83d', json.dumps(chat, ensure_ascii=False))

        # Valid IDs stay untouched
        m, u = {}, set()
        self.assertEqual(sanitize_tool_call_id('toolu_01ABC', protocol='anthropic_messages', mapping=m, used=u),
                         'toolu_01ABC')
        self.assertEqual(sanitize_surrogates('valid 🚀'), 'valid 🚀')

        # Responses: paired + surrogate clean
        resp = messages_for_responses(messages, 'off')
        self.assertEqual(resp[2]['call_id'], resp[3]['call_id'])
        self.assertNotIn('\ud83d', json.dumps(resp, ensure_ascii=False))

    def test_anthropic_failed_tool_result_splits_images_outside_tool_result(self):
        img = {'projection': 'image', 'media_type': 'image/png', 'data': 'AA==', 'artifact_id': 'img1', 'name': 'err.png'}
        messages = [
            {'role': 'assistant', 'content': {'text': '', 'calls': [{'id': 'c1', 'name': 'shot', 'args': {}}]}},
            {'role': 'tool', 'content': {'call_id': 'c1', 'state': 'failed', 'error': 'boom',
                                         'result': {'attachments': [img]}}},
        ]
        anth = anthropic_projection(messages, tool_result_view='off')['messages']
        user_blocks = anth[1]['content']
        self.assertEqual(user_blocks[0]['type'], 'tool_result')
        self.assertTrue(all(b['type'] != 'image' for b in user_blocks[0]['content']))
        self.assertEqual(user_blocks[1]['type'], 'image')

    async def test_oai_chat_claude_relay_cache_markers(self):
        captured = []
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda req: (captured.append(json.loads(req.content)), httpx.Response(200, json={
                'id': 'c', 'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'ok'}, 'finish_reason': 'stop'}],
            }))[1]
        )) as http_client:
            sdk = AsyncOpenAI(api_key='k', base_url='https://openrouter.invalid/api/v1',
                              max_retries=0, http_client=http_client)
            model = OAIChatModel(OAIChatConfig(
                model='anthropic/claude-sonnet-4-6', base_url='https://openrouter.invalid/api/v1',
                parameters={'stream': False, 'prompt_cache': True},
            ), client=sdk)
            msgs = (
                {'role': 'user', 'content': 'turn 1'},
                {'role': 'assistant', 'content': {'text': 'a1'}},
                {'role': 'user', 'content': 'turn 2'},
                {'role': 'assistant', 'content': {'text': 'a2'}},
                {'role': 'user', 'content': 'turn 3'},
            )
            await model.generate(ModelRequest('r', msgs, (), session_id='sess-1'))
        sent = captured[0]
        self.assertNotIn('prompt_cache_key', sent)
        # Turn 1 unmarked; Turn 2 & Turn 3 marked ephemeral
        self.assertEqual(sent['messages'][0]['content'], 'turn 1')
        self.assertEqual(sent['messages'][2]['content'][0]['cache_control'], {'type': 'ephemeral'})
        self.assertEqual(sent['messages'][4]['content'][0]['cache_control'], {'type': 'ephemeral'})


class StreamResilienceAndAuxCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_oai_chat_inband_sse_error_and_tool_index_drift_and_empty_reply(self):
        # 1. HTTP 200 in-band overload error
        err_body = 'data: {"error":{"type":"overloaded","message":"Server overloaded, retry later"}}\n\ndata: [DONE]\n\n'
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda _r: httpx.Response(200, text=err_body, headers={'content-type': 'text/event-stream'})
        )) as hc:
            sdk = AsyncOpenAI(api_key='k', base_url='https://fixture.invalid/v1', max_retries=0, http_client=hc)
            model = OAIChatModel(OAIChatConfig(model='m', base_url='https://fixture.invalid/v1'), client=sdk)
            with self.assertRaises(ModelError) as caught:
                await model.generate(ModelRequest('e1', ({'role': 'user', 'content': 'hi'},), ()))
            self.assertEqual(caught.exception.category, 'server')
            self.assertTrue(caught.exception.retryable)

        # 2. Tool index drift (index 0 has id+name, index 1 has only arguments)
        drift_chunks = [
            {'id': 'x', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'm',
             'choices': [{'index': 0, 'delta': {'tool_calls': [
                 {'index': 0, 'id': 'call_1', 'type': 'function', 'function': {'name': 'echo', 'arguments': '{"a":'}},
             ]}, 'finish_reason': None}]},
            {'id': 'x', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'm',
             'choices': [{'index': 0, 'delta': {'tool_calls': [
                 {'index': 1, 'id': None, 'type': None, 'function': {'name': None, 'arguments': '1}'}},
             ]}, 'finish_reason': 'tool_calls'}]},
        ]
        drift_body = ''.join(f'data: {json.dumps(c)}\n\n' for c in drift_chunks) + 'data: [DONE]\n\n'
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda _r: httpx.Response(200, text=drift_body, headers={'content-type': 'text/event-stream'})
        )) as hc:
            sdk = AsyncOpenAI(api_key='k', base_url='https://fixture.invalid/v1', max_retries=0, http_client=hc)
            model = OAIChatModel(OAIChatConfig(model='m', base_url='https://fixture.invalid/v1'), client=sdk)
            reply = await model.generate(ModelRequest('drift', ({'role': 'user', 'content': 'hi'},), ()))
            self.assertEqual(len(reply.calls), 1)
            self.assertEqual(reply.calls[0].args, {'a': 1})

        # 3. Empty streaming reply -> retryable empty_response
        empty_body = (
            'data: {"id":"x","object":"chat.completion.chunk","created":1,"model":"m",'
            '"choices":[{"index":0,"delta":{"content":""},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda _r: httpx.Response(200, text=empty_body, headers={'content-type': 'text/event-stream'})
        )) as hc:
            sdk = AsyncOpenAI(api_key='k', base_url='https://fixture.invalid/v1', max_retries=0, http_client=hc)
            model = OAIChatModel(OAIChatConfig(model='m', base_url='https://fixture.invalid/v1'), client=sdk)
            with self.assertRaises(ModelError) as caught:
                await model.generate(ModelRequest('empty', ({'role': 'user', 'content': 'hi'},), ()))
            self.assertEqual(caught.exception.category, 'empty_response')
            self.assertTrue(caught.exception.retryable)

    async def test_oai_responses_done_only_fallback_and_post_terminal_disconnect_absorption(self):
        class PostCompletedDropStream:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def __aiter__(self):
                yield {'type': 'response.output_text.done', 'text': 'done-only text'}
                yield {'type': 'response.completed', 'response': {
                    'id': 'r1', 'status': 'completed', 'output': [], 'usage': {'input_tokens': 5, 'output_tokens': 3},
                }}
                raise httpx.RemoteProtocolError('peer reset after completed')

        model = OAIResponsesModel(
            OAIResponsesConfig(model='gpt-5', base_url='https://fixture.invalid/v1'),
            client=type('FakeSDK', (), {'base_url': 'https://fixture.invalid/v1'})(),
        )
        reply = await model._collect(PostCompletedDropStream())
        self.assertEqual(reply.text, 'done-only text')

    async def test_anthropic_empty_streaming_reply_is_retryable_empty_response(self):
        events = [
            {'type': 'message_start', 'message': {'id': 'm1', 'content': [], 'usage': {'input_tokens': 5}}},
            {'type': 'message_delta', 'delta': {'stop_reason': 'end_turn'}, 'usage': {'output_tokens': 0}},
            {'type': 'message_stop'},
        ]
        body = ''.join(f'data: {json.dumps(e)}\n\n' for e in events)
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda _r: httpx.Response(200, text=body, headers={'content-type': 'text/event-stream'})
        )) as hc:
            model = AnthropicModel(AnthropicConfig(model='claude-sonnet-4-6', base_url='https://fixture.invalid/v1'), client=hc)
            with self.assertRaises(ModelError) as caught:
                await model.generate(ModelRequest('empty-a', ({'role': 'user', 'content': 'hi'},), ()))
            self.assertEqual(caught.exception.category, 'empty_response')
            self.assertTrue(caught.exception.retryable)

    def test_non_main_anthropic_purposes_opt_out_of_cache_writes_by_default(self):
        raw = fixture_data()
        raw['models']['claude'] = {
            'channel': 'gateway', 'model_id': 'claude-sonnet-4-6', 'protocol': 'anthropic_messages',
            'context_window': 200000, 'max_tokens': 8192,
        }
        raw['models']['claude_cached'] = {
            **raw['models']['claude'], 'parameters': {'prompt_cache': True},
        }
        raw['selection'].update(main='claude', compaction='claude', approval='claude')
        cfg = parse_model_config(raw)

        self.assertNotIn('prompt_cache', resolve_model(cfg, purpose='main').parameters)
        self.assertIs(resolve_model(cfg, purpose='compaction').parameters['prompt_cache'], False)
        self.assertIs(resolve_model(cfg, profile_id='claude', purpose='independent').parameters['prompt_cache'], False)
        # Explicit opt-in on profile is preserved
        self.assertIs(resolve_model(cfg, profile_id='claude_cached', purpose='compaction').parameters['prompt_cache'], True)


class SelfHealingTests(unittest.IsolatedAsyncioTestCase):
    async def test_oai_chat_self_heals_effort_and_max_tokens_and_caches_for_next_turn(self):
        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            seen.append(body)
            if body.get('reasoning_effort') == 'xhigh':
                return httpx.Response(400, json={'error': {'message': 'Invalid reasoning_effort: xhigh is not supported'}})
            if body.get('max_tokens', 0) > 8192:
                return httpx.Response(400, json={'error': {'message': 'max_tokens exceeds maximum of 8192'}})
            return httpx.Response(200, json={
                'id': 'c', 'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'healed'}, 'finish_reason': 'stop'}],
            })

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as hc:
            sdk = AsyncOpenAI(api_key='k', base_url='https://fixture.invalid/v1', max_retries=0, http_client=hc)
            model = OAIChatModel(OAIChatConfig(
                model='gpt-5', base_url='https://fixture.invalid/v1', max_tokens=32768,
                parameters={'stream': False, 'reasoning_effort': 'xhigh'},
            ), client=sdk)
            req = ModelRequest('h1', ({'role': 'user', 'content': 'hi'},), ())
            reply1 = await model.generate(req)
            self.assertEqual(reply1.text, 'healed')
            self.assertEqual(reply1.metadata['self_healed'], ['effort', 'max_tokens'])
            self.assertEqual(len(seen), 3)

            # Second turn uses cached heals immediately in 1 HTTP call!
            reply2 = await model.generate(req)
            self.assertEqual(reply2.text, 'healed')
            self.assertEqual(len(seen), 4)
            self.assertNotIn('reasoning_effort', seen[-1])
            self.assertEqual(seen[-1]['max_tokens'], 8192)

    async def test_oai_responses_self_heals_effort_and_max_output_tokens(self):
        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            seen.append(body)
            if (body.get('reasoning') or {}).get('effort') == 'max':
                return httpx.Response(400, json={'error': {'message': 'Unsupported reasoning_effort: max'}})
            if body.get('max_output_tokens', 0) > 8192:
                return httpx.Response(400, json={'error': {'message': 'max_output_tokens must be at most 8192'}})
            return httpx.Response(200, json={
                'id': 'r', 'status': 'completed', 'output': [
                    {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': 'ok'}]},
                ],
            })

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as hc:
            sdk = AsyncOpenAI(api_key='k', base_url='https://fixture.invalid/v1', max_retries=0, http_client=hc)
            model = OAIResponsesModel(OAIResponsesConfig(
                model='gpt-5', base_url='https://fixture.invalid/v1', max_tokens=16384,
                parameters={'stream': False, 'reasoning_effort': 'max'},
            ), client=sdk)
            reply = await model.generate(ModelRequest('hr', ({'role': 'user', 'content': 'hi'},), ()))
            self.assertEqual(reply.text, 'ok')
            self.assertEqual(reply.metadata['self_healed'], ['effort', 'max_tokens'])
            self.assertEqual(seen[-1]['max_output_tokens'], 8192)

    async def test_anthropic_self_heals_output_config_effort_and_max_tokens(self):
        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            seen.append(body)
            if 'output_config' in body:
                return httpx.Response(400, json={'error': {'type': 'invalid_request_error',
                                                            'message': 'output_config.effort is not supported on this route'}})
            if body.get('max_tokens', 0) > 8192:
                return httpx.Response(400, json={'error': {'type': 'invalid_request_error',
                                                            'message': 'max_tokens exceeds maximum of 8192'}})
            return httpx.Response(200, json={
                'content': [{'type': 'text', 'text': 'anth-ok'}], 'stop_reason': 'end_turn', 'usage': {},
            })

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as hc:
            model = AnthropicModel(AnthropicConfig(
                model='claude-sonnet-4-6', base_url='https://fixture.invalid/v1', max_tokens=32768,
                parameters={'stream': False, 'output_config': {'effort': 'max'}},
            ), client=hc)
            reply = await model.generate(ModelRequest('ha', ({'role': 'user', 'content': 'hi'},), ()))
            self.assertEqual(reply.text, 'anth-ok')
            self.assertEqual(reply.metadata['self_healed'], ['effort', 'max_tokens'])
            self.assertNotIn('output_config', seen[-1])
            self.assertEqual(seen[-1]['max_tokens'], 8192)


if __name__ == '__main__':
    unittest.main()

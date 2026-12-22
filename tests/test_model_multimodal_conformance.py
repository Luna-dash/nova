"""Cross-protocol multimodal, metering, transport, thinking, and usage conformance tests."""
from __future__ import annotations

import asyncio
import base64
from dataclasses import replace
import io
import json
from pathlib import Path
import random
import tempfile
import unittest

import httpx
from openai import AsyncOpenAI
from PIL import Image

from model_fixture import data as fixture_data, resolved as fixture_resolved
from nova.attachments import AttachmentService
from nova.context.manager import ContextManager
from nova.context.media import MAX_PROJECTION_IMAGE_BYTES, MAX_PROJECTION_IMAGE_EDGE, MediaProjector, image_cost
from nova.context.metering import estimate_json_tokens, is_context_limit_error
from nova.core.controller import Controller
from nova.core.errors import ModelError
from nova.core.types import ModelReply, ModelRequest
from nova.model.admin import validate_config
from nova.model.anthropic import AnthropicMeter
from nova.model.context_optimizer import ContextOptimizer
from nova.model.independent import IndependentRequester, Thinking, low_thinking_spec, request_spec
from nova.model.oai_chat import OAIChatConfig, OAIChatModel, messages_for_chat
from nova.model.oai_responses import OAIResponsesConfig, OAIResponsesMeter, OAIResponsesModel, messages_for_responses
from nova.model.profiles import parse_model_config
from nova.model.resolve import resolve_model
from nova.model.transport import classify_http_status, make_httpx_client, make_openai_client
from nova.store.sqlite import Store
from nova.tools.registry import Registry
from nova.usage import normalize_usage


class MultimodalProjectionAndMeteringTests(unittest.IsolatedAsyncioTestCase):
    async def test_presend_image_scaling_keeps_disk_original_intact(self):
        with tempfile.TemporaryDirectory() as root, Store(Path(root) / 'state.db') as store:
            session = store.create_session(root)
            big_path = Path(root) / 'big_4k.png'
            Image.new('RGB', (3200, 1800), (40, 120, 200)).save(big_path)
            orig_bytes = big_path.read_bytes()

            small_path = Path(root) / 'small.png'
            Image.new('RGB', (32, 24), (200, 40, 40)).save(small_path)
            small_bytes = small_path.read_bytes()

            service = AttachmentService(store, Path(root) / 'attachments')
            big_rec = service.import_image(session, 'big_4k.png', workspace=root)
            small_rec = service.import_image(session, 'small.png', workspace=root)

            projector = MediaProjector(service)
            messages = [{'role': 'user', 'content': {
                'text': 'compare',
                'attachments': [
                    {'artifact_id': big_rec['id']},
                    {'artifact_id': small_rec['id']},
                ],
            }}]
            plan = projector.plan(messages, {'vision': True}, session=session, budget=100_000)
            materialized = await projector.materialize_async(plan, session=session)

            # Disk original untouched
            self.assertEqual(big_path.read_bytes(), orig_bytes)
            _, stored_big = service.read_verified(session, big_rec['id'])
            self.assertEqual(stored_big, orig_bytes)

            refs = materialized[0]['content']['attachments']
            big_out = base64.b64decode(refs[0]['data'])
            with Image.open(io.BytesIO(big_out)) as resized:
                self.assertLessEqual(max(resized.size), MAX_PROJECTION_IMAGE_EDGE)
                self.assertEqual(resized.size, (1568, 882))
            self.assertLessEqual(len(big_out), MAX_PROJECTION_IMAGE_BYTES)

            # Small PNG untouched byte-for-byte
            small_out = base64.b64decode(refs[1]['data'])
            self.assertEqual(small_out, small_bytes)
            self.assertEqual(refs[1]['media_type'], 'image/png')

    async def test_oversized_byte_image_compresses_to_jpeg_under_3_5mb(self):
        with tempfile.TemporaryDirectory() as root, Store(Path(root) / 'state.db') as store:
            session = store.create_session(root)
            # Random noise 1400x1400 PNG easily exceeds 3.5 MiB while staying <= 1568px
            rng = random.Random(42)
            noise = bytes(rng.getrandbits(8) for _ in range(1400 * 1400 * 3))
            noisy_path = Path(root) / 'noisy.png'
            Image.frombytes('RGB', (1400, 1400), noise).save(noisy_path, format='PNG')
            self.assertGreater(noisy_path.stat().st_size, MAX_PROJECTION_IMAGE_BYTES)

            service = AttachmentService(store, Path(root) / 'attachments')
            rec = service.import_image(session, 'noisy.png', workspace=root)
            projector = MediaProjector(service)
            plan = projector.plan(
                [{'role': 'user', 'content': {'text': 'noise', 'attachments': [{'artifact_id': rec['id']}]}}],
                {'vision': True}, session=session, budget=100_000,
            )
            materialized = projector.materialize(plan, session=session)
            ref = materialized[0]['content']['attachments'][0]
            out_bytes = base64.b64decode(ref['data'])
            self.assertLessEqual(len(out_bytes), MAX_PROJECTION_IMAGE_BYTES)
            self.assertEqual(ref['media_type'], 'image/jpeg')
            self.assertTrue(out_bytes.startswith(b'\xff\xd8'))

    def test_dimension_aware_image_cost(self):
        self.assertEqual(image_cost({'width': 16, 'height': 16}), 1200)
        self.assertEqual(image_cost({'width': 1920, 'height': 1080}, detail='low'), 256)
        self.assertGreater(image_cost({'width': 1920, 'height': 1080}), 1200)
        self.assertEqual(image_cost({'width': 3840, 'height': 2160}),
                         image_cost({'width': 1920, 'height': 1080}))
        self.assertGreater(image_cost({'width': 2048, 'height': 2048}),
                           image_cost({'width': 1920, 'height': 1080}))
        self.assertEqual(image_cost({}), 1200)

    def test_base64_image_metering_exempt_across_all_three_protocols(self):
        big_b64 = 'C' * 800_000
        msgs = [{'role': 'user', 'content': {
            'text': 'analyze screenshot',
            'attachments': [{'projection': 'image', 'media_type': 'image/png', 'data': big_b64, 'artifact_id': 'img1'}],
        }}]
        chat_tokens = estimate_json_tokens({'messages': messages_for_chat(msgs, 'off')}, protocol='oai_chat')
        resp_tokens = OAIResponsesMeter().count(msgs)
        anth_tokens = AnthropicMeter().count(msgs)
        for label, count in (('oai_chat', chat_tokens), ('oai_responses', resp_tokens), ('anthropic', anth_tokens)):
            with self.subTest(protocol=label):
                self.assertGreaterEqual(count, 1600)
                self.assertLess(count, 2500)

    def test_parallel_tool_calls_defer_tool_images_and_skip_synthetic_user_for_index(self):
        img_ref = {'projection': 'image', 'media_type': 'image/png', 'data': 'AA==', 'artifact_id': 'img1', 'name': 's.png'}
        idx_ref = {'projection': 'index', 'reason': 'accepted', 'media_type': 'image/png',
                   'artifact_id': 'img0', 'name': 'old.png', 'width': 100, 'height': 100}
        messages = [
            {'role': 'assistant', 'content': {'text': '', 'calls': [
                {'id': 'c1', 'name': 'read_image', 'args': {}},
                {'id': 'c2', 'name': 'file_read', 'args': {}},
            ]}},
            {'role': 'tool', 'content': {'call_id': 'c1', 'state': 'succeeded',
                                         'result': {'ok': True, 'attachments': [img_ref]}}},
            {'role': 'tool', 'content': {'call_id': 'c2', 'state': 'succeeded',
                                         'result': {'ok': True, 'attachments': [idx_ref]}}},
        ]
        chat_wire = messages_for_chat(messages, 'off')
        self.assertEqual([m['role'] for m in chat_wire], ['assistant', 'tool', 'tool', 'user'])
        self.assertIn('[image:img0]', chat_wire[2]['content'])
        self.assertEqual(chat_wire[3]['content'][1]['type'], 'image_url')

        resp_wire = messages_for_responses(messages, 'off')
        kinds = [m.get('type') or m.get('role') for m in resp_wire]
        self.assertEqual(kinds, ['function_call', 'function_call', 'function_call_output', 'function_call_output', 'user'])
        self.assertIn('[image:img0]', resp_wire[3]['output'])
        self.assertEqual(resp_wire[4]['content'][1]['type'], 'input_image')

        # Turn 2+: once image collapses to index, NO synthetic user message is inserted at all.
        accepted = [
            messages[0],
            {'role': 'tool', 'content': {'call_id': 'c1', 'state': 'succeeded',
                                         'result': {'ok': True, 'attachments': [idx_ref]}}},
            {'role': 'tool', 'content': {'call_id': 'c2', 'state': 'succeeded', 'result': {'ok': True}}},
        ]
        self.assertEqual([m['role'] for m in messages_for_chat(accepted, 'off')], ['assistant', 'tool', 'tool'])
        self.assertEqual([m.get('type') or m.get('role') for m in messages_for_responses(accepted, 'off')],
                         ['function_call', 'function_call', 'function_call_output', 'function_call_output'])

    async def test_ephemeral_media_turn_does_not_pollute_meter_calibration(self):
        with tempfile.TemporaryDirectory() as root, Store(Path(root) / 'state.db') as store:
            session = store.create_session(root)
            manager = ContextManager(store, session)
            try:
                manager.observe_usage({'prompt_tokens': 1000, 'prompt_tokens_details': {'cached_tokens': 500}},
                                      estimated_tokens=1000, checkpoint_version=0, has_ephemeral_media=False)
                scale_before = manager._meter_scale
                anchor_before = manager._usage_anchor
                # Image turn with wildly different provider vision tokenization must not skew scale or anchor
                manager.observe_usage({'prompt_tokens': 9000, 'prompt_tokens_details': {'cached_tokens': 800}},
                                      estimated_tokens=2000, checkpoint_version=0, has_ephemeral_media=True)
                self.assertEqual(manager._meter_scale, scale_before)
                self.assertEqual(manager._usage_anchor, anchor_before)
                self.assertEqual(manager._last_actual_prompt_tokens, 9000)
                self.assertEqual(manager._last_cached_tokens, 800)
            finally:
                await manager.aclose()

    async def test_controller_triggers_emergency_recovery_on_context_window(self):
        with tempfile.TemporaryDirectory() as root, Store(Path(root) / 'state.db') as store:
            session = store.create_session(root)
            calls = []

            class OverflowOnceModel:
                async def generate(self, req):
                    calls.append(req)
                    if len(calls) == 1:
                        raise ModelError('exceeds window', category='context_window')
                    return ModelReply(text='recovered')

            manager = ContextManager(store, session)
            recovered_called = []

            async def fake_recover(run, tools=(), **kwargs):
                recovered_called.append(True)
                return True

            manager.emergency_recover = fake_recover
            controller = Controller(store, session, OverflowOnceModel(), Registry([]), context_manager=manager)
            try:
                controller.send('big request')
                await controller.drain()
                self.assertEqual(recovered_called, [True])
                self.assertEqual(len(calls), 2)
                self.assertEqual(store.run(controller.last_run)['status'], 'completed')
            finally:
                await manager.aclose()


class TransportAndProtocolParityTests(unittest.IsolatedAsyncioTestCase):
    async def test_owned_clients_disable_redirects(self):
        hc = make_httpx_client()
        try:
            self.assertFalse(hc.follow_redirects)
        finally:
            await hc.aclose()

        with tempfile.TemporaryDirectory() as root:
            cred = Path(root) / 'channels.toml'
            cred.write_text('[channels.test]\napi_key = "synthetic-key"\n', encoding='utf-8')
            cfg = OAIChatConfig(model='gpt-5', base_url='https://example.invalid/v1',
                                credential_file=str(cred), credential_channel='test')
            client = make_openai_client(cfg)
            try:
                self.assertFalse(client._client.follow_redirects)
            finally:
                await client.close()

    def test_http_status_parity_covers_408_413_and_cloudflare_52x(self):
        self.assertEqual(classify_http_status(408), ('timeout', True))
        self.assertEqual(classify_http_status(413), ('context_limit', False))
        self.assertTrue(is_context_limit_error(413, ''))
        for code in (520, 521, 522, 523, 524, 529):
            self.assertEqual(classify_http_status(code), ('server', True))

    async def test_oai_chat_trailing_empty_delta_usage_and_single_char_id_streaming(self):
        chunks = [
            {'id': 'x', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'm',
             'choices': [{'index': 0, 'delta': {'tool_calls': [
                 {'index': 0, 'id': 'a', 'type': 'function', 'function': {'name': 'f', 'arguments': '{'}},
             ]}, 'finish_reason': None}]},
            {'id': 'x', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'm',
             'choices': [{'index': 0, 'delta': {'tool_calls': [
                 {'index': 0, 'id': 'a', 'type': 'function', 'function': {'name': 'n', 'arguments': '}'}},
             ]}, 'finish_reason': 'tool_calls'}]},
            # Trailing usage chunk with empty delta (DeepSeek / DashScope / vLLM shape)
            {'id': 'x', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'm',
             'choices': [{'index': 0, 'delta': {}, 'finish_reason': None}],
             'usage': {'prompt_tokens': 50, 'completion_tokens': 10, 'total_tokens': 60,
                       'prompt_cache_hit_tokens': 40}},
        ]
        body = ''.join(f'data: {json.dumps(c)}\n\n' for c in chunks) + 'data: [DONE]\n\n'
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda _req: httpx.Response(200, text=body, headers={'content-type': 'text/event-stream'})
        )) as http_client:
            sdk = AsyncOpenAI(api_key='k', base_url='https://fixture.invalid/v1',
                              max_retries=0, http_client=http_client)
            model = OAIChatModel(OAIChatConfig(model='m', base_url='https://fixture.invalid/v1'), client=sdk)
            reply = await model.generate(ModelRequest('chat-edge', ({'role': 'user', 'content': 'go'},), ()))
        self.assertEqual(reply.calls[0].id, 'aa')
        self.assertEqual(reply.calls[0].name, 'fn')
        self.assertEqual(reply.usage['prompt_cache_hit_tokens'], 40)

    async def test_oai_responses_bounds_reasoning_and_argument_deltas(self):
        big_reason = 'R' * 2_100_000
        events = [
            {'type': 'response.reasoning_text.delta', 'delta': big_reason},
            {'type': 'response.completed', 'response': {'id': 'r1', 'status': 'completed', 'output': []}},
        ]
        body = ''.join(f'data: {json.dumps(e)}\n\n' for e in events)
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda _req: httpx.Response(200, text=body, headers={'content-type': 'text/event-stream'})
        )) as http_client:
            sdk = AsyncOpenAI(api_key='k', base_url='https://fixture.invalid/v1',
                              max_retries=0, http_client=http_client)
            model = OAIResponsesModel(OAIResponsesConfig(model='m', base_url='https://fixture.invalid/v1'), client=sdk)
            with self.assertRaises(ModelError):
                await model.generate(ModelRequest('resp-bound', ({'role': 'user', 'content': 'go'},), ()))

    async def test_independent_requester_closes_adapter_outside_expired_deadline(self):
        closed = []

        class SlowAdapter:
            async def generate(self, request):
                await asyncio.Event().wait()

            async def aclose(self):
                # Yielding once during cleanup must NOT be cancelled by the expired deadline.
                await asyncio.sleep(0)
                closed.append(True)

        spec = fixture_resolved()
        requester = IndependentRequester(spec)
        from unittest.mock import patch
        with patch('nova.model.adapters.make_adapter', return_value=SlowAdapter()):
            with self.assertRaises(TimeoutError):
                await requester.generate(ModelRequest('slow', ({'role': 'user', 'content': 'hi'},), ()), timeout=0.02)
        self.assertEqual(closed, [True])


class ThinkingUsageAndConfigGovernanceTests(unittest.TestCase):
    def test_claude_budget_reserves_output_room(self):
        spec = replace(fixture_resolved(), model_id='claude-opus-4-5', protocol='anthropic_messages',
                       max_tokens=4096, max_output_tokens=4096, output_reserve=4096,
                       parameters={}, reasoning=None, reasoning_effort=None)
        compiled = request_spec(spec, thinking=Thinking('effort', effort='high'))
        self.assertEqual(compiled.parameters['thinking_budget'], 3072)
        self.assertEqual(compiled.max_tokens - compiled.parameters['thinking_budget'], 1024)

    def test_non_main_resolution_preserves_room_for_anthropic_thinking_budget(self):
        raw = fixture_data()
        raw['models']['claude'] = {
            'channel': 'gateway',
            'model_id': 'claude-opus-4-5',
            'protocol': 'anthropic_messages',
            'context_window': 200000,
            'max_tokens': 16384,
            'parameters': {'thinking_format': 'anthropic_budget',
                           'thinking': {'type': 'enabled'}, 'thinking_budget': 8192},
        }
        raw['selection']['compaction'] = 'claude'
        config = parse_model_config(raw)
        comp = resolve_model(config, purpose='compaction')
        self.assertGreater(comp.max_tokens, 8192)
        self.assertEqual(comp.max_tokens, 9216)

    def test_low_thinking_spec_falls_back_to_on_for_forced_binary_dialect(self):
        spec = replace(fixture_resolved(), model_id='qwen3-235b-thinking', protocol='oai_chat',
                       max_tokens=8192, max_output_tokens=8192, output_reserve=8192,
                       parameters={'thinking_format': 'qwen', 'thinking_supports_off': False},
                       reasoning=None, reasoning_effort=None)
        aux = low_thinking_spec(spec, text_tokens=1024)
        self.assertEqual(aux.parameters['enable_thinking'], True)
        self.assertEqual(aux.max_tokens, 1024)

    def test_usage_synthesizes_non_cached_anthropic_total_and_reads_deepseek_cache(self):
        anth_plain = normalize_usage({'input_tokens': 120, 'output_tokens': 30,
                                      'prompt_tokens': 120, 'completion_tokens': 30})
        self.assertEqual(anth_plain['total_tokens'], 150)

        anth_cached = normalize_usage({'input_tokens': 20, 'output_tokens': 10,
                                       'cache_read_input_tokens': 80, 'cache_creation_input_tokens': 50})
        self.assertEqual(anth_cached['prompt_tokens'], 150)
        self.assertEqual(anth_cached['total_tokens'], 160)
        self.assertEqual(anth_cached['cached_tokens'], 80)
        self.assertEqual(anth_cached['cache_creation_tokens'], 50)

        ds = normalize_usage({'prompt_tokens': 1000, 'completion_tokens': 100, 'total_tokens': 1100,
                              'prompt_cache_hit_tokens': 750, 'prompt_cache_miss_tokens': 250})
        self.assertEqual(ds['cached_tokens'], 750)
        self.assertEqual(ds['cache_input_tokens'], 1000)
        self.assertEqual(ds['cache_reported_steps'], 1)

    def test_context_optimizer_handles_already_prepared_tool_messages(self):
        opt = ContextOptimizer('compact')
        msgs = [
            {'role': 'assistant', 'content': {'text': '', 'calls': [{'id': 'c1', 'name': 'file_read', 'args': {}}]}},
            {'role': 'tool', 'content': {'call_id': 'c1', 'state': 'succeeded', 'result': {'text': 'hello'}}},
        ]
        once = opt.prepare(msgs)
        # Re-preparing already prepared messages must not raise AttributeError on str content.
        twice = opt.prepare(list(once.messages))
        self.assertTrue(twice.handled)

    def test_admin_validate_config_checks_fallback_and_extra_selection_purposes(self):
        raw = fixture_data()
        raw['models']['backup'] = dict(raw['models']['main'], model_id='backup-model')
        raw['selection']['text'] = 'backup'
        raw['selection']['approval'] = 'backup'  # legacy key tolerated and ignored
        raw['fallback'] = {'main': ['backup'], 'cooldown': 120}
        config = parse_model_config(raw)
        result = validate_config(config)
        self.assertTrue(result['valid'])
        self.assertEqual(result['readiness']['text'], {'ready': True, 'profile': 'backup'})
        self.assertNotIn('approval', result['readiness'])


if __name__ == '__main__':
    unittest.main()

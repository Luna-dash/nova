"""Dedicated Anthropic Messages protocol unit and boundary regression tests."""
from __future__ import annotations

import json
import unittest

import httpx

from nova.core.errors import ModelError
from nova.core.types import ModelRequest
from nova.model.anthropic import AnthropicConfig, AnthropicMeter, AnthropicModel


def _sse_response(events: list[dict | str], *, status: int = 200, headers: dict | None = None) -> httpx.Response:
    chunks = []
    for item in events:
        if isinstance(item, str):
            chunks.append(f'data: {item}\n\n')
        else:
            chunks.append(f'data: {json.dumps(item)}\n\n')
    merged_headers = {'content-type': 'text/event-stream', **(headers or {})}
    return httpx.Response(status, text=''.join(chunks), headers=merged_headers)


class AnthropicProtocolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.requests: list[httpx.Request] = []
        self.clients: list[httpx.AsyncClient] = []

    async def asyncTearDown(self):
        for client in self.clients:
            await client.aclose()

    def _model(self, responder, *, stream: bool = True, parameters: dict | None = None) -> AnthropicModel:
        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return responder(request) if callable(responder) else responder

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.clients.append(client)
        params = {'stream': stream, **(parameters or {})}
        cfg = AnthropicConfig(model='claude-sonnet-4-6', base_url='https://fixture.invalid/v1', parameters=params)
        return AnthropicModel(cfg, client=client)

    async def test_zero_arg_tool_call_with_empty_partial_json_succeeds(self):
        events = [
            {'type': 'message_start', 'message': {'id': 'm1', 'content': [], 'usage': {'input_tokens': 25}}},
            {'type': 'content_block_start', 'index': 0, 'content_block': {
                'type': 'tool_use', 'id': 'toolu_01', 'name': 'list_tabs', 'input': {},
            }},
            {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'input_json_delta', 'partial_json': ''}},
            {'type': 'content_block_stop', 'index': 0},
            {'type': 'message_delta', 'delta': {'stop_reason': 'tool_use'}, 'usage': {'output_tokens': 8}},
            {'type': 'message_stop'},
        ]
        reply = await self._model(_sse_response(events)).generate(
            ModelRequest('zero-arg', ({'role': 'user', 'content': 'tabs?'},), ()))
        self.assertEqual(len(reply.calls), 1)
        self.assertEqual(reply.calls[0].id, 'toolu_01')
        self.assertEqual(reply.calls[0].name, 'list_tabs')
        self.assertEqual(reply.calls[0].args, {})
        self.assertIsNone(reply.calls[0].parse_error)
        self.assertEqual(reply.usage['prompt_tokens'], 25)
        self.assertEqual(reply.usage['completion_tokens'], 8)

    async def test_null_usage_and_partial_message_delta_never_clobber_input_tokens(self):
        events = [
            {'type': 'message_start', 'message': {'id': 'm2', 'content': [], 'usage': {'input_tokens': 120}}},
            {'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'text', 'text': ''}},
            {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'text_delta', 'text': 'hello'}},
            {'type': 'content_block_stop', 'index': 0},
            {'type': 'message_delta', 'delta': {'stop_reason': 'end_turn'},
             'usage': {'input_tokens': None, 'output_tokens': 14}},
            {'type': 'message_delta', 'delta': {'stop_reason': None}, 'usage': None},
            {'type': 'message_stop'},
        ]
        reply = await self._model(_sse_response(events)).generate(
            ModelRequest('null-usage', ({'role': 'user', 'content': 'hi'},), ()))
        self.assertEqual(reply.text, 'hello')
        self.assertEqual(reply.usage['input_tokens'], 120)
        self.assertEqual(reply.usage['prompt_tokens'], 120)
        self.assertEqual(reply.usage['output_tokens'], 14)
        self.assertEqual(reply.usage['completion_tokens'], 14)

    async def test_message_start_with_null_usage_does_not_crash(self):
        events = [
            {'type': 'message_start', 'message': {'id': 'm3', 'content': [], 'usage': None}},
            {'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'text', 'text': 'ok'}},
            {'type': 'content_block_stop', 'index': 0},
            {'type': 'message_delta', 'delta': {'stop_reason': 'end_turn'}, 'usage': {'output_tokens': 3}},
            {'type': 'message_stop'},
        ]
        reply = await self._model(_sse_response(events)).generate(
            ModelRequest('null-start-usage', ({'role': 'user', 'content': 'hi'},), ()))
        self.assertEqual(reply.text, 'ok')
        self.assertEqual(reply.usage['completion_tokens'], 3)

    async def test_trailing_ping_and_done_sentinel_after_message_stop_succeed(self):
        events = [
            {'type': 'message_start', 'message': {'id': 'm4', 'content': [], 'usage': {'input_tokens': 10}}},
            {'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'text', 'text': 'done'}},
            {'type': 'content_block_stop', 'index': 0},
            {'type': 'message_delta', 'delta': {'stop_reason': 'end_turn'}, 'usage': {'output_tokens': 2}},
            {'type': 'message_stop'},
            {'type': 'ping'},
            '[DONE]',
        ]
        reply = await self._model(_sse_response(events)).generate(
            ModelRequest('trailing', ({'role': 'user', 'content': 'hi'},), ()))
        self.assertEqual(reply.text, 'done')

    async def test_unsigned_thinking_block_preserves_reasoning_but_skips_replay(self):
        payload = {
            'content': [
                {'type': 'thinking', 'thinking': 'relay thought without sig'},
                {'type': 'text', 'text': 'answer'},
            ],
            'stop_reason': 'end_turn',
            'usage': {'input_tokens': 10, 'output_tokens': 5},
        }
        reply = await self._model(httpx.Response(200, json=payload), stream=False).generate(
            ModelRequest('unsigned-thinking', ({'role': 'user', 'content': 'q'},), ()))
        self.assertEqual(reply.text, 'answer')
        self.assertEqual(reply.metadata['reasoning_content'], 'relay thought without sig')
        replay = reply.metadata['provider_replay']['items']
        self.assertEqual(replay, [{'type': 'text', 'text': 'answer'}])

    async def test_malformed_payloads_are_wrapped_as_model_error_not_raw_exceptions(self):
        malformed_streams = [
            [{'type': 'message_start'}],  # missing 'message'
            [{'type': 'message_start', 'message': 'not-a-dict'}],
            [{'type': 'message_start', 'message': {}}, {'type': 'content_block_start', 'index': 0}],  # missing content_block
            [{'type': 'message_start', 'message': {}},
             {'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'text', 'text': None}},
             {'type': 'content_block_stop', 'index': 0},
             {'type': 'message_delta', 'delta': {'stop_reason': 'end_turn'}},
             {'type': 'message_stop'}],
        ]
        for idx, events in enumerate(malformed_streams):
            with self.subTest(case=idx):
                with self.assertRaises(ModelError) as caught:
                    await self._model(_sse_response(events)).generate(
                        ModelRequest(f'bad-{idx}', ({'role': 'user', 'content': 'hi'},), ()))
                self.assertEqual(caught.exception.category, 'protocol')

    async def test_sse_error_event_classification(self):
        cases = [
            ('overloaded', 'server', True, 'Overloaded'),
            ('overloaded_error', 'server', True, 'Overloaded'),
            ('rate_limit_error', 'rate_limit', True, 'Slow down'),
            ('authentication_error', 'authentication', False, 'Bad key'),
            ('invalid_request_error', 'context_limit', False, 'prompt is too long: 210000 tokens > 200000 maximum'),
        ]
        for err_type, expected_cat, expected_retry, msg in cases:
            with self.subTest(err_type=err_type):
                events = [{'type': 'error', 'error': {'type': err_type, 'message': msg}}]
                with self.assertRaises(ModelError) as caught:
                    await self._model(_sse_response(events)).generate(
                        ModelRequest('sse-err', ({'role': 'user', 'content': 'hi'},), ()))
                self.assertEqual(caught.exception.category, expected_cat)
                self.assertEqual(caught.exception.retryable, expected_retry)

    async def test_http_status_classification_parity(self):
        cases = [
            (401, 'authentication', False, {'error': {'type': 'authentication_error', 'message': 'nope'}}),
            (408, 'timeout', True, {'error': {'message': 'request timeout'}}),
            (413, 'context_limit', False, {'error': {'message': 'too large'}}),
            (429, 'rate_limit', True, {'error': {'type': 'rate_limit_error', 'message': 'rate'}}),
            (522, 'server', True, {'error': {'message': 'origin timed out'}}),
            (529, 'server', True, {'error': {'type': 'overloaded_error', 'message': 'overloaded'}}),
        ]
        for status, expected_cat, expected_retry, body in cases:
            with self.subTest(status=status):
                with self.assertRaises(ModelError) as caught:
                    await self._model(httpx.Response(status, json=body), stream=False).generate(
                        ModelRequest(f'http-{status}', ({'role': 'user', 'content': 'hi'},), ()))
                self.assertEqual(caught.exception.category, expected_cat)
                self.assertEqual(caught.exception.retryable, expected_retry)

    def test_meter_exempts_base64_images_in_user_and_tool_result_blocks(self):
        big_b64 = 'B' * 800_000
        messages = [
            {'role': 'user', 'content': {
                'text': 'inspect',
                'attachments': [{'projection': 'image', 'media_type': 'image/png', 'data': big_b64, 'artifact_id': 'a1'}],
            }},
            {'role': 'assistant', 'content': {'text': '', 'calls': [{'id': 't1', 'name': 'read_image', 'args': {}}]}},
            {'role': 'tool', 'content': {
                'call_id': 't1', 'state': 'succeeded',
                'result': {'ok': True, 'attachments': [
                    {'projection': 'image', 'media_type': 'image/png', 'data': big_b64, 'artifact_id': 'a2'},
                ]},
            }},
        ]
        tokens = AnthropicMeter().count(messages)
        # 2 images -> ~3200 opaque image allowance + small JSON text, nowhere near 400k base64 chars.
        self.assertGreaterEqual(tokens, 3200)
        self.assertLess(tokens, 5000)


if __name__ == '__main__':
    unittest.main()

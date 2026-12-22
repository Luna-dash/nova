"""Native protocol acceptance using isolated, local HTTP fixtures."""
from dataclasses import asdict, replace
import json
import unittest

import httpx

from nova.core.types import ModelRequest
from nova.model.anthropic import AnthropicConfig, AnthropicModel, AnthropicMeter, anthropic_projection
from nova.model.replay import replay_source


TOOL = {'name': 'echo', 'parameters': {'type': 'object', 'properties': {'text': {'type': 'string'}}}}


class AnthropicTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clients = []
        self.requests = []

    async def asyncTearDown(self):
        for client in self.clients:
            await client.aclose()

    def model(self, payload, *, stream=False):
        def handler(request):
            self.requests.append(request)
            if stream:
                text = ''.join('data: ' + json.dumps(e) + '\n\n' for e in payload)
                return httpx.Response(200, text=text, headers={'content-type': 'text/event-stream'})
            return httpx.Response(200, json=payload)
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.clients.append(client)
        config = AnthropicConfig(model='fixture-model', base_url='https://fixture.invalid/v1',
                                 parameters={'stream': stream})
        return AnthropicModel(config, client=client)

    async def test_nonstream_tool_round_trip_and_signed_replay(self):
        blocks = [{'type': 'thinking', 'thinking': 'fixture thought', 'signature': 'fixture-signature'},
                  {'type': 'text', 'text': 'using tool'},
                  {'type': 'tool_use', 'id': 'call-1', 'name': 'echo', 'input': {'text': 'hello'}}]
        model = self.model({'content': blocks, 'stop_reason': 'tool_use',
                            'usage': {'input_tokens': 12, 'output_tokens': 8}})
        request = ModelRequest('first', ({'role': 'system', 'content': 'be concise'},
                                        {'role': 'user', 'content': 'hello'}), (TOOL,))
        reply = await model.generate(request)
        self.assertEqual(reply.calls[0].args, {'text': 'hello'})
        self.assertEqual(reply.text, 'using tool')
        self.assertEqual(reply.usage['prompt_tokens'], 12)
        body = json.loads(self.requests[-1].content)
        self.assertEqual(body['system'], [{'type': 'text', 'text': 'be concise', 'cache_control': {'type': 'ephemeral'}}])
        self.assertEqual(body['tools'][0]['cache_control'], {'type': 'ephemeral'})
        self.assertEqual(body['messages'][-1]['content'][-1]['cache_control'], {'type': 'ephemeral'})
        self.assertEqual(body['tools'][0]['input_schema'], TOOL['parameters'])
        self.assertEqual(self.requests[-1].url.path, '/v1/messages')
        history = request.messages + ({'role': 'assistant', 'content': asdict(reply)},
                    {'role': 'tool', 'content': {'call_id': 'call-1', 'result': 'hello'}})
        wire = anthropic_projection(history, (TOOL,), source=replay_source(model.config))
        self.assertEqual(wire['messages'][-2]['content'], blocks)
        self.assertEqual(wire['messages'][-1]['content'][0]['tool_use_id'], 'call-1')
        other = replace(model.config, model='other')
        changed = anthropic_projection(history, source=replay_source(other))
        self.assertNotIn('thinking', [b['type'] for b in changed['messages'][-2]['content']])
        self.assertGreater(AnthropicMeter().count(history, (TOOL,)), 0)
        final = self.model({'content': [{'type': 'text', 'text': 'done'}], 'stop_reason': 'end_turn'})
        self.assertEqual((await final.generate(ModelRequest('second', history, (TOOL,)))).text, 'done')

    async def test_streamed_text_and_usage(self):
        events = [
            {'type': 'message_start', 'message': {'usage': {'input_tokens': 5}}},
            {'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'text', 'text': ''}},
            {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'text_delta', 'text': 'hello'}},
            {'type': 'content_block_stop', 'index': 0},
            {'type': 'message_delta', 'delta': {'stop_reason': 'end_turn'}, 'usage': {'output_tokens': 2}},
            {'type': 'message_stop'},
        ]
        model = self.model(events, stream=True)
        reply = await model.generate(ModelRequest('stream', ({'role': 'user', 'content': 'hello'},), ()))
        self.assertEqual(reply.text, 'hello')
        self.assertEqual(reply.usage['completion_tokens'], 2)
        self.assertTrue(json.loads(self.requests[-1].content)['stream'])

    async def test_images_follow_explicit_projection(self):
        from nova.model.protocols import protocol_for
        ref = {'projection': 'image', 'media_type': 'image/png', 'data': 'bG9jYWw='}
        history = ({'role': 'user', 'content': {'text': 'describe', 'attachments': [ref]}},)
        model = self.model({'content': [{'type': 'text', 'text': 'a fixture'}], 'stop_reason': 'end_turn'})
        await model.generate(ModelRequest('image', history, ()))
        parts = json.loads(self.requests[-1].content)['messages'][0]['content']
        self.assertEqual(parts[1]['source']['data'], ref['data'])
        self.assertEqual(parts[1]['source']['media_type'], 'image/png')
        self.assertIsInstance(protocol_for('anthropic_messages').meter(), AnthropicMeter)

    async def test_cancellation_closes_stream_and_borrows_client(self):
        import asyncio
        started, closed = asyncio.Event(), asyncio.Event()
        class WaitingStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b'data: {"type":"message_start","message":{}}\n\n'
                started.set()
                await asyncio.Event().wait()
            async def aclose(self):
                closed.set()
        client = httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, stream=WaitingStream())))
        self.clients.append(client)
        model = AnthropicModel(AnthropicConfig(model='fixture'), client=client)
        task = asyncio.create_task(model.generate(ModelRequest('cancel', (), ())))
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        await asyncio.wait_for(closed.wait(), 2)
        await model.aclose()
        self.assertFalse(client.is_closed)

    async def test_signed_state_survives_store_reopen(self):
        from pathlib import Path
        import tempfile
        from nova.core.controller import Controller
        from nova.store.sqlite import Store
        from nova.tools.registry import Registry
        block = {'type': 'thinking', 'thinking': 'local fixture', 'signature': 'opaque-fixture'}
        response = {'content': [block, {'type': 'text', 'text': 'done'}], 'stop_reason': 'end_turn'}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.db'
            with Store(path) as store:
                session = store.create_session(Path(tmp))
                controller = Controller(store, session, self.model(response), Registry())
                store.enqueue(session, 'first')
                await controller.drain()
                self.assertEqual(store.run(controller.last_run)['status'], 'completed')
            with Store(path) as store:
                controller = Controller(store, session, self.model(response), Registry())
                store.enqueue(session, 'second')
                await controller.drain()
                self.assertEqual(store.run(controller.last_run)['status'], 'completed')
                wire = json.loads(self.requests[-1].content)
                self.assertIn(block, wire['messages'][1]['content'])

    async def test_streamed_thinking_and_tool_round_trip(self):
        events = [
            {'type': 'message_start', 'message': {'content': [], 'usage': {'input_tokens': 9}}},
            {'type': 'content_block_start', 'index': 0,
             'content_block': {'type': 'thinking', 'thinking': '', 'signature': ''}},
            {'type': 'content_block_delta', 'index': 0,
             'delta': {'type': 'thinking_delta', 'thinking': 'consider'}},
            {'type': 'content_block_delta', 'index': 0,
             'delta': {'type': 'signature_delta', 'signature': 'local-signature'}},
            {'type': 'content_block_stop', 'index': 0},
            {'type': 'content_block_start', 'index': 1,
             'content_block': {'type': 'tool_use', 'id': 'local-call', 'name': 'echo', 'input': {}}},
            {'type': 'content_block_delta', 'index': 1,
             'delta': {'type': 'input_json_delta', 'partial_json': '{"text":"hello"}'}},
            {'type': 'content_block_stop', 'index': 1},
            {'type': 'message_delta', 'delta': {'stop_reason': 'tool_use'}, 'usage': {'output_tokens': 5}},
            {'type': 'message_stop'},
        ]
        model = self.model(events, stream=True)
        reply = await model.generate(ModelRequest('tool-stream', ({'role': 'user', 'content': 'echo'},), (TOOL,)))
        self.assertEqual(reply.calls[0].args, {'text': 'hello'})
        self.assertEqual(reply.metadata['reasoning_content'], 'consider')
        history = ({'role': 'assistant', 'content': asdict(reply)},
                   {'role': 'tool', 'content': {'call_id': 'local-call', 'result': 'hello'}})
        wire = anthropic_projection(history, source=replay_source(model.config))
        self.assertEqual(wire['messages'][0]['content'][0]['signature'], 'local-signature')
        self.assertEqual(wire['messages'][1]['content'][0]['tool_use_id'], 'local-call')

    async def test_prompt_cache_opt_out_unknown_events_and_error_classification(self):
        from nova.core.errors import ModelError
        from nova.model.stream_progress import observe_thinking
        # 1. prompt_cache=False omits cache_control
        client = httpx.AsyncClient(transport=httpx.MockTransport(
            lambda req: (self.requests.append(req) or httpx.Response(200, json={
                'content': [{'type': 'server_tool_use', 'id': 'srv-1'}, {'type': 'text', 'text': 'ok'}],
                'stop_reason': 'end_turn',
            }))))
        self.clients.append(client)
        cfg = AnthropicConfig(model='fixture-model', base_url='https://fixture.invalid/v1',
                              parameters={'stream': False, 'prompt_cache': False})
        reply = await AnthropicModel(cfg, client=client).generate(
            ModelRequest('nocache', ({'role': 'system', 'content': 'sys'}, {'role': 'user', 'content': 'hi'}), (TOOL,)))
        self.assertEqual(reply.text, 'ok')
        body = json.loads(self.requests[-1].content)
        self.assertNotIn('cache_control', body['system'][0])
        self.assertNotIn('cache_control', body['tools'][0])

        # 2. Unknown SSE event & unknown delta degrade gracefully; thinking_delta fires observe_thinking
        thoughts = []
        events = [
            {'type': 'message_start', 'message': {'content': [], 'usage': {'input_tokens': 4}}},
            {'type': 'future_extension_event', 'payload': {}},
            {'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'thinking', 'thinking': '', 'signature': ''}},
            {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'thinking_delta', 'thinking': 'step-1'}},
            {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'signature_delta', 'signature': 'sig'}},
            {'type': 'content_block_stop', 'index': 0},
            {'type': 'content_block_start', 'index': 1, 'content_block': {'type': 'text', 'text': ''}},
            {'type': 'content_block_delta', 'index': 1, 'delta': {'type': 'citations_delta', 'citation': {}}},
            {'type': 'content_block_delta', 'index': 1, 'delta': {'type': 'text_delta', 'text': 'answer'}},
            {'type': 'content_block_stop', 'index': 1},
            {'type': 'message_delta', 'delta': {'stop_reason': 'end_turn'}, 'usage': {'output_tokens': 3}},
            {'type': 'message_stop'},
        ]
        with observe_thinking(thoughts.append):
            sreply = await self.model(events, stream=True).generate(ModelRequest('s', ({'role': 'user', 'content': 'q'},), ()))
        self.assertEqual(sreply.text, 'answer')
        self.assertEqual(thoughts, ['step-1'])

        # 3. Structured HTTP error classification (context_limit vs request vs server 524)
        for status, payload, expected_cat, expected_retry in [
            (400, {'error': {'type': 'invalid_request_error', 'message': 'prompt is too long: 210000 tokens'}}, 'context_limit', False),
            (400, {'error': {'type': 'invalid_request_error', 'message': 'bad param'}}, 'request', False),
            (524, {'error': {'type': 'timeout', 'message': 'edge timeout'}}, 'server', True),
        ]:
            err_client = httpx.AsyncClient(transport=httpx.MockTransport(
                lambda _req, s=status, p=payload: httpx.Response(s, json=p)))
            self.clients.append(err_client)
            err_model = AnthropicModel(AnthropicConfig(model='fixture', base_url='https://fixture.invalid/v1',
                                                       parameters={'stream': False}), client=err_client)
            with self.assertRaises(ModelError) as exc:
                await err_model.generate(ModelRequest('e', ({'role': 'user', 'content': 'q'},), ()))
            self.assertEqual(exc.exception.category, expected_cat)
            self.assertEqual(exc.exception.retryable, expected_retry)


class AnthropicConfigTests(unittest.TestCase):
    def test_profile_factory_and_independent_compaction_limit(self):
        from nova.model.profiles import parse_model_config
        from nova.model.resolve import resolve_model
        from nova.model.adapters import transport_config
        data = {'selection': {'main': 'local'},
                'channels': {'local': {'driver': 'manual',
                    'base_url': 'https://local.invalid/v1'}},
                'models': {'local': {'channel': 'local', 'model_id': 'local', 'protocol': 'anthropic_messages',
                    'context_window': 20000, 'max_tokens': 4096,
                    'parameters': {'stream': False, 'thinking_budget': 1024}}}}
        config = parse_model_config(data)
        spec = resolve_model(config)
        self.assertIsInstance(transport_config(spec), AnthropicConfig)
        self.assertEqual(spec.output_reserve, 4096)
        self.assertEqual(resolve_model(config, 'local', purpose='compaction').max_tokens, 4096)
        data['compaction'] = {'max_tokens': 2048, 'output_reserve': 2048}
        compact = resolve_model(parse_model_config(data), 'local', purpose='compaction')
        self.assertEqual(compact.max_tokens, 2048)

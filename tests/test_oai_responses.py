"""Responses wire tests use local HTTP fixtures only; no provider is contacted."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path

import httpx
from openai import AsyncOpenAI

from nova.core.controller import Controller
from nova.core.types import ModelRequest
from nova.model.oai_chat import ModelError, OAIChatConfig, OAIChatModel
from nova.model.oai_responses import OAIResponsesConfig, OAIResponsesModel, messages_for_responses
from nova.model.context_optimizer import ContextOptimizer, prepare_model_request
from nova.store.sqlite import Store
from nova.tools.registry import Registry, Tool


def message(text):
    return {'id': 'msg_' + text, 'type': 'message', 'role': 'assistant', 'status': 'completed',
            'content': [{'type': 'output_text', 'text': text}]}


def call(item_id, call_id, name='effect', arguments='{}', status='completed'):
    return {'id': item_id, 'type': 'function_call', 'call_id': call_id,
            'name': name, 'arguments': arguments, 'status': status}


def terminal(kind='completed', output=(), reason=None):
    value = {'id': 'resp_fixture', 'status': kind, 'output': list(output),
             'usage': {'input_tokens': 7, 'output_tokens': 3, 'total_tokens': 10}}
    if reason is not None:
        value['incomplete_details'] = {'reason': reason}
    return {'type': 'response.' + kind, 'response': value}


class BytesStream(httpx.AsyncByteStream):
    def __init__(self, events, *, error=None, wait=False):
        self.events, self.error, self.wait = events, error, wait
        self.closed = False
        self.waiting = asyncio.Event()

    async def __aiter__(self):
        for event in self.events:
            yield ('data: ' + json.dumps(event) + '\n\n').encode()
        if self.error:
            raise self.error
        if self.wait:
            self.waiting.set()
            await asyncio.Event().wait()
        else:
            yield b'data: [DONE]\n\n'

    async def aclose(self):
        self.closed = True


class OAIResponsesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clients = []
        self.requests = []

    async def asyncTearDown(self):
        for client in self.clients:
            await client.close()

    def model(self, *streams):
        pending = iter(streams)

        async def handle(request):
            self.requests.append(json.loads(request.content))
            return httpx.Response(200, stream=next(pending),
                                  headers={'content-type': 'text/event-stream'})

        client = AsyncOpenAI(api_key='local-test-not-a-key', base_url='https://local.invalid/v1',
                             max_retries=0,
                             http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)))
        self.clients.append(client)
        return OAIResponsesModel(OAIResponsesConfig(model='local-test'), client=client)

    async def test_text_reasoning_usage_and_request_projection(self):
        stream = BytesStream([
            {'type': 'response.output_text.delta', 'delta': 'hel'},
            {'type': 'response.output_text.delta', 'delta': 'lo'},
            {'type': 'response.reasoning_summary_text.delta', 'delta': 'private summary'},
            terminal(output=[message('hello')]),
        ])
        model = self.model(stream)
        model.config = OAIResponsesConfig(model='local-test', max_tokens=123,
                                          parameters={'reasoning_effort': 'low'})
        reply = await model.generate(ModelRequest('r', ({'role': 'user', 'content': 'hi'},), ()))
        self.assertEqual(reply.text, 'hello')
        self.assertEqual(reply.usage['total_tokens'], 10)
        self.assertEqual(reply.metadata['reasoning_content'], 'private summary')
        self.assertEqual(reply.metadata['finish_reason'], 'stop')
        body = self.requests[0]
        self.assertEqual(body['max_output_tokens'], 123)
        self.assertEqual(body['reasoning'], {'effort': 'low'})
        self.assertNotIn('max_tokens', body)
        self.assertNotIn('reasoning_effort', body)
        self.assertTrue(stream.closed)

    async def test_optional_tool_fields_remain_optional_on_wire(self):
        tool = {'name': 'worker', 'parameters': {
            'type': 'object', 'properties': {
                'task': {'type': 'string'},
                'write_paths': {'type': 'array', 'items': {'type': 'string'}}},
            'required': ['task'], 'additionalProperties': False}}
        model = self.model(BytesStream([terminal(output=[message('ok')])]))
        await model.generate(ModelRequest('r', (), (tool,)))
        wire = self.requests[-1]['tools'][0]
        self.assertIs(wire['strict'], False)
        self.assertEqual(wire['parameters'], tool['parameters'])
        self.assertEqual(tool['parameters']['required'], ['task'])

    async def test_session_cache_key_is_stable_and_scoped(self):
        async def send(request):
            await self.model(BytesStream([terminal(output=[message('ok')])])).generate(request)
            return self.requests[-1]

        first = await send(ModelRequest('request-1', (), (), session_id='session-a'))
        second = await send(prepare_model_request(ModelRequest('request-2', (
            {'role': 'user', 'content': 'new turn'},), (), session_id='session-a')))
        other = await send(ModelRequest('request-3', (), (), session_id='session-b'))
        unscoped = await send(ModelRequest('request-4', (), ()))
        key = first['prompt_cache_key']
        self.assertTrue(key.startswith('nova-'))
        self.assertLessEqual(len(key), 64)
        self.assertNotIn('session-a', key)
        self.assertEqual(key, second['prompt_cache_key'])
        self.assertNotEqual(key, other['prompt_cache_key'])
        self.assertNotIn('prompt_cache_key', unscoped)
        self.assertFalse(first['store'])

    async def test_controller_cache_key_survives_runs_and_store_reopen(self):
        def model():
            return self.model(*(BytesStream([terminal(output=[message('ok')])])
                                for _ in range(2)))

        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'cache.sqlite3'
            with Store(path) as store:
                session = store.create_session(root)
                controller = Controller(store, session, model(), Registry())
                for text in ('first task', 'second task'):
                    store.enqueue(session, text)
                    await controller.drain()
                    self.assertEqual(store.run(controller.last_run)['status'], 'completed')
            with Store(path) as store:
                controller = Controller(store, session, model(), Registry())
                store.enqueue(session, 'after reopen')
                await controller.drain()
                self.assertEqual(store.run(controller.last_run)['status'], 'completed')
                other = store.create_session(root)
                controller = Controller(store, other, model(), Registry())
                store.enqueue(other, 'different session')
                await controller.drain()
        keys = [body.get('prompt_cache_key') for body in self.requests]
        self.assertEqual(len(keys), 4)
        self.assertIsNotNone(keys[0])
        self.assertEqual(keys[:3], [keys[0]] * 3)
        self.assertNotEqual(keys[0], keys[3])

    async def test_prepared_request_is_sent_without_a_second_projection(self):
        class CountingOptimizer(ContextOptimizer):
            def __init__(self):
                super().__init__(tool_result_view='compact')
                self.calls = 0

            def prepare(self, messages):
                self.calls += 1
                return super().prepare(messages)

        optimizer = CountingOptimizer()
        model = self.model(BytesStream([terminal(output=[message('ok')])]))
        history = (
            {'role': 'assistant', 'content': {'text': '', 'calls': [
                {'id': 'call-1', 'name': 'effect', 'args': {}}]}},
            {'role': 'tool', 'content': {'call_id': 'call-1', 'state': 'succeeded',
                                         'result': {'text': 'hello', 'n': 2}}},
            {'role': 'user', 'content': 'next'},
        )
        prepared = prepare_model_request(ModelRequest('r', history, ()), optimizer=optimizer)
        await model.generate(prepared)
        self.assertEqual(optimizer.calls, 1)
        self.assertEqual(self.requests[0]['input'],
                         messages_for_responses(prepared.messages, 'off'))
        self.assertEqual(prepared.context_projection['phase'], 'final_request')

    async def test_two_tool_calls_round_trip_and_no_replay(self):
        first = BytesStream([terminal(output=[
            call('fc_a', 'call_a', arguments='{"n":1}'),
            call('fc_b', 'call_b', arguments='{"n":2}'),
        ])])
        second = BytesStream([terminal(output=[message('done')])])
        model = self.model(first, second)
        effects = []

        async def effect(args, context):
            effects.append(args['n'])
            return {'echo': args['n']}

        with tempfile.TemporaryDirectory() as root, Store(Path(root) / 'state.db') as store:
            session = store.create_session(root)
            controller = Controller(store, session, model, Registry([
                Tool('effect', effect, schema={'type': 'object', 'properties': {'n': {'type': 'integer'}}}),
            ]))
            controller.send('go')
            await controller.drain()
            self.assertEqual(effects, [1, 2])
        self.assertEqual(len(self.requests), 2)
        replay = [item for item in self.requests[1]['input']
                  if item.get('type') in ('function_call', 'function_call_output')]
        self.assertEqual([(item['type'], item['call_id']) for item in replay], [
            ('function_call', 'call_a'), ('function_call', 'call_b'),
            ('function_call_output', 'call_a'), ('function_call_output', 'call_b'),
        ])
        results = [json.loads(item['output']) for item in replay[2:]]
        self.assertEqual([item['result'] for item in results], [{'echo': 1}, {'echo': 2}])
        self.assertTrue(all(item['state'] == 'succeeded' for item in results))
        self.assertEqual(self.requests[0]['tools'][0]['type'], 'function')
        self.assertNotIn('version', self.requests[0]['tools'][0])

    async def test_incomplete_tool_call_is_never_executed(self):
        stream = BytesStream([terminal('incomplete', [call('fc_a', 'call_a')], 'max_output_tokens')])
        model = self.model(stream)
        effects = []

        async def effect(args, context):
            effects.append(args)
            return {}

        with tempfile.TemporaryDirectory() as root, Store(Path(root) / 'state.db') as store:
            session = store.create_session(root)
            controller = Controller(store, session, model, Registry([Tool('effect', effect)]))
            controller.send('go')
            await controller.drain()
            self.assertEqual(store.run(controller.last_run)['status'], 'failed')
            self.assertEqual(effects, [])
        self.assertTrue(stream.closed)

    async def test_incomplete_text_and_other_failed_status_are_errors(self):
        stream = BytesStream([
            {'type': 'response.output_text.delta', 'delta': 'partial'},
            terminal('incomplete', [message('partial')], 'max_output_tokens'),
        ])
        with self.assertRaises(ModelError) as caught:
            await self.model(stream).generate(ModelRequest('r', (), ()))
        self.assertEqual(caught.exception.category, 'output_limit')
        self.assertEqual(caught.exception.diagnostics['finish_reason'], 'max_output_tokens')
        for kind in ('failed', 'cancelled'):
            with self.subTest(kind=kind):
                with self.assertRaises(ModelError):
                    await self.model(BytesStream([terminal(kind)])).generate(ModelRequest('r', (), ()))

    async def test_bad_arguments_and_invalid_call_identity_do_not_execute(self):
        bad = BytesStream([terminal(output=[call('fc_a', 'call_a', arguments='{')])])
        reply = await self.model(bad).generate(ModelRequest('r', (), ()))
        self.assertEqual(len(reply.calls), 1)
        self.assertEqual(reply.calls[0].raw_arguments, '{')
        self.assertTrue(reply.calls[0].parse_error)
        invalid_calls = [
            [call('fc_a', 'same'), call('fc_b', 'same')],
            [call('fc_a', 'call_a', name=None)],
            [call('fc_a', 'call_a', name='bad name')],
            [call('fc_a', 'call_a', arguments='x' * 100001)],
            [call('fc_a', 'call_a', status='in_progress')],
        ]
        for output in invalid_calls:
            with self.subTest(output=str(output)[:120]):
                with self.assertRaises(ModelError):
                    await self.model(BytesStream([terminal(output=output)])).generate(ModelRequest('r', (), ()))

    async def test_missing_terminal_and_transport_failure_close_stream(self):
        for stream in (BytesStream([{'type': 'response.output_text.delta', 'delta': 'orphan'}]),
                       BytesStream([], error=httpx.ReadError('fixture disconnect'))):
            with self.subTest(error=stream.error is not None):
                with self.assertRaises(ModelError):
                    await self.model(stream).generate(ModelRequest('r', (), ()))
                self.assertTrue(stream.closed)

    async def test_timeout_closes_stream(self):
        stream = BytesStream([], error=httpx.ReadTimeout("idle"))
        model = self.model(stream)
        model.config = OAIResponsesConfig(model='local-test', read_timeout=0.1)
        with self.assertRaises(ModelError) as caught:
            await model.generate(ModelRequest('r', (), ()))
        self.assertEqual(caught.exception.category, 'timeout')
        self.assertTrue(stream.closed)

    async def test_cancel_closes_stream_without_exposing_partial_calls(self):
        stream = BytesStream([
            {'type': 'response.function_call_arguments.delta', 'item_id': 'item', 'delta': '{"n":'}
        ], wait=True)
        task = asyncio.create_task(self.model(stream).generate(ModelRequest('r', (), ())))
        await asyncio.wait_for(stream.waiting.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(stream.closed)

    async def test_context_meter_uses_actual_history_and_tool_wire_projection(self):
        from nova.model.adapters import context_meter
        model = self.model(BytesStream([terminal(output=[message('done')])]))
        messages = (
            {'role': 'system', 'content': 'system rules'},
            {'role': 'assistant', 'content': {'text': '', 'calls': [
                {'id': 'call_1', 'name': 'effect', 'args': {'n': 1}}]}},
            {'role': 'tool', 'content': {'call_id': 'call_1', 'ok': True, 'text': 'result'}},
        )
        tools = ({'name': 'effect', 'description': 'test effect',
                  'parameters': {'type': 'object', 'properties': {'n': {'type': 'integer'}}}},)
        await model.generate(ModelRequest('r', messages, tools))
        from nova.context.metering import estimate_json_tokens
        wire = self.requests[-1]
        projection = {'input': wire['input'], 'tools': wire['tools']}
        expected = estimate_json_tokens(projection, protocol='oai_responses')
        meter = context_meter(model.config)
        self.assertEqual(meter.count(messages, tools), expected)

    async def test_http_error_is_not_retried_or_replayed(self):
        requests = []

        async def handle(request):
            requests.append(request)
            return httpx.Response(429, json={'error': {'message': 'local rate limit'}}, request=request)

        client = AsyncOpenAI(api_key='local-test-not-a-key', base_url='https://local.invalid/v1',
                             max_retries=0, http_client=httpx.AsyncClient(
                                 transport=httpx.MockTransport(handle)))
        self.clients.append(client)
        model = OAIResponsesModel(OAIResponsesConfig(model='local-test'), client=client)
        with self.assertRaises(ModelError) as caught:
            await model.generate(ModelRequest('r', (), ()))
        self.assertEqual(caught.exception.category, 'rate_limit')
        self.assertEqual(len(requests), 1)

    async def test_usage_aliases_missing_usage_and_cancelled_terminal(self):
        terminal = {'id': 'r', 'object': 'response', 'model': 'local-test', 'status': 'completed',
                    'output': [message('done')], 'usage': {'input_tokens': 3, 'output_tokens': 2,
                                                          'total_tokens': 5}}
        reply = await self.model(BytesStream([{'type': 'response.completed', 'response': terminal}])).generate(
            ModelRequest('r', (), ()))
        self.assertEqual(reply.usage['prompt_tokens'], 3)
        self.assertEqual(reply.usage['completion_tokens'], 2)
        self.assertEqual(reply.metadata['provider_finish_reason'], 'completed')

        missing = dict(terminal)
        missing.pop('usage')
        reply = await self.model(BytesStream([{'type': 'response.completed', 'response': missing}])).generate(
            ModelRequest('r', (), ()))
        self.assertEqual(reply.usage, {})

        cancelled = dict(missing, status='cancelled')
        with self.assertRaises(ModelError):
            await self.model(BytesStream([{'type': 'response.cancelled', 'response': cancelled}])).generate(
                ModelRequest('r', (), ()))

    def test_main_and_worker_protocol_dispatch_is_independent(self):
        from dataclasses import replace
        from types import SimpleNamespace
        from nova.model.adapters import make_adapter, worker_spec
        from dataclasses import asdict
        from model_fixture import resolved
        base = worker_spec({'resolved': asdict(replace(resolved(), max_tokens=64))})
        for main_protocol, worker_protocol in [('oai_chat', 'oai_responses'),
                                               ('oai_responses', 'oai_chat')]:
            main = make_adapter(replace(base, protocol=main_protocol, model_id='main-model'),
                                client=SimpleNamespace())
            worker = make_adapter(replace(base, protocol=worker_protocol, model_id='worker-model',
                                          max_tokens=32), client=SimpleNamespace())
            self.assertEqual(type(main).__name__, {'oai_chat': 'OAIChatModel',
                                                  'oai_responses': 'OAIResponsesModel'}[main_protocol])
            self.assertEqual(type(worker).__name__, {'oai_chat': 'OAIChatModel',
                                                    'oai_responses': 'OAIResponsesModel'}[worker_protocol])
            self.assertEqual((main.config.model, worker.config.model), ('main-model', 'worker-model'))
            self.assertEqual((main.config.max_tokens, worker.config.max_tokens), (64, 32))

    async def test_tool_history_reopen_crosses_both_protocols_without_replay(self):
        effects = []
        async def effect(args, ctx):
            effects.append(args['n'])
            return {'n': args['n']}
        tools = Registry([Tool('effect', effect, schema={'type': 'object',
            'properties': {'n': {'type': 'integer'}}, 'required': ['n']})])

        def chunk(delta=None, finish=None):
            return {'id': 'chat-test', 'object': 'chat.completion.chunk', 'created': 0,
                    'model': 'local-test', 'choices': [{'index': 0, 'delta': delta or {},
                                                        'finish_reason': finish}]}
        created_streams = []
        def text_stream(text):
            stream = BytesStream([chunk({'content': text}, 'stop'),
                {'id': 'chat-test', 'choices': [], 'usage': {
                    'prompt_tokens': 3, 'completion_tokens': 2, 'total_tokens': 5}}])
            created_streams.append(stream)
            return stream
        raw = '{"n": 1}'
        first = BytesStream([chunk({'tool_calls': [{'index': 0, 'id': 'call-r',
            'type': 'function', 'function': {'name': 'effect', 'arguments': raw}}]}),
            chunk(finish='tool_calls')])
        created_streams.append(first)
        chat_streams = [first, text_stream('chat before reopen')]
        chat_requests = []
        async def chat_handler(request):
            chat_requests.append(json.loads(request.content))
            return httpx.Response(200, stream=chat_streams.pop(0))
        def chat_model(streams=None):
            if streams is not None:
                chat_streams.extend(streams)
            client = AsyncOpenAI(api_key='test-main-key', base_url='https://local.invalid/v1',
                max_retries=0, http_client=httpx.AsyncClient(transport=httpx.MockTransport(chat_handler)))
            self.clients.append(client)
            return OAIChatModel(OAIChatConfig(model='local-test'), client=client)

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.db'
            with Store(path) as store:
                session = store.create_session(Path(tmp))
                controller = Controller(store, session, chat_model(), tools)
                store.enqueue(session, 'go')
                await controller.drain()
                chat_run = controller.last_run
                self.assertEqual(store.run(chat_run)['status'], 'completed')
                self.assertEqual(effects, [1])
                history = store.messages(chat_run)
                self.assertTrue(any(m['role'] == 'tool' for m in history))

            with Store(path) as reopened:
                responses = self.model(BytesStream([terminal(output=[message('responses middle')])]))
                controller = Controller(reopened, session, responses, tools)
                reopened.enqueue(session, 'middle')
                await controller.drain()
                responses_run = controller.last_run
                self.assertEqual(reopened.run(responses_run)['status'], 'completed')
                self.assertTrue(reopened.messages(responses_run))
                wire = self.requests[-1]['input']
                calls = [item for item in wire if item.get('type') == 'function_call']
                results = [item for item in wire if item.get('type') == 'function_call_output']
                self.assertEqual(len(calls), 1)
                self.assertEqual(len(results), 1)
                self.assertEqual(calls[0]['call_id'], results[0]['call_id'])
                self.assertEqual(calls[0]['call_id'], 'call-r')
                self.assertEqual(calls[0]['arguments'], raw)
                self.assertEqual(effects, [1])

            with Store(path) as final_store:
                final_chat = chat_model([text_stream('chat after reopen')])
                controller = Controller(final_store, session, final_chat, tools)
                final_store.enqueue(session, 'after')
                await controller.drain()
                final_run = controller.last_run
                self.assertEqual(final_store.run(final_run)['status'], 'completed')
                final_history = final_store.messages(final_run)
                self.assertEqual(final_history[-1]['content']['text'], 'chat after reopen')
                wire = chat_requests[-1]['messages']
                assistant = next(item for item in wire if item['role'] == 'assistant'
                                 and item.get('tool_calls'))
                result = next(item for item in wire if item['role'] == 'tool')
                self.assertEqual(assistant['tool_calls'][0]['id'], 'call-r')
                self.assertEqual(assistant['tool_calls'][0]['function']['arguments'], raw)
                self.assertEqual(result['tool_call_id'], 'call-r')
                self.assertTrue(any(item.get('content') == 'responses middle' for item in wire))
                self.assertEqual(effects, [1])
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(len(chat_requests), 3)
        self.assertFalse(chat_streams)
        self.assertTrue(all(stream.closed for stream in created_streams))

"""Normal compatibility round trips, using local HTTP fixtures only."""
from dataclasses import asdict
import json
import unittest

import httpx
from openai import AsyncOpenAI

from pathlib import Path
import tempfile

from nova.core.controller import Controller
from nova.store.sqlite import Store
from nova.tools.registry import Registry
from nova.core.types import ModelRequest
from nova.model.oai_chat import OAIChatConfig, OAIChatModel
from nova.model.oai_responses import OAIResponsesConfig, OAIResponsesModel, messages_for_responses
from nova.model.replay import replay_source


class OAICompatibilityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clients = []
        self.requests = []

    async def asyncTearDown(self):
        for client in self.clients:
            await client.close()

    def client(self, response):
        def handler(request):
            self.requests.append(json.loads(request.content))
            return httpx.Response(200, json=response)
        client = AsyncOpenAI(api_key='local-fixture', base_url='https://local.invalid/v1',
            max_retries=0, http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        self.clients.append(client)
        return client

    async def test_chat_nonstream_developer_and_reasoning_alias(self):
        response = {'id': 'chat-local', 'object': 'chat.completion', 'created': 1, 'model': 'local',
            'choices': [{'index': 0, 'finish_reason': 'stop', 'message': {
                'role': 'assistant', 'content': 'hello', 'reasoning': 'local summary'}}],
            'usage': {'prompt_tokens': 4, 'completion_tokens': 3, 'total_tokens': 7}}
        model = OAIChatModel(OAIChatConfig(model='local', max_tokens=20, parameters={
            'stream': False, 'system_role': 'developer', 'reasoning_field': 'reasoning',
            'output_field': 'max_completion_tokens'}), client=self.client(response))
        reply = await model.generate(ModelRequest('one', ({'role': 'system', 'content': 'Be helpful'},), ()))
        self.assertEqual(reply.text, 'hello')
        self.assertEqual(reply.metadata['reasoning_content'], 'local summary')
        body = self.requests[-1]
        self.assertFalse(body['stream'])
        self.assertNotIn('stream_options', body)
        self.assertEqual(body['max_completion_tokens'], 20)
        self.assertEqual(body['messages'][0]['role'], 'developer')

    async def test_chat_nonstream_tool_round_trip_and_replay_opt_out(self):
        response = {'id': 'chat-local', 'object': 'chat.completion', 'created': 1, 'model': 'local',
            'choices': [{'index': 0, 'finish_reason': 'tool_calls', 'message': {
                'role': 'assistant', 'content': None, 'reasoning_content': 'summary',
                'tool_calls': [{'id': 'call-local', 'type': 'function', 'function': {
                    'name': 'echo', 'arguments': '{"text":"hello"}'}}]}}]}
        model = OAIChatModel(OAIChatConfig(model='local', parameters={
            'stream': False, 'reasoning_replay': False}), client=self.client(response))
        reply = await model.generate(ModelRequest('one', ({'role': 'user', 'content': 'hello'},), ()))
        self.assertEqual(reply.calls[0].args, {'text': 'hello'})
        await model.generate(ModelRequest('two', ({'role': 'assistant', 'content': asdict(reply)},
            {'role': 'tool', 'content': {'call_id': 'call-local', 'result': 'hello'}}), ()))
        self.assertNotIn('reasoning_content', self.requests[-1]['messages'][0])
        self.assertEqual(self.requests[-1]['messages'][1]['tool_call_id'], 'call-local')

    async def test_responses_nonstream_preserves_native_state_and_options(self):
        reasoning = {'id': 'rs-local', 'type': 'reasoning', 'summary': [],
                     'encrypted_content': 'opaque-fixture'}
        response = {'id': 'resp-local', 'object': 'response', 'created_at': 1,
            'status': 'completed', 'model': 'local', 'output': [reasoning,
                {'id': 'fc-local', 'type': 'function_call', 'call_id': 'call-local',
                 'name': 'echo', 'arguments': '{"text":"hello"}'}],
            'usage': {'input_tokens': 4, 'output_tokens': 3, 'total_tokens': 7}}
        config = OAIResponsesConfig(model='local', parameters={'stream': False,
            'store': False, 'reasoning_summary': 'auto'})
        model = OAIResponsesModel(config, client=self.client(response))
        reply = await model.generate(ModelRequest('one', ({'role': 'user', 'content': 'hello'},), ()))
        self.assertEqual(reply.calls[0].args, {'text': 'hello'})
        body = self.requests[-1]
        self.assertFalse(body['stream'])
        self.assertFalse(body['store'])
        self.assertEqual(body['reasoning'], {'summary': 'auto'})
        self.assertIn('reasoning.encrypted_content', body['include'])
        history = ({'role': 'assistant', 'content': json.loads(json.dumps(asdict(reply)))},
                   {'role': 'tool', 'content': {'call_id': 'call-local', 'result': 'hello'}})
        await model.generate(ModelRequest('two', history, ()))
        self.assertEqual(self.requests[-1]['input'][0], reasoning)
        self.assertEqual(self.requests[-1]['input'][1]['type'], 'function_call')
        self.assertEqual(self.requests[-1]['input'][2]['type'], 'function_call_output')
        other = OAIResponsesConfig(model='other', base_url='https://local.invalid/v1')
        wire = messages_for_responses(history, source=replay_source(other))
        self.assertFalse(any(item.get('type') == 'reasoning' for item in wire))
        wire = messages_for_responses(history, source=replay_source(config, model.client), replay=False)
        self.assertFalse(any(item.get('type') == 'reasoning' for item in wire))


    async def test_responses_native_state_survives_store_reopen(self):
        reasoning = {'id': 'rs-persist', 'type': 'reasoning', 'summary': [],
                     'encrypted_content': 'opaque-local-state'}
        response = {'id': 'resp-persist', 'object': 'response', 'created_at': 1,
            'status': 'completed', 'model': 'local', 'output': [reasoning,
                {'id': 'msg-persist', 'type': 'message', 'role': 'assistant',
                 'status': 'completed', 'content': [{'type': 'output_text', 'text': 'done'}]}]}
        config = OAIResponsesConfig(model='local', parameters={'stream': False})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.db'
            with Store(path) as store:
                session = store.create_session(Path(tmp))
                model = OAIResponsesModel(config, client=self.client(response))
                controller = Controller(store, session, model, Registry())
                store.enqueue(session, 'first')
                await controller.drain()
                self.assertEqual(store.run(controller.last_run)['status'], 'completed')
            with Store(path) as store:
                model = OAIResponsesModel(config, client=self.client(response))
                controller = Controller(store, session, model, Registry())
                store.enqueue(session, 'second')
                await controller.drain()
                self.assertEqual(store.run(controller.last_run)['status'], 'completed')
                self.assertIn(reasoning, self.requests[-1]['input'])
                self.assertEqual(store.messages(controller.last_run)[-1]['content']['text'], 'done')


if __name__ == '__main__':
    unittest.main()

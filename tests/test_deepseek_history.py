"""DeepSeek-compatible Chat history; local HTTP only, no provider credentials."""
import copy
import json
import unittest
from dataclasses import asdict

import httpx
from openai import AsyncOpenAI

from nova.context.metering import estimate_json_tokens

from nova.core.types import ModelRequest
from nova.model.adapters import context_meter
from nova.model.oai_chat import OAIChatConfig, OAIChatModel, messages_for_chat
from nova.model.profiles import ModelConfigError, parse_model_config
from test_model_profiles import config_data


class DeepSeekHistoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests = []
        self.replies = []
        async def handler(request):
            self.requests.append(json.loads(request.content))
            message = self.replies.pop(0)
            return httpx.Response(200, json={'id': 'chat', 'object': 'chat.completion',
                'created': 1, 'model': 'alias', 'choices': [{'index': 0,
                'message': message, 'finish_reason': 'tool_calls' if message.get('tool_calls') else 'stop'}]})
        self.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.client = AsyncOpenAI(api_key='fixture', base_url='https://fixture.invalid/v1',
                                    http_client=self.http, max_retries=0)

    async def asyncTearDown(self):
        await self.client.close()

    def model(self, **parameters):
        return OAIChatModel(OAIChatConfig('alias', 'https://fixture.invalid/v1',
            parameters={'stream': False, **parameters}), client=self.client)

    async def test_placeholder_for_missing_history_keeps_real_and_empty_reasoning(self):
        model = self.model(thinking={'type': 'enabled'}, reasoning_placeholder='...')
        messages = [
            {'role': 'assistant', 'content': {'text': 'legacy'}},
            {'role': 'user', 'content': 'next'},
            {'role': 'assistant', 'content': {'text': 'real', 'metadata': {'reasoning_content': 'REAL'}}},
            {'role': 'assistant', 'content': {'text': 'empty', 'metadata': {'reasoning_content': ''}}},
        ]
        original = copy.deepcopy(messages)
        self.replies.append({'role': 'assistant', 'content': 'done'})
        await model.generate(ModelRequest('r', tuple(messages), ()))
        projected = [m for m in self.requests[-1]['messages'] if m['role'] == 'assistant']
        self.assertEqual([m.get('reasoning_content') for m in projected], ['...', 'REAL', ''])
        self.assertEqual(messages, original)

    async def test_new_reply_reasoning_is_scoped_to_endpoint_and_model(self):
        model = self.model()
        self.replies.append({'role': 'assistant', 'content': 'answer', 'reasoning_content': 'PRIVATE'})
        reply = await model.generate(ModelRequest('r', (), ()))
        history = ({'role': 'assistant', 'content': asdict(reply)},)
        for target, expected in [(model, 'PRIVATE'),
            (self.model(reasoning_replay=False), None),
            (OAIChatModel(OAIChatConfig('other', 'https://fixture.invalid/v1',
                 parameters={'stream': False}), client=self.client), None)]:
            self.replies.append({'role': 'assistant', 'content': 'done'})
            await target.generate(ModelRequest('r', history, ()))
            self.assertEqual(self.requests[-1]['messages'][0].get('reasoning_content'), expected)
        # Endpoint path is part of replay identity, even on the same gateway host.
        foreign = OAIChatConfig('alias', 'https://fixture.invalid/other',
            parameters={'stream': False})
        from nova.model.replay import replay_source
        projected = messages_for_chat(history, source=replay_source(foreign))
        self.assertNotIn('reasoning_content', projected[0])

    async def test_empty_reasoning_round_trip_is_not_lost(self):
        model = self.model()
        self.replies.append({'role': 'assistant', 'content': 'answer', 'reasoning_content': ''})
        reply = await model.generate(ModelRequest('r', (), ()))
        self.assertIn('reasoning_content', reply.metadata)
        self.replies.append({'role': 'assistant', 'content': 'done'})
        await model.generate(ModelRequest('r', ({'role': 'assistant', 'content': asdict(reply)},), ()))
        self.assertEqual(self.requests[-1]['messages'][0]['reasoning_content'], '')

    async def test_multiple_tool_steps_and_next_user_keep_all_reasoning(self):
        model = self.model(thinking={'type': 'enabled'}, reasoning_effort='high')
        tools = ({'name': 'lookup', 'description': '', 'parameters': {'type': 'object'}},)
        history = [{'role': 'user', 'content': 'first'}]
        for i in range(2):
            call = {'id': f'c{i}', 'type': 'function',
                    'function': {'name': 'lookup', 'arguments': '{}'}}
            self.replies.append({'role': 'assistant', 'content': None,
                                 'reasoning_content': f'think{i}', 'tool_calls': [call]})
            reply = await model.generate(ModelRequest('r', tuple(history), tools))
            history.append({'role': 'assistant', 'content': asdict(reply)})
            history.append({'role': 'tool', 'content': {'call_id': f'c{i}', 'value': {'ok': True}}})
        self.replies.append({'role': 'assistant', 'content': 'answer', 'reasoning_content': 'final thought'})
        reply = await model.generate(ModelRequest('r', tuple(history), tools))
        history.extend([{'role': 'assistant', 'content': asdict(reply)}, {'role': 'user', 'content': 'second'}])
        self.replies.append({'role': 'assistant', 'content': 'done'})
        await model.generate(ModelRequest('r', tuple(history), tools))
        assistants = [m for m in self.requests[-1]['messages'] if m['role'] == 'assistant']
        self.assertEqual([m['reasoning_content'] for m in assistants], ['think0', 'think1', 'final thought'])
        self.assertEqual(self.requests[-1]['thinking'], {'type': 'enabled'})
        self.assertEqual(self.requests[-1]['reasoning_effort'], 'high')

    async def test_meter_matches_replay_off_and_placeholder_wire_projection(self):
        messages = ({'role': 'assistant', 'content': {'text': 'answer',
                     'metadata': {'reasoning_content': 'x' * 3000}}},
                    {'role': 'assistant', 'content': {'text': 'legacy'}})
        model = self.model(reasoning_replay=False)
        self.replies.append({'role': 'assistant', 'content': 'done'})
        await model.generate(ModelRequest('r', messages, ()))
        payload = {'messages': self.requests[-1]['messages']}
        expected = estimate_json_tokens(payload)
        self.assertEqual(context_meter(model.config).count(messages, prepared=True), expected)
        model = self.model(reasoning_placeholder='p' * 90)
        self.replies.append({'role': 'assistant', 'content': 'done'})
        await model.generate(ModelRequest('r', messages, ()))
        payload = {'messages': self.requests[-1]['messages']}
        expected = estimate_json_tokens(payload)
        self.assertEqual(context_meter(model.config).count(messages, prepared=True), expected)


class DeepSeekConfigTests(unittest.TestCase):
    def test_placeholder_is_explicit_chat_only_nonempty_string(self):
        data = config_data()
        data['models']['fast']['parameters']['reasoning_placeholder'] = '...'
        self.assertEqual(parse_model_config(data).models['fast'].parameters['reasoning_placeholder'], '...')
        for value in ('', False, 12, {}):
            data['models']['fast']['parameters']['reasoning_placeholder'] = value
            with self.assertRaises(ModelConfigError):
                parse_model_config(data)
        data['models']['fast']['parameters']['reasoning_placeholder'] = '...'
        data['models']['fast']['protocol'] = 'oai_responses'
        with self.assertRaises(ModelConfigError):
            parse_model_config(data)

    def test_default_does_not_invent_reasoning(self):
        message = {'role': 'assistant', 'content': {'text': 'legacy'}}
        self.assertNotIn('reasoning_content', messages_for_chat([message])[0])
        self.assertNotIn('reasoning_content', messages_for_chat([message],
            parameters={'reasoning_placeholder': '...', 'reasoning_replay': False})[0])

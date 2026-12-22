"""Terminal failures through real adapters and local HTTP only."""
import json
import tempfile
import unittest
from pathlib import Path

import httpx
from openai import AsyncOpenAI

from nova.chat import Display
from nova.core.controller import Controller
from nova.core.types import ModelRequest, ToolResult
from nova.model.anthropic import AnthropicConfig, AnthropicModel
from nova.model.oai_chat import ModelError
from nova.model.oai_responses import OAIResponsesConfig, OAIResponsesModel
from nova.store.sqlite import Store
from nova.tools.registry import Registry, Tool


PRIVATE = 'PRIVATE_RESPONSE_DO_NOT_ECHO'


def response(status='completed', reason=None, *, tool=False, malformed=False, refusal=False):
    output = [{'id': 'msg', 'type': 'message', 'role': 'assistant', 'status': 'completed',
               'content': [{'type': 'refusal', 'refusal': PRIVATE}] if refusal else
                          [{'type': 'output_text', 'text': PRIVATE, 'annotations': []}]}]
    if tool:
        output.append({'id': 'fc', 'type': 'function_call', 'call_id': 'call',
                       'name': 'effect', 'arguments': '{' if malformed else '{}',
                       'status': 'completed'})
    return {'id': 'resp', 'object': 'response', 'created_at': 0, 'model': 'fixture',
            'status': status, 'output': output,
            'incomplete_details': {'reason': reason} if reason else None}


def anthropic(reason='end_turn', *, tool=False):
    blocks = [{'type': 'text', 'text': PRIVATE}]
    if tool:
        blocks.append({'type': 'tool_use', 'id': 'call', 'name': 'effect', 'input': {}})
    return {'content': blocks, 'stop_reason': reason, 'usage': {}}


def events(protocol, payload):
    if protocol == 'responses':
        return [{'type': 'response.' + str(payload['status']), 'response': payload}]
    result = [{'type': 'message_start', 'message': {}}]
    for index, block in enumerate(payload['content']):
        result += [{'type': 'content_block_start', 'index': index, 'content_block': block},
                   {'type': 'content_block_stop', 'index': index}]
    return result + [{'type': 'message_delta', 'delta': {'stop_reason': payload['stop_reason']}},
                     {'type': 'message_stop'}]


class TerminalDiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clients = []

    async def asyncTearDown(self):
        for client in self.clients:
            await client.aclose()

    def model(self, protocol, streaming, payloads, *, raw_events=False):
        requests = []
        def handle(request):
            requests.append(json.loads(request.content))
            payload = payloads[len(requests) - 1]
            if streaming:
                wire = payload if raw_events else events(protocol, payload)
                return httpx.Response(200, text=''.join('data: ' + json.dumps(e) + '\n\n' for e in wire),
                                      headers={'content-type': 'text/event-stream'})
            return httpx.Response(200, json=payload)
        http = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        self.clients.append(http)
        if protocol == 'responses':
            sdk = AsyncOpenAI(api_key='fixture', max_retries=0, http_client=http)
            model = OAIResponsesModel(OAIResponsesConfig('fixture', parameters={'stream': streaming}), client=sdk)
        else:
            model = AnthropicModel(AnthropicConfig('fixture', parameters={'stream': streaming}), client=http)
        return model, requests

    async def test_reason_matrix_streaming_and_nonstreaming(self):
        cases = [
            ('responses', response('incomplete', 'max_output_tokens', tool=True, malformed=True), 'output_limit', 'max_output_tokens'),
            ('responses', response('incomplete', 'max_output_tokens'), 'output_limit', 'max_output_tokens'),
            ('responses', response('incomplete', 'content_filter', tool=True), 'content_filter', 'content_filter'),
            ('responses', response('incomplete', PRIVATE, tool=True), 'protocol', 'unrecognized'),
            ('responses', response('incomplete', tool=True), 'protocol', None),
            ('responses', response('failed', tool=True), 'server', None),
            ('responses', response('cancelled', tool=True), 'cancelled', None),
            ('responses', response(refusal=True, tool=True), 'refusal', 'refusal'),
        ]
        for reason, category in [('max_tokens', 'output_limit'), ('refusal', 'refusal'),
                                 ('pause_turn', 'provider_paused'),
                                 ('model_context_window_exceeded', 'context_limit'),
                                 (None, 'protocol'), (PRIVATE, 'protocol')]:
            cases.append(('anthropic', anthropic(reason, tool=True), category,
                          'unrecognized' if reason == PRIVATE else reason))
        for streaming in (False, True):
            for protocol, payload, category, finish in cases:
                with self.subTest(protocol=protocol, stream=streaming, category=category, finish=finish):
                    model, requests = self.model(protocol, streaming, [payload])
                    with self.assertRaises(ModelError) as caught:
                        await model.generate(ModelRequest('run', (), ()))
                    error = caught.exception
                    self.assertEqual(error.category, category)
                    self.assertEqual(error.retryable, category == 'server')
                    self.assertEqual(error.diagnostics['finish_reason'], finish)
                    self.assertEqual(error.diagnostics['response_tools_dispatched'], 0)
                    self.assertTrue(error.diagnostics['suggestion'])
                    self.assertNotIn(PRIVATE, str(error) + json.dumps(error.diagnostics))
                    self.assertEqual(len(requests), 1)

    async def test_missing_and_mismatched_stream_terminal(self):
        for protocol in ('responses', 'anthropic'):
            with self.subTest(protocol=protocol):
                model, _ = self.model(protocol, True, [[]], raw_events=True)
                with self.assertRaises(ModelError) as caught:
                    await model.generate(ModelRequest('run', (), ()))
                self.assertEqual(caught.exception.category, 'stream_incomplete')
                self.assertTrue(caught.exception.retryable)
                self.assertIsNone(caught.exception.diagnostics['finish_reason'])
        model, _ = self.model('responses', True, [[{'type': 'response.completed',
                               'response': response('incomplete', 'max_output_tokens', tool=True)}]], raw_events=True)
        with self.assertRaises(ModelError) as caught:
            await model.generate(ModelRequest('run', (), ()))
        self.assertEqual(caught.exception.category, 'protocol')
        self.assertIn('mismatch', str(caught.exception))

    async def test_anthropic_truncated_arguments_keep_terminal_diagnosis(self):
        wire = [
            {'type': 'message_start', 'message': {}},
            {'type': 'content_block_start', 'index': 0, 'content_block':
                {'type': 'tool_use', 'id': 'partial', 'name': 'effect', 'input': {}}},
            {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'input_json_delta', 'partial_json': '{'}},
            {'type': 'content_block_stop', 'index': 0},
            {'type': 'message_delta', 'delta': {'stop_reason': 'max_tokens'}},
            {'type': 'message_stop'},
        ]
        model, _ = self.model('anthropic', True, [wire], raw_events=True)
        with self.assertRaises(ModelError) as caught:
            await model.generate(ModelRequest('run', (), ()))
        self.assertEqual(caught.exception.category, 'output_limit')
        # A safe terminal retains the existing invalid-argument tool-result contract.
        wire[-2]['delta']['stop_reason'] = 'tool_use'
        model, _ = self.model('anthropic', True, [wire], raw_events=True)
        reply = await model.generate(ModelRequest('run', (), ()))
        self.assertTrue(reply.calls[0].parse_error)

    async def test_failure_persistence_display_and_explicit_continuation(self):
        for protocol in ('responses', 'anthropic'):
            for streaming in (False, True):
                for prior_tool in (False, True):
                    with self.subTest(protocol=protocol, stream=streaming, prior_tool=prior_tool):
                        if protocol == 'responses':
                            good = response(tool=True)
                            bad = response('incomplete', 'max_output_tokens', tool=True)
                            final = response()
                        else:
                            good = anthropic('tool_use', tool=True)
                            bad = anthropic('max_tokens', tool=True)
                            final = anthropic()
                        # Exhausting the 1-shot output_limit recovery (two consecutive truncated replies)
                        # must fail durably without dispatching truncated tools or replaying prior tools.
                        model, requests = self.model(protocol, streaming, ([good] if prior_tool else []) + [bad, bad, final])
                        effects = []
                        async def effect(args, context):
                            effects.append('executed')
                            return ToolResult({'ok': True}, effect='confirmed')
                        tool = Tool('effect', effect, schema={'type': 'object', 'properties': {}, 'additionalProperties': False})
                        with tempfile.TemporaryDirectory() as directory:
                            path = Path(directory) / 'state.db'
                            store = Store(path)
                            try:
                                session = store.create_session(directory)
                                controller = Controller(store, session, model, Registry([tool]))
                                controller.send('work')
                                await controller.drain()
                                failed = controller.last_run
                                self.assertEqual(store.run(failed)['status'], 'failed')
                                reason = json.loads(store.run(failed)['end_reason'])
                                self.assertEqual(reason['category'], 'output_limit')
                                self.assertEqual(reason['response_tools_dispatched'], 0)
                                self.assertEqual(reason['run_tool_dispatch_intents'], int(prior_tool))
                                self.assertTrue(controller.paused)
                                self.assertEqual(len(effects), int(prior_tool))
                                self.assertEqual(len(requests), 2 + int(prior_tool))
                                output = []
                                display = Display(store, session, output.append)
                                display.seq = 0
                                display.flush()
                                self.assertIn('max_tokens', '\n'.join(output))
                                self.assertIn('response_tools_dispatched', '\n'.join(output))
                                store.close()
                                store = Store(path)
                                self.assertEqual(json.loads(store.run(failed)['end_reason']), reason)
                                controller = Controller(store, session, model, Registry([tool]))
                                controller.send('continue')
                                await controller.drain()
                                self.assertEqual(store.run(controller.last_run)['status'], 'completed')
                                self.assertEqual(len(effects), int(prior_tool))
                                self.assertEqual(len(requests), 3 + int(prior_tool))
                            finally:
                                store.close()

    async def test_chat_refusal_preserves_terminal_diagnostics(self):
        from nova.model.oai_chat import OAIChatConfig, OAIChatModel
        cases = [('stop', 'refusal'), ('tool_calls', 'refusal'),
                 ('length', 'output_limit'), ('content_filter', 'content_filter'),
                 (None, 'protocol'), (PRIVATE, 'protocol')]
        for streaming in (False, True):
            for finish, category in cases:
                with self.subTest(stream=streaming, finish=finish):
                    message = {'role': 'assistant', 'content': None, 'refusal': PRIVATE,
                               'tool_calls': [{'index': 0, 'id': 'call_refusal', 'type': 'function',
                                               'function': {'name': 'effect', 'arguments': '{'}}]}
                    def chunk(delta, end):
                        return {'id': 'fixture', 'created': 0, 'model': 'fixture',
                                'object': 'chat.completion.chunk' if streaming else 'chat.completion',
                                'choices': [{'index': 0, 'finish_reason': end,
                                             'delta' if streaming else 'message': delta}]}
                    requests = []
                    async def handle(request):
                        requests.append(request)
                        if streaming:
                            # Refusal arrives before the terminal reason, not only in the final chunk.
                            body = ''.join('data: ' + json.dumps(x) + '\n\n' for x in
                                           (chunk(message, None), chunk({}, finish)))
                            return httpx.Response(200, text=body + 'data: [DONE]\n\n',
                                                  headers={'content-type': 'text/event-stream'})
                        return httpx.Response(200, json=chunk(message, finish))
                    http = httpx.AsyncClient(transport=httpx.MockTransport(handle))
                    self.clients.append(http)
                    sdk = AsyncOpenAI(api_key='fixture', max_retries=0, http_client=http)
                    model = OAIChatModel(OAIChatConfig('fixture', parameters={'stream': streaming}), client=sdk)
                    with self.assertRaises(ModelError) as caught:
                        await model.generate(ModelRequest('run', (), ()))
                    error = caught.exception
                    self.assertEqual(error.category, category)
                    self.assertFalse(error.retryable)
                    self.assertEqual(error.diagnostics['finish_reason'],
                                     'unrecognized' if finish == PRIVATE else finish)
                    self.assertEqual(error.diagnostics['response_tools_dispatched'], 0)
                    self.assertNotIn(PRIVATE, str(error) + json.dumps(error.diagnostics))
                    self.assertEqual(len(requests), 1)

    async def test_responses_contradictions_fail_before_tool_dispatch(self):
        for streaming in (False, True):
            for contradiction in ({'incomplete_details': {'reason': 'max_output_tokens'}},
                                  {'incomplete_details': {'reason': PRIVATE}},
                                  {'incomplete_details': {}},
                                  {'error': {'code': 'server_error', 'message': PRIVATE}}):
                with self.subTest(stream=streaming, contradiction=contradiction):
                    payload = response(tool=True)
                    payload.update(contradiction)
                    model, requests = self.model('responses', streaming, [payload])
                    effects = []
                    async def effect(args, context):
                        effects.append(args)
                        return ToolResult('unexpected')
                    tool = Tool('effect', effect, schema={'type': 'object', 'properties': {}, 'additionalProperties': False})
                    with tempfile.TemporaryDirectory() as directory:
                        store = Store(Path(directory) / 'state.db')
                        try:
                            session = store.create_session(directory)
                            controller = Controller(store, session, model, Registry([tool]))
                            controller.send('work')
                            await controller.drain()
                            run = store.run(controller.last_run)
                            self.assertEqual(run['status'], 'failed')
                            reason = json.loads(run['end_reason'])
                            self.assertEqual(reason['category'], 'protocol')
                            self.assertEqual(reason['response_tools_dispatched'], 0)
                            self.assertEqual(reason['run_tool_dispatch_intents'], 0)
                            self.assertNotIn(PRIVATE, run['end_reason'])
                            self.assertTrue(controller.paused)
                            self.assertEqual(effects, [])
                            self.assertEqual(len(requests), 1)
                        finally:
                            store.close()

    async def test_responses_rejects_events_after_terminal(self):
        for extra in ({'type': 'response.output_text.delta', 'delta': PRIVATE},
                      {'type': 'response.function_call_arguments.delta', 'item_id': 'fc', 'delta': '{}'},
                      {'type': 'response.completed', 'response': response(tool=True)},
                      {'type': 'unknown_event', 'content': PRIVATE}):
            with self.subTest(kind=extra['type']):
                events = [{'type': 'response.completed', 'response': response(tool=True)}, extra]
                model, requests = self.model('responses', True, [events], raw_events=True)
                with self.assertRaises(ModelError) as caught:
                    await model.generate(ModelRequest('run', (), ()))
                self.assertEqual(caught.exception.category, 'protocol')
                self.assertEqual(caught.exception.diagnostics['response_tools_dispatched'], 0)
                self.assertNotIn(PRIVATE, str(caught.exception) + json.dumps(caught.exception.diagnostics))
                self.assertEqual(len(requests), 1)

"""Request budget estimates must use the same replay gates as wire projection."""
from copy import deepcopy
from dataclasses import replace
import unittest

from nova.context.metering import OPAQUE_REASONING_TOKENS, estimate_json_tokens
from nova.model.adapters import context_meter
from nova.model.anthropic import AnthropicConfig, anthropic_projection
from nova.model.oai_responses import OAIResponsesConfig, responses_projection
from nova.model.replay import replay_metadata, replay_source


class ReplayMeterTests(unittest.TestCase):
    def test_meter_tracks_protocol_source_and_replay_switch(self):
        tools = ({'name': 'echo', 'description': '回声',
                  'parameters': {'type': 'object', 'properties': {}}},)
        for config_type, projection in ((AnthropicConfig, anthropic_projection),
                                        (OAIResponsesConfig, responses_projection)):
            base = config_type(model='current', base_url='https://fixture.invalid/v1')
            source = replay_source(base)
            items = ([{'type': 'reasoning', 'encrypted_content': 'x' * 100000}]
                     if base.protocol == 'oai_responses' else
                     [{'type': 'redacted_thinking', 'data': 'x' * 100000},
                      {'type': 'text', 'text': 'OK'}])
            messages = [{'role': 'user', 'content': '你好'},
                        {'role': 'assistant', 'content': {
                            'text': 'OK', 'calls': [],
                            'metadata': replay_metadata(source, items)}}]
            original = deepcopy(messages)
            for scenario, config in (
                    ('same', base),
                    ('disabled', replace(base, parameters={'reasoning_replay': False})),
                    ('model', replace(base, model='other')),
                    ('endpoint', replace(base, base_url='https://other.invalid/v1')),
                    ('path', replace(base, base_url='https://fixture.invalid/v2'))):
                meter = context_meter(config, tool_result_view='off')
                for prepared in (False, True):
                    with self.subTest(protocol=base.protocol, scenario=scenario,
                                      prepared=prepared):
                        payload = projection(messages, tools, 'off',
                                             source=replay_source(config),
                                             replay=(config.parameters or {}).get(
                                                 'reasoning_replay', True))
                        expected = estimate_json_tokens(payload, protocol=base.protocol)
                        count = meter.count(messages, tools, prepared=prepared)
                        self.assertEqual(count, expected)
                        if scenario == 'same':
                            # Same-source opaque reasoning adds fixed allowance without base64 inflation.
                            self.assertGreaterEqual(count, OPAQUE_REASONING_TOKENS)
                            self.assertLess(count, 1000)
                        else:
                            self.assertLess(count, OPAQUE_REASONING_TOKENS)
            self.assertEqual(messages, original)

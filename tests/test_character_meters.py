"""Meter estimators preserve integer, upward-rounded, protocol-aligned counts."""
import json
import math
import unittest

from nova.context.contracts import CharacterMeter
from nova.context.metering import estimate_json_tokens
from nova.model.anthropic import AnthropicMeter, anthropic_projection
from nova.model.chat_meter import SmartChatMeter
from nova.model.oai_chat import messages_for_chat, tools_for_chat
from nova.model.oai_responses import OAIResponsesMeter, responses_projection


class CharacterMeterRatioTests(unittest.TestCase):
    def test_legacy_character_meter_keeps_div3_2_and_protocol_meters_use_cjk_aware_estimate(self):
        tools = ({'name': 'echo', 'description': 'echo',
                  'parameters': {'type': 'object', 'properties': {}}},)
        # Sixteen consecutive lengths cover full rounding periods.
        for size in range(16):
            messages = ({'role': 'user', 'content': '中文abc' + 'x' * size},)
            for schemas in ((), tools):
                chat = {'messages': messages_for_chat(messages, 'off')}
                if schemas:
                    chat['tools'] = tools_for_chat(schemas)
                legacy_chars = len(json.dumps(chat, ensure_ascii=False, allow_nan=False))
                legacy = CharacterMeter()
                for prepared in (False, True):
                    count = legacy.count(messages, schemas, prepared=prepared)
                    self.assertIs(type(count), int)
                    self.assertEqual(count, math.ceil(legacy_chars / 3.2))
                self.assertIn('div3.2', legacy.name)

                cases = (
                    (SmartChatMeter(), chat, 'oai_chat'),
                    (OAIResponsesMeter(), responses_projection(messages, schemas, 'off'), 'oai_responses'),
                    (AnthropicMeter(), anthropic_projection(messages, schemas, 'off'), 'anthropic_messages'),
                )
                for meter, payload, protocol in cases:
                    with self.subTest(size=size, tools=bool(schemas), meter=meter.name):
                        expected = estimate_json_tokens(payload, protocol=protocol)
                        for prepared in (False, True):
                            count = meter.count(messages, schemas, prepared=prepared)
                            self.assertIs(type(count), int)
                            self.assertEqual(count, expected)
                        self.assertIn('cjk-aware-estimate', meter.name)

import json
import math
from types import SimpleNamespace
import unittest

from nova.context.contracts import CharacterMeter, ContextBudget, PrefixPolicy
from nova.model.context_optimizer import ContextOptimizer, ProjectionCapabilities
from nova.model.oai_chat import messages_for_chat, tools_for_chat
from nova.model.oai_responses import OAIResponsesMeter


class CharacterMeterTests(unittest.TestCase):
    def test_json_character_count_and_round_up(self):
        for text in ('abcde', '中文测试', '代码🙂\\\n"', ''):
            with self.subTest(text=text):
                messages = [{'role': 'user', 'content': text}]
                payload = {'messages': messages_for_chat(messages)}
                chars = len(json.dumps(payload, ensure_ascii=False, allow_nan=False))
                self.assertEqual(CharacterMeter().count(messages), math.ceil(chars / 3.2))
        self.assertFalse(CharacterMeter.exact)
        self.assertEqual(CharacterMeter.name, 'json-chars-div3.2-estimate')

    def test_equal_length_chinese_and_english_have_equal_estimates(self):
        def count(text):
            return CharacterMeter().count([{'role': 'user', 'content': text}])
        self.assertEqual(count('中' * 300), count('a' * 300))

    def test_tools_and_call_arguments_are_counted_in_wire_form(self):
        messages = [{'role': 'assistant', 'content': {'text': '', 'calls': [{
            'id': 'call-1', 'name': 'read', 'args': {'path': '文档.txt'}}]}},
            {'role': 'tool', 'content': {'call_id': 'call-1', 'result': 'result'}}]
        tools = [{'name': 'read', 'description': '读取' * 100,
                  'parameters': {'type': 'object', 'properties': {
                      'path': {'type': 'string'}}}}]
        payload = {'messages': messages_for_chat(messages), 'tools': tools_for_chat(tools)}
        expected = math.ceil(len(json.dumps(payload, ensure_ascii=False, allow_nan=False)) / 3.2)
        self.assertEqual(CharacterMeter().count(messages, tools), expected)
        self.assertGreater(expected, CharacterMeter().count(messages))

    def test_view_capability_disables_nonmonotonic_prefix_search(self):
        class NonMonotonic:
            name = 'nonmonotonic-test'
            phase = 'history'
            capabilities = ProjectionCapabilities(selection_monotonic=False)

            def transform_history(self, messages):
                return messages

        view = ContextOptimizer(plugins=[NonMonotonic()])
        self.assertFalse(CharacterMeter(tool_result_view=view).monotonic_messages)
        self.assertFalse(OAIResponsesMeter(tool_result_view=view).monotonic_messages)

        class Meter(CharacterMeter):
            def count(self, messages, tools=(), *, prepared=False):
                return {0: 0, 1: 1, 2: 100, 3: 1}.get(len(messages), 100)

        rows = [{'id': str(i), 'message': {'role': 'user', 'content': str(i)}}
                for i in range(4)]
        selected = PrefixPolicy().select(rows, SimpleNamespace(target=10, note=0, note_limit=0),
                                         Meter(tool_result_view=view))
        self.assertEqual([row['id'] for row in selected], ['0'])

    def test_budget_reserves_output_and_safety_separately(self):
        budget = ContextBudget(prepare=4000, trigger=5000, target=3000, note=1000,
                               window=7000, output=1500, safety=1000)
        self.assertEqual(budget.limit, 4500)

    def test_model_capacity_scales_thresholds_without_enlarging_ceilings(self):
        self.assertEqual(ContextBudget.for_model(), ContextBudget())
        for window in (16000, 32000, 64000, 128000):
            with self.subTest(window=window):
                budget = ContextBudget.for_model(window=window)
                capacity = window - budget.output - budget.safety
                self.assertLess(budget.note, budget.target)
                self.assertLess(budget.target, budget.prepare)
                self.assertLess(budget.prepare, budget.trigger)
                self.assertLessEqual(budget.trigger, int(capacity * 0.85))
                self.assertLessEqual(budget.trigger, 80000)
                self.assertLessEqual(budget.target, 16000)
        for settings in ({'window': 6144}, {'window': 7000}, {'output': None},
                         {'window': True}, {'target': 72000}, {'target': 80000}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                ContextBudget.for_model(**settings)

    def test_non_finite_values_are_not_silently_counted(self):
        with self.assertRaises(ValueError):
            CharacterMeter().count([{'role': 'assistant', 'content': {'text': '',
                'calls': [{'id': 'c', 'name': 'x', 'args': {'n': float('nan')}}]}}])

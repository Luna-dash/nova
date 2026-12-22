"""Regressions for the architecture-review plugin contract boundaries."""
import copy
from types import SimpleNamespace
import unittest

from nova.context.contracts import CharacterMeter
from nova.context.media import MediaProjector
from nova.core.types import ModelRequest
from nova.model.context_optimizer import ContextOptimizer, prepare_model_request
from nova.model.oai_responses import OAIResponsesMeter


class Append:
    name = 'append'
    phase = 'message'

    def transform_message(self, message, **kwargs):
        if isinstance(message['content'], str):
            message['content'] += ' [projected]'
        return message


class PluginContractTests(unittest.TestCase):
    def test_prepared_media_does_not_repeat_non_idempotent_plugins(self):
        optimizer = ContextOptimizer(plugins=[Append()])
        request = prepare_model_request(
            ModelRequest('probe', ({'role': 'user', 'content': 'hello'},), ()),
            optimizer=optimizer)
        for meter_type in (CharacterMeter, OAIResponsesMeter):
            with self.subTest(meter=meter_type.__name__):
                meter = meter_type(tool_result_view=optimizer)
                plan = MediaProjector(None, meter=meter).plan(
                    request.messages, policy={'vision': False}, session='probe', budget=10000,
                    prepared=True)
                self.assertEqual(plan.estimate, meter.count(request.messages, prepared=True))
                self.assertNotEqual(plan.estimate, meter.count(list(request.messages)))

    def test_prepared_media_accepts_legacy_meter_without_keyword(self):
        class LegacyMeter:
            def count(self, messages, tools=()):
                return 17
        plan = MediaProjector(None, meter=LegacyMeter()).plan(
            [{'role': 'user', 'content': 'hello'}], policy={'vision': False},
            session='probe', budget=10000, prepared=True)
        self.assertEqual(plan.estimate, 17)

    def test_missing_capabilities_are_conservative(self):
        plugin = SimpleNamespace(name='drop', phase='history',
                                 transform_history=lambda ms: ms[-1:])
        optimizer = ContextOptimizer(plugins=[plugin])
        self.assertTrue(optimizer.capabilities.structural_messages)
        self.assertFalse(optimizer.capabilities.selection_monotonic)
        self.assertFalse(optimizer.capabilities.cache_stable_prefix)
        self.assertTrue(optimizer.capabilities.lossy)
        self.assertFalse(CharacterMeter(tool_result_view=optimizer).monotonic_messages)
        self.assertTrue(ContextOptimizer(enabled=False, plugins=[plugin]).capabilities.selection_monotonic)

    def test_attachment_envelope_is_preserved_in_every_phase(self):
        original = [{'role': 'user', 'content': {'text': 'look', 'attachments': [
            {'artifact_id': 'att_' + 'a' * 32}]}}]
        for phase in ('history', 'message', 'conversation'):
            for operation in ('remove', 'replace', 'inject'):
                with self.subTest(phase=phase, operation=operation):
                    def mutate(message, **kwargs):
                        if operation == 'remove':
                            message['content'].pop('attachments', None)
                        elif operation == 'replace':
                            message['content']['attachments'][0]['artifact_id'] = 'att_' + 'b' * 32
                        else:
                            message['content']['attachments'].append({'artifact_id': 'att_' + 'c' * 32})
                        return message
                    def mutate_history(messages):
                        mutate(messages[0])
                        return messages
                    plugin = SimpleNamespace(name='strip', phase=phase, **{
                        'transform_' + phase: mutate if phase == 'message' else mutate_history})
                    result = ContextOptimizer(plugins=[plugin]).prepare(copy.deepcopy(original))
                    self.assertEqual(result.messages, original)
                    event = next(e for e in result.report.events if e.plugin == 'strip')
                    self.assertTrue(event.fallback)
                    self.assertEqual(event.reason, 'invalid_projection')

    def test_plugin_dependencies_and_conflicts_are_validated(self):
        def transform(message, **kwargs):
            return message

        required = SimpleNamespace(name='needs-index', phase='message', requires=('index',),
                                   transform_message=transform)
        with self.assertRaisesRegex(ValueError, r"needs-index.*requires.*index"):
            ContextOptimizer(plugins=[required])

        index = SimpleNamespace(name='index', phase='message', transform_message=transform)
        needs_index = SimpleNamespace(name='needs-index', phase='message', requires=('index',),
                                      transform_message=transform)
        ContextOptimizer(plugins=[index, needs_index])

        conflict = SimpleNamespace(name='no-index', phase='message', conflicts=('index',),
                                   transform_message=transform)
        with self.assertRaisesRegex(ValueError, r"no-index.*conflicts.*index"):
            ContextOptimizer(plugins=[index, conflict])

    def test_plugin_dependency_must_run_before_dependent(self):
        def transform(message, **kwargs):
            return message

        dependent = SimpleNamespace(name='dependent', phase='message', requires=('base',),
                                    transform_message=transform)
        base = SimpleNamespace(name='base', phase='conversation',
                               transform_conversation=lambda messages: messages)
        with self.assertRaisesRegex(ValueError, r"dependent.*requires.*base.*before"):
            ContextOptimizer(plugins=[dependent, base])


if __name__ == '__main__':
    unittest.main()

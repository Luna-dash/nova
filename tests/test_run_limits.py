"""Grouped limits preserve CLI defaults and explicit legacy overrides."""
from dataclasses import FrozenInstanceError, fields
from types import SimpleNamespace
import unittest

from nova.app import build_parser
from nova.core.controller import Controller
from nova.core.limits import DEFAULT_LIMITS, RunLimits, resolve_limits
from nova.tools.registry import Registry


class RunLimitsTests(unittest.TestCase):
    def test_cli_defaults_match_controller_defaults(self):
        parser, _ = build_parser()
        args = parser.parse_args(['chat'])
        self.assertEqual(RunLimits.from_namespace(args), DEFAULT_LIMITS)
        self.assertEqual(Controller(None, None, None, Registry()).limits, DEFAULT_LIMITS)

    def test_namespace_uses_run_deadline_not_network_timeout(self):
        value = RunLimits.from_namespace(SimpleNamespace(timeout=999, run_timeout=7, max_steps=0))
        self.assertEqual(value.timeout, 7)
        self.assertEqual(value.max_steps, 0)
        self.assertEqual(value.model_retries, DEFAULT_LIMITS.model_retries)

    def test_explicit_legacy_zero_overrides_grouped_value(self):
        limits = RunLimits(max_steps=8, timeout=9, model_retries=4)
        controller = Controller(None, None, None, Registry(), limits=limits, max_steps=0,
                                timeout=0, model_retries=0)
        self.assertEqual((controller.max_steps, controller.timeout, controller.model_retries), (0, 0, 0))
        self.assertEqual(limits.max_steps, 8)
        with self.assertRaises(FrozenInstanceError):
            limits.max_steps = 1
        with self.assertRaises(TypeError):
            resolve_limits({})

    def test_invalid_values_rejected_at_configuration_boundary(self):
        bad = {
            'max_steps': [-1, True, 1.5, None],
            'timeout': [-1, True, float('nan'), float('inf'), None],
            'question_timeout': [0, -1, True, float('nan'), float('inf')],
            'model_retries': [-1, True, 1.5],
            'model_retry_timeout': [0, -1, True, float('nan'), float('inf')],
            'checkpoint_steps': [-1, True, 1.5],
            'checkpoint_interval': [-1, True, float('nan'), float('inf')],
        }
        for key in ('tool_batch_chars', 'file_read_chars', 'code_run_chars'):
            bad[key] = [0, -1, True, 1.5]
        self.assertEqual(set(bad), {f.name for f in fields(RunLimits)})
        for key, values in bad.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    RunLimits(**{key: value})

    def test_valid_custom_limits_reach_runtime_attributes(self):
        limits = RunLimits(max_steps=5, timeout=2.5, question_timeout=4,
                           model_retries=1, model_retry_timeout=6,
                           tool_batch_chars=20, file_read_chars=30, code_run_chars=40,
                           checkpoint_steps=2, checkpoint_interval=1.5)
        controller = Controller(None, None, None, Registry(), limits=limits)
        self.assertIs(controller.limits, limits)
        for name in ('max_steps', 'timeout', 'question_timeout', 'model_retries',
                     'model_retry_timeout', 'tool_batch_chars', 'checkpoint_steps', 'checkpoint_interval'):
            self.assertEqual(getattr(controller, name), getattr(limits, name))
        self.assertEqual(controller.tool_char_limits, {'file_read': 30, 'code_run': 40})

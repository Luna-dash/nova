from pathlib import Path
import tempfile
import unittest
from unittest import mock

from nova.model.profiles import (
    ModelConfigError,
    load_model_config,
    parse_model_config,
)
from nova.model.resolve import resolve_model


def config_data():
    return {
        'selection': {'main': 'fast', 'compaction': 'note'},
        'channels': {
            'gateway': {
                'driver': 'oai_models',
                'base_url': 'https://gateway.example/v1',
            },
        },
        'models': {
            'fast': {
                'channel': 'gateway',
                'protocol': 'oai_chat',
                'model_id': 'example-chat-model',
                'context_window': 128000,
                'max_tokens': 4096,
                'vision': False,
                'read_timeout': 120,
                'parameters': {'output_field': 'max_tokens'},
            },
            'deep': {
                'channel': 'gateway',
                'model_id': 'example-responses-model',
                'protocol': 'oai_responses',
                'context_window': 128000,
                'max_tokens': 8192,
                'vision': True,
                'parameters': {'reasoning_effort': 'medium'},
            },
            'note': {
                'channel': 'gateway',
                'protocol': 'oai_chat',
                'model_id': 'example-note-model',
                'context_window': 128000,
                'vision': False,
            },
            'unassigned': {
                'channel': 'gateway',
                'protocol': 'oai_chat',
                'model_id': 'not-selected-anywhere',
                'context_window': 32000,
            },
        },
        'compaction': {},
        'tags': {
            'conversation': ['fast', 'deep'],
            'code': ['deep'],
            'empty': [],
        },
    }


class ModelProfileTests(unittest.TestCase):
    def test_vision_is_strict_boolean_and_defaults_off(self):
        data = config_data()
        for profile in data['models'].values():
            profile.pop('vision', None)
        self.assertIs(resolve_model(parse_model_config(data)).vision, False)
        data['models']['fast']['vision'] = True
        self.assertIs(resolve_model(parse_model_config(data)).vision, True)
        for invalid in ('yes', 'no', 'unknown', 0, 1, None):
            with self.subTest(invalid=invalid):
                data['models']['fast']['vision'] = invalid
                with self.assertRaises(ModelConfigError):
                    parse_model_config(data)

    def test_main_resolution_and_field_sources(self):
        resolved = resolve_model(parse_model_config(config_data()))
        self.assertEqual(resolved.purpose, 'main')
        self.assertEqual(resolved.profile_id, 'fast')
        self.assertEqual(resolved.channel_id, 'gateway')
        self.assertEqual(resolved.model_id, 'example-chat-model')
        self.assertEqual(resolved.protocol, 'oai_chat')
        self.assertEqual(resolved.max_tokens, 4096)
        self.assertEqual(resolved.output_reserve, 4096)
        self.assertEqual(resolved.sources['model_id'], 'models.fast')
        self.assertEqual(resolved.sources['protocol'], 'models.fast')
        self.assertEqual(resolved.sources['base_url'], 'channels.gateway')

    def test_compaction_budget_is_independent_but_bounded(self):
        data = config_data()
        data['models']['note']['max_tokens'] = 777
        resolved = resolve_model(parse_model_config(data), purpose='compaction')
        self.assertEqual((resolved.max_tokens, resolved.output_reserve), (777, 777))
        data['compaction'] = {'max_tokens': 778}
        with self.assertRaisesRegex(ModelConfigError, 'model max_tokens'):
            resolve_model(parse_model_config(data), purpose='compaction')

    def test_main_inherits_defaults_while_compaction_keeps_its_budget(self):
        data = config_data()
        del data['models']['fast']['max_tokens']
        data['defaults'] = {'max_tokens': 32000}
        config = parse_model_config(data)
        self.assertEqual(resolve_model(config).max_tokens, 32000)
        self.assertEqual(resolve_model(config, purpose='compaction').max_tokens, 4096)
        del data['defaults']
        self.assertEqual(resolve_model(parse_model_config(data)).max_tokens, 4096)

    def test_compaction_reserve_is_derived_and_can_be_larger(self):
        data = config_data()
        data['compaction'] = {'max_tokens': 2048}
        self.assertEqual(resolve_model(parse_model_config(data), purpose='compaction').output_reserve, 2048)
        data['compaction']['output_reserve'] = 4096
        self.assertEqual(resolve_model(parse_model_config(data), purpose='compaction').output_reserve, 4096)
        data['compaction']['output_reserve'] = 1024
        with self.assertRaises(ModelConfigError):
            parse_model_config(data)

    def test_explicit_selection_never_comes_from_tag_order(self):
        data = config_data()
        data['selection'] = {}
        config = parse_model_config(data)
        with self.assertRaisesRegex(ModelConfigError, 'selection.main'):
            resolve_model(config)
        self.assertEqual(resolve_model(config, profile_id='deep').profile_id, 'deep')

    def test_protocol_is_required_on_every_model(self):
        data = config_data()
        del data['models']['fast']['protocol']
        with self.assertRaisesRegex(ModelConfigError, 'protocol'):
            parse_model_config(data)

    def test_only_runtime_overrides_are_allowed(self):
        config = parse_model_config(config_data())
        resolved = resolve_model(config, overrides={
            'max_tokens': 2048, 'read_timeout': 30, 'context_safety': 1024,
        })
        self.assertEqual(resolved.max_tokens, 2048)
        self.assertEqual(resolved.read_timeout, 30)
        self.assertEqual(resolved.sources['max_tokens'], 'override')
        for field in ('model', 'model_id', 'base_url', 'api_key_env', 'context_window', 'protocol'):
            with self.subTest(field=field), self.assertRaisesRegex(ModelConfigError, 'override'):
                resolve_model(config, overrides={field: 'invalid'})

    def test_budget_defaults_and_overrides_stay_in_envelope(self):
        data = config_data()
        data['models']['fast']['max_tokens'] = 32768
        config = parse_model_config(data)
        spec = resolve_model(config)
        self.assertEqual((spec.max_output_tokens, spec.max_tokens, spec.output_reserve), (32768, 32768, 32768))
        self.assertEqual(spec.sources['max_tokens'], 'models.fast')
        self.assertEqual(resolve_model(config, overrides={'max_tokens': 8192}).output_reserve, 8192)
        with self.assertRaisesRegex(ModelConfigError, 'model max_tokens'):
            resolve_model(config, overrides={'max_tokens': 32769})
        data['run'] = {'max_tokens': 16384}
        with self.assertRaisesRegex(ModelConfigError, 'run has unknown fields: max_tokens'):
            parse_model_config(data)
        del data['run']
        data['models']['fast']['output_reserve'] = 1024
        with self.assertRaisesRegex(ModelConfigError, 'unknown fields'):
            parse_model_config(data)

    def test_defaults_merge_and_reasoning_presets(self):
        data = config_data()
        del data['models']['fast']['context_window']
        data['defaults'] = {'context_window': 256000, 'parameters': {'stream_usage': False}}
        data['models']['fast']['reasoning'] = {'options': ['medium', 'high', 'max'], 'default': 'high', 'values': {'max': 'xhigh'}}
        config = parse_model_config(data)
        spec = resolve_model(config)
        self.assertEqual(spec.context_window, 256000)
        self.assertFalse(spec.parameters['stream_usage'])
        self.assertEqual(spec.reasoning_effort, 'high')
        spec = resolve_model(config, overrides={'reasoning_effort': 'max'})
        self.assertEqual(spec.parameters['reasoning_effort'], 'xhigh')
        with self.assertRaises(ModelConfigError):
            resolve_model(config, overrides={'reasoning_effort': 'low'})

    def test_window_must_cover_reserve_and_safety(self):
        data = config_data()
        data['models']['fast']['context_window'] = 1000
        data['models']['fast']['max_tokens'] = 900
        with self.assertRaisesRegex(ModelConfigError, 'context_window'):
            resolve_model(parse_model_config(data))

    def test_thinking_switch_is_structured(self):
        data = config_data()
        data['models']['fast']['parameters']['thinking'] = {'type': 'enabled'}
        config = parse_model_config(data)
        self.assertEqual(config.models['fast'].parameters['thinking'], {'type': 'enabled'})
        for thinking in (True, {}, {'type': ''}, {'type': 1},
                         {'type': 'enabled', 'extra': True}):
            data = config_data()
            data['models']['fast']['parameters']['thinking'] = thinking
            with self.subTest(thinking=thinking), self.assertRaises(ModelConfigError):
                parse_model_config(data)

    def test_unknown_fields_and_broken_references_fail(self):
        cases = []
        data = config_data(); data['secret'] = 'value'; cases.append(data)
        data = config_data(); data['channels']['gateway']['api_key'] = 'value'; cases.append(data)
        data = config_data(); data['models']['fast']['messages'] = []; cases.append(data)
        data = config_data(); data['selection']['other'] = 'fast'; cases.append(data)
        data = config_data(); data['selection']['main'] = 'missing'; cases.append(data)
        data = config_data(); data['models']['fast']['channel'] = 'missing'; cases.append(data)
        data = config_data(); data['tags']['code'] = ['missing']; cases.append(data)
        data = config_data(); data['compaction']['window'] = 1000; cases.append(data)
        for case in cases:
            with self.subTest(case=case), self.assertRaises(ModelConfigError):
                parse_model_config(case)

    def test_schema_version_and_positive_integers_are_strict(self):
        for version in (None, 1, 2, True, '2'):
            data = config_data()
            data['schema_version'] = version
            with self.subTest(version=version), self.assertRaises(ModelConfigError):
                parse_model_config(data)
        for field, value in (('context_window', True), ('context_window', 0),
                             ('max_tokens', False), ('max_tokens', -1),
                             ('output_reserve', -1)):
            data = config_data()
            data['models']['fast'][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ModelConfigError):
                parse_model_config(data)

    def test_endpoint_and_identifier_validation(self):
        for url in ('https://user:pass@gateway.example/v1',
                    'https://gateway.example/v1?api_key=secret',
                    'file:///tmp/socket', 'not-a-url'):
            data = config_data()
            data['channels']['gateway']['base_url'] = url
            with self.subTest(url=url), self.assertRaises(ModelConfigError):
                parse_model_config(data)
        data = config_data()
        data['channels']['bad id'] = data['channels'].pop('gateway')
        with self.assertRaises(ModelConfigError):
            parse_model_config(data)

    def test_parameters_are_semantic_and_protocol_checked(self):
        for value in ({'messages': []}, {'output_field': 'other'}, {'stream_usage': 'yes'},
                      {'reasoning_effort': ''}):
            data = config_data()
            data['models']['fast']['parameters'] = value
            with self.subTest(value=value), self.assertRaises(ModelConfigError):
                parse_model_config(data)
        data = config_data()
        data['models']['deep']['parameters'] = {'stream_usage': True}
        with self.assertRaisesRegex(ModelConfigError, 'stream_usage'):
            resolve_model(parse_model_config(data), profile_id='deep')

    def test_invalid_runtime_values_and_response_only_parameters(self):
        config = parse_model_config(config_data())
        for field, value in (('read_timeout', 0), ('read_timeout', -1),
                             ('context_safety', -1), ('max_tokens', 0)):
            with self.subTest(field=field, value=value), self.assertRaises(ModelConfigError):
                resolve_model(config, overrides={field: value})
        data = config_data()
        data['models']['deep']['parameters'] = {'stream_usage': False}
        with self.assertRaisesRegex(ModelConfigError, 'stream_usage'):
            resolve_model(parse_model_config(data), profile_id='deep')

    def test_single_file_configuration_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'models.toml'
            path.write_text('[models]', encoding='utf-8')
            with self.assertRaises(ModelConfigError):
                load_model_config(path)

    def test_load_and_resolve_do_not_retain_keys_or_use_network(self):
        from shutil import copyfile
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            for name in ('channels.toml', 'models.toml', 'settings.toml'):
                copyfile(Path(__file__).resolve().parents[1] / 'examples/config' / name, path / name)
            with mock.patch('os.getenv', side_effect=AssertionError('credential read')), \
                    mock.patch('socket.create_connection', side_effect=AssertionError('network')):
                resolved = resolve_model(load_model_config(path))
            self.assertEqual(resolved.credential_file, str((path / 'channels.toml').resolve()))
            self.assertNotIn('YOUR_API_KEY', repr(resolved))

    def test_pricing_parsing_inheritance_validation_and_resolved_compat(self):
        from nova.model.profiles import ModelConfigError, model_pricing_map, parse_model_config
        from nova.model.resolve import ResolvedModel

        data = {
            'channels': {'c': {'base_url': 'https://example.invalid/v1'}},
            'defaults': {'pricing': {'input_per_1m': 1.0, 'output_per_1m': 2.0, 'currency': 'usd'}},
            'models': {
                'a': {'channel': 'c', 'model_id': 'm-a', 'protocol': 'oai_chat', 'context_window': 16000},
                'b': {
                    'channel': 'c', 'model_id': 'm-b', 'protocol': 'oai_chat', 'context_window': 16000,
                    'pricing': {'input_per_1m': 0.5, 'cached_input_per_1m': 0.1, 'currency': 'cny'},
                },
            },
            'selection': {'main': 'a'},
        }
        cfg = parse_model_config(data)
        self.assertEqual(cfg.models['a'].pricing, {'input_per_1m': 1.0, 'output_per_1m': 2.0, 'currency': 'USD'})
        self.assertEqual(
            model_pricing_map(cfg),
            {
                'a': {'input_per_1m': 1.0, 'output_per_1m': 2.0, 'currency': 'USD'},
                'b': {'input_per_1m': 0.5, 'cached_input_per_1m': 0.1, 'output_per_1m': 2.0, 'currency': 'CNY'},
            },
        )
        # Backwards compatibility: saved ResolvedModel payloads without pricing still deserialize.
        legacy = ResolvedModel(
            purpose='main', profile_id='a', channel_id='c', model_id='m-a',
            base_url='https://example.invalid/v1', driver='oai_chat', protocol='oai_chat',
            vision=True, timeout=15.0, read_timeout=60.0, context_window=32000,
            output_reserve=2000, context_safety=1000, generation_limit=8000,
            max_tokens=None, parameters={}, source='test',
        )
        self.assertIsNone(legacy.pricing)

        bad_empty = {
            'channels': {'c': {'base_url': 'https://example.invalid/v1'}},
            'models': {'a': {'channel': 'c', 'model_id': 'm-a', 'protocol': 'oai_chat', 'context_window': 16000,
                             'pricing': {'currency': 'USD'}}},
            'selection': {'main': 'a'},
        }
        with self.assertRaises(ModelConfigError):
            parse_model_config(bad_empty)

        bad_neg = {
            'channels': {'c': {'base_url': 'https://example.invalid/v1'}},
            'models': {'a': {'channel': 'c', 'model_id': 'm-a', 'protocol': 'oai_chat', 'context_window': 16000,
                             'pricing': {'input_per_1m': -0.1}}},
            'selection': {'main': 'a'},
        }
        with self.assertRaises(ModelConfigError):
            parse_model_config(bad_neg)

        bad_cur = {
            'channels': {'c': {'base_url': 'https://example.invalid/v1'}},
            'models': {'a': {'channel': 'c', 'model_id': 'm-a', 'protocol': 'oai_chat', 'context_window': 16000,
                             'pricing': {'input_per_1m': 1.0, 'currency': '人民币'}}},
            'selection': {'main': 'a'},
        }
        with self.assertRaises(ModelConfigError):
            parse_model_config(bad_cur)


if __name__ == '__main__':
    unittest.main()

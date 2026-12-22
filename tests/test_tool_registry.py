"""Unit tests for tool registry schema validation and validator caching."""
from copy import deepcopy
import unittest

from jsonschema import Draft202012Validator, SchemaError
from referencing import Registry as SchemaRegistry

from nova.tools import registry as registry_mod
from nova.tools.registry import Registry, Tool, argument_error


async def _noop_execute(args, ctx):
    return {}


def _uncached_argument_error(schema, args):
    if not isinstance(args, dict):
        return 'Tool arguments must be a JSON object'
    validator = Draft202012Validator(schema, registry=SchemaRegistry())
    error = next(validator.iter_errors(args), None)
    if error is not None:
        path = '/'.join(str(part) for part in error.absolute_path) or '(root)'
        return f'{path}: {error.message}'[:2000]
    return None


class ToolRegistryCacheTests(unittest.TestCase):
    def setUp(self):
        registry_mod._check_schema_cached.cache_clear()
        registry_mod._validator_cached.cache_clear()

    def tearDown(self):
        registry_mod._check_schema_cached.cache_clear()
        registry_mod._validator_cached.cache_clear()

    def test_registry_caches_schema_checks_across_key_orders(self):
        schema_a = {
            'type': 'object',
            'properties': {'count': {'type': 'integer', 'minimum': 1}, 'name': {'type': 'string'}},
            'required': ['name'],
        }
        schema_b = {
            'required': ['name'],
            'properties': {'name': {'type': 'string'}, 'count': {'minimum': 1, 'type': 'integer'}},
            'type': 'object',
        }

        Registry([Tool('sample', _noop_execute, schema=schema_a)])
        info_after_first = registry_mod._check_schema_cached.cache_info()
        self.assertEqual(info_after_first.misses, 1)
        self.assertEqual(info_after_first.hits, 0)

        Registry([Tool('sample', _noop_execute, schema=schema_b)])
        Registry([Tool('sample', _noop_execute, schema=deepcopy(schema_a))])
        info_after_repeats = registry_mod._check_schema_cached.cache_info()
        self.assertEqual(info_after_repeats.misses, 1)
        self.assertEqual(info_after_repeats.hits, 2)

    def test_argument_error_caches_validator_and_preserves_exact_formatting(self):
        schema = {
            'type': 'object',
            '$defs': {'item': {'type': 'integer', 'minimum': 2}},
            'properties': {
                'nested': {
                    'type': 'object',
                    'properties': {'item': {'$ref': '#/$defs/item'}},
                    'required': ['item'],
                    'additionalProperties': False,
                },
                'long_enum': {'type': 'string', 'enum': ['x' * 2500]},
            },
            'required': ['nested'],
            'additionalProperties': False,
        }
        reordered = {
            'additionalProperties': False,
            'required': ['nested'],
            'properties': {
                'long_enum': {'enum': ['x' * 2500], 'type': 'string'},
                'nested': {
                    'additionalProperties': False,
                    'required': ['item'],
                    'properties': {'item': {'$ref': '#/$defs/item'}},
                    'type': 'object',
                },
            },
            '$defs': {'item': {'minimum': 2, 'type': 'integer'}},
            'type': 'object',
        }

        cases = [
            ['not', 'a', 'dict'],
            {},
            {'nested': {'item': 'bad'}},
            {'nested': {'item': 1}},
            {'nested': {'item': 2}, 'extra': True},
            {'nested': {'item': 2}, 'long_enum': 'y'},
            {'nested': {'item': 2}},
            {'nested': {'item': 'bad'}},
        ]
        for args in cases:
            expected = _uncached_argument_error(schema, args)
            actual = argument_error(schema, args)
            self.assertEqual(actual, expected, args)
            self.assertEqual(argument_error(reordered, args), expected, args)
            if isinstance(args, dict) and actual is not None:
                self.assertLessEqual(len(actual), 2000)

        info = registry_mod._validator_cached.cache_info()
        self.assertEqual(info.misses, 1)
        self.assertEqual(info.hits, 13)

    def test_cached_validator_is_isolated_from_caller_schema_mutation(self):
        schema = {
            'type': 'object',
            'properties': {'count': {'type': 'integer'}},
            'required': ['count'],
        }
        original_snapshot = deepcopy(schema)
        Registry([Tool('sample', _noop_execute, schema=schema)])
        self.assertIsNone(argument_error(schema, {'count': 1}))
        self.assertIsNotNone(argument_error(schema, {'count': 'bad'}))

        schema['properties']['count']['type'] = 'string'
        self.assertIsNone(argument_error(original_snapshot, {'count': 1}))
        self.assertIsNotNone(argument_error(original_snapshot, {'count': 'bad'}))
        self.assertIsNone(argument_error(schema, {'count': 'now-valid'}))
        self.assertIsNotNone(argument_error(schema, {'count': 1}))

    def test_invalid_schema_errors_are_not_cached_and_preserve_parity(self):
        invalid_meta = {'type': 'not-a-json-schema-type'}
        for _ in range(3):
            with self.assertRaises(SchemaError):
                Registry([Tool('bad', _noop_execute, schema=invalid_meta)])
        self.assertEqual(registry_mod._check_schema_cached.cache_info().currsize, 0)

        invalid_runtime = {'type': 123}
        for _ in range(2):
            with self.assertRaises(TypeError) as cached_exc:
                argument_error(invalid_runtime, {})
            with self.assertRaises(TypeError) as uncached_exc:
                _uncached_argument_error(invalid_runtime, {})
            self.assertEqual(str(cached_exc.exception), str(uncached_exc.exception))

        for bool_schema, args in [(True, {}), (False, {})]:
            self.assertEqual(argument_error(bool_schema, args), _uncached_argument_error(bool_schema, args))

    def test_non_json_serializable_schema_falls_back_safely(self):
        non_serializable_valid = {'type': 'object', 'x-meta': object()}
        Registry([Tool('custom_meta', _noop_execute, schema=non_serializable_valid)])
        self.assertIsNone(argument_error(non_serializable_valid, {'ok': 1}))
        self.assertEqual(
            argument_error(non_serializable_valid, 'bad'),
            'Tool arguments must be a JSON object',
        )
        self.assertEqual(registry_mod._check_schema_cached.cache_info().currsize, 0)
        self.assertEqual(registry_mod._validator_cached.cache_info().currsize, 0)

        non_serializable_invalid = {'type': object()}
        with self.assertRaises(SchemaError):
            Registry([Tool('custom_bad', _noop_execute, schema=non_serializable_invalid)])

    def test_caches_are_bounded_at_512_entries(self):
        self.assertEqual(registry_mod._check_schema_cached.cache_info().maxsize, 512)
        self.assertEqual(registry_mod._validator_cached.cache_info().maxsize, 512)

        for idx in range(550):
            schema = {'type': 'object', 'properties': {f'field_{idx}': {'type': 'integer'}}}
            Registry([Tool('bounded', _noop_execute, schema=schema)])
            self.assertIsNone(argument_error(schema, {f'field_{idx}': idx}))

        self.assertEqual(registry_mod._check_schema_cached.cache_info().currsize, 512)
        self.assertEqual(registry_mod._validator_cached.cache_info().currsize, 512)

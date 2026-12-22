"""Dataclass/TypedDict -> JSON Schema reflection and lossless wire validation."""
from __future__ import annotations

from dataclasses import MISSING, dataclass, fields, is_dataclass
import math
import types
from typing import Any, Literal, Union, get_args, get_origin, get_type_hints

import jsonschema

from nova.bridge.errors import BRIDGE_INVALID_ARGS, BRIDGE_OUTPUT_DRIFT, NovaError

_VALIDATOR_CACHE: dict[int, tuple[dict[str, Any], jsonschema.Draft202012Validator]] = {}


@dataclass(frozen=True, slots=True)
class EmptyInput:
    """Explicit empty input object for parameterless bridge operations."""


@dataclass(frozen=True, slots=True)
class EmptyOutput:
    """Explicit empty output object for void bridge operations."""


def is_typeddict_type(tp: Any) -> bool:
    return isinstance(tp, type) and issubclass(tp, dict) and hasattr(tp, '__annotations__') and hasattr(tp, '__total__')


def to_wire_value(value: Any) -> Any:
    """Convert dataclasses and tuples into plain JSON-compatible Python values."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if is_dataclass(value) and not isinstance(value, type):
        out: dict[str, Any] = {}
        for f in fields(value):
            val = getattr(value, f.name)
            if val is None and f.default is None:
                # Preserve explicit None only when field accepts None; keep optional keys concise if omitted.
                out[f.name] = None
            else:
                out[f.name] = to_wire_value(val)
        return out
    if isinstance(value, (list, tuple)):
        return [to_wire_value(item) for item in value]
    if isinstance(value, dict):
        return {k: to_wire_value(v) for k, v in value.items()}
    raise TypeError(f'Value of type {type(value).__name__} is not JSON-serializable')


def assert_lossless_json(value: Any, path: str = '') -> None:
    """Verify a value can cross JSON losslessly (no NaN/Inf, no non-str dict keys)."""
    if value is None or isinstance(value, (bool, int, str)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f'Non-finite float at {path or "<root>"}')
        return
    if isinstance(value, list):
        for idx, item in enumerate(value):
            assert_lossless_json(item, f'{path}[{idx}]')
        return
    if isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str):
                raise ValueError(f'Non-string key {k!r} at {path or "<root>"}')
            assert_lossless_json(v, f'{path}.{k}' if path else k)
        return
    raise ValueError(f'Unsupported JSON type {type(value).__name__} at {path or "<root>"}')


def type_to_json_schema(tp: Any, *, _seen: frozenset[Any] = frozenset()) -> dict[str, Any]:
    """Compile a Python type annotation (dataclass/TypedDict/Literal/primitives) to JSON Schema."""
    if tp is Any or tp is object:
        return {}
    if tp is type(None):
        return {'type': 'null'}
    if tp is bool:
        return {'type': 'boolean'}
    if tp is int:
        return {'type': 'integer'}
    if tp is float:
        return {'type': 'number'}
    if tp is str:
        return {'type': 'string'}
    if tp is dict:
        return {'type': 'object'}
    if tp is list or tp is tuple:
        return {'type': 'array'}

    origin = get_origin(tp)
    args = get_args(tp)

    if origin is Literal:
        vals = list(args)
        for v in vals:
            if not isinstance(v, (str, int, float, bool)) and v is not None:
                raise TypeError(f'Unsupported Literal value: {v!r}')
        return {'enum': vals}

    if origin in (Union, types.UnionType):
        schemas = [type_to_json_schema(a, _seen=_seen) for a in args]
        if len(schemas) == 2 and {'type': 'null'} in schemas:
            non_null = schemas[0] if schemas[1] == {'type': 'null'} else schemas[1]
            if 'type' in non_null and isinstance(non_null['type'], str) and set(non_null) == {'type'}:
                return {'type': [non_null['type'], 'null']}
            return {'anyOf': [non_null, {'type': 'null'}]}
        return {'anyOf': schemas}

    if origin in (list, set, frozenset):
        item_schema = type_to_json_schema(args[0], _seen=_seen) if args else {}
        return {'type': 'array', 'items': item_schema}

    if origin is tuple:
        if not args:
            return {'type': 'array'}
        if len(args) == 2 and args[1] is Ellipsis:
            return {'type': 'array', 'items': type_to_json_schema(args[0], _seen=_seen)}
        return {
            'type': 'array',
            'prefixItems': [type_to_json_schema(a, _seen=_seen) for a in args],
            'minItems': len(args),
            'maxItems': len(args),
        }

    if origin is dict:
        if args and args[0] is not str:
            raise TypeError(f'Bridge dict keys must be str, got {args[0]!r}')
        val_schema = type_to_json_schema(args[1], _seen=_seen) if len(args) > 1 else {}
        return {'type': 'object', 'additionalProperties': val_schema if val_schema else True}

    if isinstance(tp, type) and is_dataclass(tp):
        if tp in _seen:
            raise TypeError(f'Recursive dataclass schema is not supported: {tp.__name__}')
        next_seen = _seen | {tp}
        hints = get_type_hints(tp)
        props: dict[str, Any] = {}
        required: list[str] = []
        for f in fields(tp):
            ft = hints.get(f.name, Any)
            props[f.name] = type_to_json_schema(ft, _seen=next_seen)
            if f.default is MISSING and f.default_factory is MISSING:
                required.append(f.name)
        schema: dict[str, Any] = {
            'type': 'object',
            'properties': props,
            'additionalProperties': False,
        }
        if required:
            schema['required'] = required
        return schema

    if is_typeddict_type(tp):
        if tp in _seen:
            raise TypeError(f'Recursive TypedDict schema is not supported: {tp.__name__}')
        next_seen = _seen | {tp}
        hints = get_type_hints(tp)
        req_keys = getattr(tp, '__required_keys__', frozenset(hints.keys() if getattr(tp, '__total__', True) else ()))
        props = {name: type_to_json_schema(ft, _seen=next_seen) for name, ft in hints.items()}
        schema = {
            'type': 'object',
            'properties': props,
            'additionalProperties': False,
        }
        if req_keys:
            schema['required'] = sorted(req_keys)
        return schema

    raise TypeError(f'Unsupported bridge schema type: {tp!r}')


def get_validator(tp: Any) -> tuple[dict[str, Any], jsonschema.Draft202012Validator]:
    key = id(tp)
    cached = _VALIDATOR_CACHE.get(key)
    if cached is not None:
        return cached
    schema = type_to_json_schema(tp)
    jsonschema.Draft202012Validator.check_schema(schema)
    validator = jsonschema.Draft202012Validator(schema)
    _VALIDATOR_CACHE[key] = (schema, validator)
    return schema, validator


def validate_schema(value: Any, tp: Any, *, direction: Literal['input', 'output', 'chunk'] = 'input') -> Any:
    """Validate and normalize ``value`` against ``tp``, raising structured NovaError on failure."""
    code = BRIDGE_INVALID_ARGS if direction == 'input' else BRIDGE_OUTPUT_DRIFT
    try:
        wire = to_wire_value(value)
        assert_lossless_json(wire)
    except (TypeError, ValueError) as exc:
        raise NovaError(
            code,
            f'请求参数不可序列化：{exc}' if direction == 'input' else f'响应数据漂移：{exc}',
            retryable=False,
        ) from None

    _, validator = get_validator(tp)
    errors = sorted(validator.iter_errors(wire), key=lambda e: list(e.absolute_path))
    if errors:
        field_errors: dict[str, str] = {}
        messages: list[str] = []
        for err in errors[:8]:
            path = '.'.join(str(p) for p in err.absolute_path)
            if not path and err.validator == 'required' and isinstance(err.message, str):
                field_name = err.message.split("'")[1] if "'" in err.message else '_root'
                field_errors[field_name] = '缺少必填项'
                messages.append(f'缺少必填字段 {field_name}')
            elif not path and err.validator == 'additionalProperties':
                field_errors['_root'] = err.message
                messages.append(err.message)
            else:
                key = path or '_root'
                field_errors[key] = err.message
                messages.append(f'{key}: {err.message}' if path else err.message)
        summary = '；'.join(messages)
        raise NovaError(
            code,
            f'参数校验失败：{summary}' if direction == 'input' else f'接口返回结构与契约不一致：{summary}',
            retryable=False,
            field_errors=field_errors if direction == 'input' else None,
            details={'direction': direction} if direction != 'input' else None,
        )
    return wire

"""Tools are trusted Python modules, not sandboxed plugins."""
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Awaitable, Callable
from nova.core.types import ToolContext, ToolResult
import json
import re
from jsonschema import Draft202012Validator
from referencing import Registry as SchemaRegistry


@lru_cache(maxsize=512)
def _check_schema_cached(schema_json: str) -> None:
    Draft202012Validator.check_schema(json.loads(schema_json))


@lru_cache(maxsize=512)
def _validator_cached(schema_json: str) -> Draft202012Validator:
    return Draft202012Validator(json.loads(schema_json), registry=SchemaRegistry())


def _canonical_schema_json(schema) -> str | None:
    try:
        return json.dumps(schema, sort_keys=True)
    except (TypeError, ValueError):
        return None


def _check_schema(schema) -> None:
    schema_json = _canonical_schema_json(schema)
    if schema_json is None:
        Draft202012Validator.check_schema(schema)
        return
    _check_schema_cached(schema_json)


def _validator_for(schema) -> Draft202012Validator:
    schema_json = _canonical_schema_json(schema)
    if schema_json is None:
        return Draft202012Validator(schema, registry=SchemaRegistry())
    return _validator_cached(schema_json)


def argument_error(schema, args):
    """No coercion or network schema resolution; return a bounded user-facing error."""
    if not isinstance(args, dict):
        return 'Tool arguments must be a JSON object'
    validator = _validator_for(schema)
    error = next(validator.iter_errors(args), None)
    if error is not None:
        path = '/'.join(str(part) for part in error.absolute_path) or '(root)'
        return f'{path}: {error.message}'[:2000]
    return None


@dataclass(frozen=True)
class Tool:
    name: str
    execute: Callable[[dict, ToolContext], Awaitable[dict | ToolResult]]
    version: str = '1'
    schema: dict = field(default_factory=lambda: {'type': 'object'})
    description: str = ''
    requires_approval: bool = False
    may_have_effect: bool = True
    concurrent_safe: bool = False
    guidance: tuple[str, ...] = ()
    # Synchronous, read-only preparation. Called again before dispatch.
    preview: Callable[[dict, ToolContext], dict] | None = None
    # Authority expansion must be confirmed by a person, even in auto/smart mode.
    requires_user_approval: bool = False
    user_approval_when: Callable | None = field(default=None, repr=False)

    available: Callable[[], bool] | None = field(default=None, repr=False)
    output_limit: int | None = None

    def needs_user_approval(self, args):
        return self.requires_user_approval or bool(self.user_approval_when and self.user_approval_when(args))


class Registry:
    def __init__(self, tools=()):
        self._tools = {}
        self._visibility_policy = None
        for tool in tools:
            if not re.fullmatch(r'[a-z][a-z0-9_]{0,63}', tool.name):
                raise ValueError('Invalid tool name')
            if tool.name == 'ask_user':
                raise ValueError('Reserved tool name: ask_user')
            if type(tool.may_have_effect) is not bool:
                raise ValueError('may_have_effect must be boolean')
            if not isinstance(tool.guidance, tuple) or any(not isinstance(r, str) for r in tool.guidance):
                raise ValueError('guidance must be a tuple of strings')
            if tool.name in self._tools:
                raise ValueError(f'Duplicate tool: {tool.name}')
            if not tool.version:
                raise ValueError('Tool version required')
            if tool.output_limit is not None and (type(tool.output_limit) is not int or tool.output_limit <= 0):
                raise ValueError('output_limit must be a positive integer')
            _check_schema(tool.schema)
            self._tools[tool.name] = tool

    def set_visibility_policy(self, policy):
        self._visibility_policy = policy

    def get(self, name):
        tool = self._tools.get(name)
        return tool if tool and (tool.available is None or tool.available()) else None

    def declared(self):
        return tuple(self._tools.values())

    def available_tools(self):
        return tuple(t for t in self._tools.values() if t.available is None or t.available())

    def is_deferred(self, name):
        tool = self.get(name)
        if tool is None or self._visibility_policy is None:
            return False
        return bool(self._visibility_policy.is_deferred(tool))

    def schemas(self, *, include_deferred=False):
        available = self.available_tools()
        if not include_deferred and self._visibility_policy is not None:
            visible = self._visibility_policy.visible_tools(available)
        else:
            visible = available
        return tuple(json.loads(json.dumps({'name': t.name, 'version': t.version,
                     'description': t.description, 'parameters': t.schema}))
                     for t in visible)

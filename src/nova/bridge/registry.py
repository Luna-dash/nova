"""Declarative BridgePluginSpec / OpSpec / TopicSpec and static-validated BridgeRegistry."""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any, AsyncIterator, Awaitable, Callable, Literal

from nova.bridge.cancel import CancelToken
from nova.bridge.schema import type_to_json_schema

Surface = Literal['desktop', 'remote', 'cli']
OpKind = Literal['query', 'mutation', 'stream']
LockPolicy = Literal['none', 'mutation']
SessionGuard = Literal['none', 'active', 'idle']
ExecutionMode = Literal['inline', 'concurrent']

_PLUGIN_ID_RE = re.compile(r'^[a-z][a-z0-9_]{0,31}$')
_OP_NAME_RE = re.compile(r'^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$')
_TOPIC_PATTERN_RE = re.compile(r'^[a-z][a-z0-9_.*:-]{0,63}$')
_NOVALINK_TOPIC_RE = re.compile(r'^[a-z0-9][a-z0-9._:-]{0,39}$')
_CACHE_SCOPE_RE = re.compile(r'^[a-zA-Z0-9._:/{}-]{1,64}$')
_VALID_SURFACES = frozenset({'desktop', 'remote', 'cli'})


@dataclass(frozen=True, slots=True)
class Principal:
    surface: Surface = 'desktop'
    owner: str | None = None
    client: str = 'desktop'


@dataclass(frozen=True, slots=True)
class AccessPolicy:
    surfaces: frozenset[Surface] = frozenset({'desktop'})
    require_owner_on_remote: bool = False
    require_globally_idle_on_remote: bool = False
    remote_input_adapter: Callable[[dict[str, Any], Any], dict[str, Any]] | None = None
    remote_output_adapter: Callable[[Any, Any], Any] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, 'surfaces', frozenset(self.surfaces))


@dataclass(frozen=True, slots=True)
class OpSpec:
    name: str
    handler: Callable[[Any, Any], Awaitable[Any] | AsyncIterator[Any]]
    input_schema: type
    output_schema: type
    chunk_schema: type | None = None
    kind: OpKind = 'query'
    lock: LockPolicy = 'none'
    session_guard: SessionGuard = 'none'
    session_field: str = 'session'
    execution: ExecutionMode = 'inline'
    max_concurrency: int = 32
    dedupe_key: Callable[[dict[str, Any]], str] | None = None
    timeout_ms: int = 30_000
    idempotent: bool = False
    prepare: Callable[[Any, dict[str, Any]], Awaitable[Any]] | None = None
    access: AccessPolicy = field(default_factory=AccessPolicy)
    cache_scope: str | None = None
    cache_ttl: int = 300
    invalidates: tuple[str, ...] = ()
    emits: tuple[str, ...] = ()
    description: str = ''

    @property
    def effective_require_owner_on_remote(self) -> bool:
        if 'remote' not in self.access.surfaces:
            return False
        return bool(self.access.require_owner_on_remote or self.kind == 'mutation' or self.idempotent)

    def runtime_meta(self) -> dict[str, Any]:
        return {
            'kind': self.kind,
            'timeout_ms': self.timeout_ms,
            'idempotent': self.idempotent,
            'cacheable': bool(self.cache_scope),
            'surfaces': sorted(self.access.surfaces),
        }


@dataclass(frozen=True, slots=True)
class TopicSpec:
    pattern: str
    payload_schema: type
    surfaces: frozenset[Surface] = frozenset({'desktop', 'remote'})
    novalink_topic: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, 'surfaces', frozenset(self.surfaces))


@dataclass(frozen=True, slots=True)
class BridgePluginSpec:
    id: str
    ops: tuple[OpSpec, ...]
    topics: tuple[TopicSpec, ...] = ()
    feature_flag: str | None = None
    startup: Callable[[Any], Awaitable[None] | None] | None = None
    on_runtime_change: Callable[[Any, dict[str, Any]], Awaitable[None] | None] | None = None
    close: Callable[[Any], Awaitable[None] | None] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, 'ops', tuple(self.ops))
        object.__setattr__(self, 'topics', tuple(self.topics))


@dataclass(slots=True)
class _RegisteredPlugin:
    spec: BridgePluginSpec
    generation: int
    cancel_token: CancelToken


class BridgeRegistry:
    """Authoritative registry of BridgePluginSpecs with assembly-time invariant checks."""

    def __init__(self) -> None:
        self._plugins: dict[str, _RegisteredPlugin] = {}
        self._order: list[str] = []
        self._ops: dict[str, tuple[str, OpSpec]] = {}
        self._topics: dict[str, tuple[str, TopicSpec]] = {}
        self._generation = 0

    @property
    def plugins(self) -> tuple[BridgePluginSpec, ...]:
        return tuple(self._plugins[pid].spec for pid in self._order if pid in self._plugins)

    @property
    def ops(self) -> dict[str, OpSpec]:
        return {name: spec for name, (_, spec) in self._ops.items()}

    @property
    def topics(self) -> dict[str, TopicSpec]:
        return {pat: spec for pat, (_, spec) in self._topics.items()}

    def get_op(self, name: str) -> tuple[BridgePluginSpec, OpSpec, CancelToken] | None:
        entry = self._ops.get(name)
        if entry is None:
            return None
        pid, spec = entry
        reg = self._plugins.get(pid)
        if reg is None:
            return None
        return reg.spec, spec, reg.cancel_token

    def plugin_token(self, plugin_id: str) -> CancelToken | None:
        reg = self._plugins.get(plugin_id)
        return reg.cancel_token if reg is not None else None

    def _validate_plugin(self, plugin: BridgePluginSpec) -> None:
        if not isinstance(plugin, BridgePluginSpec):
            raise ValueError('BridgeRegistry.register expects a BridgePluginSpec')
        if not isinstance(plugin.id, str) or not _PLUGIN_ID_RE.fullmatch(plugin.id):
            raise ValueError(f'Invalid bridge plugin id: {plugin.id!r}')
        if plugin.id in self._plugins:
            raise ValueError(f'Duplicate bridge plugin id: {plugin.id}')

        seen_ops: set[str] = set()
        for op in plugin.ops:
            if not isinstance(op, OpSpec):
                raise ValueError(f'Plugin {plugin.id}: expected OpSpec')
            if not _OP_NAME_RE.fullmatch(op.name):
                raise ValueError(f'Plugin {plugin.id}: invalid op name {op.name!r}')
            ns = op.name.split('.', 1)[0]
            if ns != plugin.id:
                raise ValueError(f'Plugin {plugin.id}: op {op.name!r} namespace must match plugin id')
            if op.name in seen_ops or op.name in self._ops:
                raise ValueError(f'Duplicate bridge op: {op.name}')
            seen_ops.add(op.name)

            if not callable(op.handler):
                raise ValueError(f'Op {op.name}: handler must be callable')
            if op.kind not in ('query', 'mutation', 'stream'):
                raise ValueError(f'Op {op.name}: invalid kind {op.kind!r}')
            if op.lock not in ('none', 'mutation'):
                raise ValueError(f'Op {op.name}: invalid lock {op.lock!r}')
            if op.session_guard not in ('none', 'active', 'idle'):
                raise ValueError(f'Op {op.name}: invalid session_guard {op.session_guard!r}')
            if op.execution not in ('inline', 'concurrent'):
                raise ValueError(f'Op {op.name}: invalid execution {op.execution!r}')
            if not op.access.surfaces or not op.access.surfaces.issubset(_VALID_SURFACES):
                raise ValueError(f'Op {op.name}: invalid surfaces {op.access.surfaces!r}')
            if op.timeout_ms < 1000 or op.timeout_ms > 300_000:
                raise ValueError(f'Op {op.name}: timeout_ms {op.timeout_ms} out of bounds [1000, 300000]')

            if op.kind == 'stream':
                if op.chunk_schema is None:
                    raise ValueError(f'Stream op {op.name} must declare chunk_schema')
                if op.idempotent:
                    raise ValueError(f'Stream op {op.name} cannot be idempotent')
                if op.effective_require_owner_on_remote:
                    raise ValueError(
                        f'Remote stream op {op.name} cannot require owner under NovaLink Protocol v3'
                    )
            else:
                if op.chunk_schema is not None:
                    raise ValueError(f'Non-stream op {op.name} must not declare chunk_schema')

            if op.idempotent:
                if op.lock != 'mutation' or op.execution != 'inline':
                    raise ValueError(
                        f'Idempotent op {op.name} must use lock="mutation" and execution="inline"'
                    )

            if 'remote' in op.access.surfaces and op.kind == 'mutation':
                if not op.invalidates:
                    raise ValueError(
                        f'Remote mutation op {op.name} must declare non-empty invalidates (use ("noop",) if none)'
                    )

            if op.cache_scope is not None:
                if op.cache_scope == 'noop':
                    raise ValueError(f'Op {op.name}: cache_scope cannot be reserved token "noop"')
                if not _CACHE_SCOPE_RE.fullmatch(op.cache_scope):
                    raise ValueError(f'Op {op.name}: invalid cache_scope {op.cache_scope!r}')

            # Verify schemas compile cleanly to lossless JSON Schema.
            type_to_json_schema(op.input_schema)
            type_to_json_schema(op.output_schema)
            if op.chunk_schema is not None:
                type_to_json_schema(op.chunk_schema)

        seen_topics: set[str] = set()
        for topic in plugin.topics:
            if not isinstance(topic, TopicSpec):
                raise ValueError(f'Plugin {plugin.id}: expected TopicSpec')
            if not _TOPIC_PATTERN_RE.fullmatch(topic.pattern):
                raise ValueError(f'Plugin {plugin.id}: invalid topic pattern {topic.pattern!r}')
            if topic.pattern in seen_topics or topic.pattern in self._topics:
                raise ValueError(f'Duplicate bridge topic: {topic.pattern}')
            seen_topics.add(topic.pattern)
            if not topic.surfaces or not topic.surfaces.issubset(_VALID_SURFACES):
                raise ValueError(f'Topic {topic.pattern}: invalid surfaces {topic.surfaces!r}')
            if topic.novalink_topic is not None and not _NOVALINK_TOPIC_RE.fullmatch(topic.novalink_topic):
                raise ValueError(
                    f'Topic {topic.pattern}: invalid novalink_topic {topic.novalink_topic!r} '
                    f'(must match ^[a-z0-9][a-z0-9._:-]{{0,39}}$)'
                )
            type_to_json_schema(topic.payload_schema)

    def register(self, plugin: BridgePluginSpec) -> None:
        self._validate_plugin(plugin)
        self._generation += 1
        token = CancelToken()
        self._plugins[plugin.id] = _RegisteredPlugin(spec=plugin, generation=self._generation, cancel_token=token)
        self._order.append(plugin.id)
        for op in plugin.ops:
            self._ops[op.name] = (plugin.id, op)
        for topic in plugin.topics:
            self._topics[topic.pattern] = (plugin.id, topic)

    def unregister(self, plugin_id: str, *, reason: str = 'plugin_unloaded') -> BridgePluginSpec | None:
        reg = self._plugins.pop(plugin_id, None)
        if reg is None:
            return None
        if plugin_id in self._order:
            self._order.remove(plugin_id)
        for op in reg.spec.ops:
            self._ops.pop(op.name, None)
        for topic in reg.spec.topics:
            self._topics.pop(topic.pattern, None)
        reg.cancel_token.cancel(reason)
        reg.cancel_token.dispose()
        return reg.spec

    def cancel_plugin(self, plugin_id: str, *, reason: str = 'plugin_disabled') -> None:
        """Cancel all in-flight ops for a plugin and rotate its generation token."""
        reg = self._plugins.get(plugin_id)
        if reg is None:
            return
        old = reg.cancel_token
        self._generation += 1
        reg.generation = self._generation
        reg.cancel_token = CancelToken()
        old.cancel(reason)
        old.dispose()

    def describe(self, *, surface: Surface | None = None) -> dict[str, Any]:
        ops_meta: dict[str, Any] = {}
        for name in sorted(self._ops):
            _, op = self._ops[name]
            if surface is not None and surface not in op.access.surfaces:
                continue
            ops_meta[name] = op.runtime_meta()
        return {
            'plugins': [pid for pid in self._order if pid in self._plugins],
            'ops': ops_meta,
        }

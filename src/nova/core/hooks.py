"""Trusted async lifecycle policies. No dynamic imports, shell runner or sandbox claims."""
import asyncio
from dataclasses import dataclass, field
import json
import math
import re
from types import MappingProxyType


CONTROL = {
    'model.before_request': frozenset({'Pass', 'Inject', 'Pause'}),
    'tool.before_execute': frozenset({'Pass', 'DenyTool', 'Pause'}),
    'run.before_finish': frozenset({'Pass', 'Continue', 'Pause'}),
}
FACTS = frozenset({'run.started', 'input.applied', 'tool.after_execute', 'run.finished'})


@dataclass(frozen=True)
class HookEvent:
    name: str
    session_id: str
    run_id: str
    boundary: str
    source_seq: int
    payload: dict = field(default_factory=dict)
    origin: str = 'host'


@dataclass(frozen=True)
class Pass:
    pass


@dataclass(frozen=True)
class Inject:
    key: str
    content: str


@dataclass(frozen=True)
class Continue:
    key: str
    content: str


@dataclass(frozen=True)
class DenyTool:
    reason: str


@dataclass(frozen=True)
class Pause:
    reason: str


@dataclass(frozen=True)
class HookSpec:
    id: str
    events: tuple[str, ...]
    revision: str = '1'
    order: int = 0
    timeout: float = 5.0
    failure_mode: str = 'skip'
    capabilities: frozenset[str] = frozenset()
    activity: str = ''  # Trusted display label, never model context.


class HookContext:
    """Namespaced JSON state only; intentionally no Controller/Store public API."""
    def __init__(self, store, event, spec, cancelled, progress_sink=None):
        self.__store, self.event, self.spec = store, event, spec
        self.cancelled = cancelled
        self.__progress_sink = progress_sink
        self.__active = True

    def progress(self, text):
        """Best-effort display signal, never part of model context."""
        self._check()
        if self.__progress_sink is not None:
            try:
                self.__progress_sink(self.event.run_id, self.spec.id, str(text)[:2000])
            except Exception:
                pass

    def close(self):
        self.__active = False

    def _check(self):
        if not self.__active or self.cancelled.is_set():
            raise asyncio.CancelledError()

    def get_state(self):
        self._check()
        return self.__store.hook_state(self.event.run_id, self.spec.id, self.spec.revision)

    def set_state(self, value):
        self._check()
        if not isinstance(value, dict) or len(json.dumps(value)) > 16000:
            raise ValueError('Hook state must be a bounded JSON object')
        self.__store.set_hook_state(self.event.run_id, self.spec.id, self.spec.revision, value)


class HookRegistry:
    def __init__(self):
        self._handlers = {}

    def register(self, spec, handler, *, granted=frozenset()):
        if not isinstance(spec, HookSpec) or not re.fullmatch(r'[a-z][a-z0-9_.-]{0,95}', spec.id):
            raise ValueError('Invalid hook spec')
        if spec.id in self._handlers:
            raise ValueError('Duplicate hook id')
        if (not spec.revision or not spec.events or
                any(e not in CONTROL and e not in FACTS for e in spec.events) or
                spec.failure_mode not in ('skip', 'pause') or
                not math.isfinite(spec.timeout) or not 0 < spec.timeout <= 65 or
                not callable(handler)):
            raise ValueError('Invalid hook registration')
        if not spec.capabilities <= frozenset(granted):
            raise ValueError('Hook capabilities were not granted by host')
        if not spec.capabilities <= {'Inject', 'Continue', 'DenyTool', 'Pause'}:
            raise ValueError('Unknown hook capability')
        if spec.failure_mode == 'pause' and 'Pause' not in spec.capabilities:
            raise ValueError('Required hook needs Pause capability')
        self._handlers[spec.id] = (spec, handler)

    def snapshot(self):
        return tuple(sorted(self._handlers.values(), key=lambda row: (row[0].order, row[0].id)))


class HookRunner:
    def __init__(self, store, session, registry, cancelled, *, budget=65, progress_sink=None,
                 activity_sink=None):
        self.store, self.session = store, session
        self.handlers = registry.snapshot()  # Frozen for this run.
        self.cancelled, self.budget = cancelled, budget
        self.progress_sink = progress_sink
        self.activity_sink = activity_sink

    async def dispatch(self, name, run, boundary, payload=None):
        if name not in CONTROL and name not in FACTS:
            raise ValueError('Unknown host hook event')
        if self.store.run(run)['session_id'] != self.session:
            raise ValueError('Cross-session hook event')
        event = HookEvent(name, self.session, run, boundary,
                          self.store.latest_event_seq(self.session),
                          MappingProxyType(json.loads(json.dumps(payload or {}))))
        decisions = []
        deadline = asyncio.get_running_loop().time() + self.budget
        for spec, handler in self.handlers:
            if name not in spec.events:
                continue
            if self.cancelled.is_set():
                raise asyncio.CancelledError()
            context = HookContext(self.store, event, spec, self.cancelled, self.progress_sink)
            if spec.activity and self.activity_sink:
                self.activity_sink(run, spec, True)
            try:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise TimeoutError('Hook dispatch budget exhausted')
                async with asyncio.timeout(min(spec.timeout, remaining)):
                    result = await handler(event, context)
                if self.cancelled.is_set():
                    raise asyncio.CancelledError()
                allowed = CONTROL.get(name, frozenset({'Pass'}))
                kind = type(result).__name__
                if type(result) not in (Pass, Inject, Continue, DenyTool, Pause) or kind not in allowed:
                    raise ValueError('Illegal hook decision for event')
                if kind != 'Pass' and kind not in spec.capabilities:
                    raise ValueError('Hook decision exceeds granted capabilities')
                if isinstance(result, (Inject, Continue)):
                    if not result.key or len(result.key) > 128 or not result.content.strip() or len(result.content) > 8000:
                        raise ValueError('Invalid context item')
                if isinstance(result, (Pause, DenyTool)) and (not result.reason.strip() or len(result.reason) > 2000):
                    raise ValueError('Invalid hook reason')
                self.store.hook_audit(run, spec.id, name, boundary, kind)
                decisions.append((spec, result))
                if isinstance(result, (Pause, DenyTool)):
                    break
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.store.hook_audit(run, spec.id, name, boundary, 'error',
                                      {'type': type(exc).__name__, 'message': str(exc)[:1000]})
                if spec.failure_mode == 'pause' and name in CONTROL:
                    decisions.append((spec, Pause(f'{spec.id}: check unavailable')))
                    break
            finally:
                context.close()
                if spec.activity and self.activity_sink:
                    self.activity_sink(run, spec, False)
        return decisions

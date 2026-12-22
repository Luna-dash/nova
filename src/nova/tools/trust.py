"""Host-issued approval capabilities, not a sandbox for untrusted Python.

Bindings belong to one exact Tool instance. Copies, wrappers and mutations must
be explicitly rebound by their trusted factory; names and schemas grant nothing.
"""
from dataclasses import dataclass
import json
from uuid import uuid4
import weakref

_BINDINGS = {}
_IMPLEMENTATIONS = {}
_KINDS = frozenset({
    'workspace_read', 'bookkeeping', 'local_file', 'code_execution',
    'browser_execute', 'credential_request', 'memory_write',
})


class _CallableIdentity:
    """Identity guard for Tool callables that never pins Controller/Plugin graphs.

    Because the live Tool instance strongly owns its own ``execute``/``preview``/
    ``user_approval_when`` attributes, a weak reference stays alive for as long
    as the attribute is untouched. If the attribute is mutated and the old
    callable is collected, the weakref immediately resolves to ``None``, which
    prevents address-reuse (ABA) false matches and ``__eq__`` spoofing.
    """

    __slots__ = ('_ref', '_direct')

    def __init__(self, value):
        if value is None:
            self._ref = None
            self._direct = None
            return
        try:
            self._ref = weakref.ref(value)
            self._direct = None
        except TypeError:
            self._ref = None
            self._direct = value

    def matches(self, other) -> bool:
        if self._ref is not None:
            target = self._ref()
            return target is not None and target is other
        return self._direct is other


def _schema_json(schema) -> str:
    return json.dumps(schema, sort_keys=True, allow_nan=False)


@dataclass(frozen=True, slots=True)
class _Contract:
    name: str
    version: str
    execute: _CallableIdentity
    preview: _CallableIdentity
    requires_approval: bool
    may_have_effect: bool
    requires_user_approval: bool
    user_approval_when: _CallableIdentity
    schema_json: str

    @classmethod
    def capture(cls, tool) -> '_Contract':
        return cls(
            name=tool.name,
            version=tool.version,
            execute=_CallableIdentity(tool.execute),
            preview=_CallableIdentity(tool.preview),
            requires_approval=tool.requires_approval,
            may_have_effect=tool.may_have_effect,
            requires_user_approval=tool.requires_user_approval,
            user_approval_when=_CallableIdentity(tool.user_approval_when),
            schema_json=_schema_json(tool.schema),
        )

    def matches(self, tool) -> bool:
        return (
            self.name == tool.name
            and self.version == tool.version
            and self.execute.matches(tool.execute)
            and self.preview.matches(tool.preview)
            and self.requires_approval == tool.requires_approval
            and self.may_have_effect == tool.may_have_effect
            and self.requires_user_approval == tool.requires_user_approval
            and self.user_approval_when.matches(tool.user_approval_when)
            and self.schema_json == _schema_json(tool.schema)
        )


@dataclass(frozen=True, slots=True)
class _Entry:
    ref: weakref.ref
    contract: _Contract
    value: str


def _store_entry(table: dict, tool, value: str) -> None:
    key = id(tool)

    def discard(ref):
        current = table.get(key)
        if current is not None and current.ref is ref:
            table.pop(key, None)

    table[key] = _Entry(weakref.ref(tool, discard), _Contract.capture(tool), value)


def _lookup_entry(table: dict, tool) -> _Entry | None:
    entry = table.get(id(tool))
    if entry is None or entry.ref() is not tool:
        return None
    return entry


def bind_approval(tool, kind):
    """Called only by trusted factories after all guards and previews are set."""
    if kind not in _KINDS:
        raise ValueError('Unknown approval capability')
    _store_entry(_BINDINGS, tool, kind)
    # Issuing authority is a policy change even when implementation is unchanged.
    _IMPLEMENTATIONS.pop(id(tool), None)
    return tool


def approval_kind(tool):
    entry = _lookup_entry(_BINDINGS, tool)
    if entry is None:
        return None
    try:
        return entry.value if entry.contract.matches(tool) else None
    except (ValueError, TypeError):
        return None


def bind_tools(tools, kind):
    return [bind_approval(tool, kind) for tool in tools]


def approval_revision(tool):
    """Opaque identity for the exact live implementation and policy contract.

    Kept outside Tool so shallow/deep/dataclass copies cannot inherit it.
    Contract changes invalidate pending approvals, not just fast-path routing.
    """
    entry = _lookup_entry(_IMPLEMENTATIONS, tool)
    if entry is not None and entry.contract.matches(tool):
        return entry.value

    revision = uuid4().hex
    _store_entry(_IMPLEMENTATIONS, tool, revision)
    return revision

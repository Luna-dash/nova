"""Single immutable typed capability root for CLI, desktop, and subagent assembly."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from typing import Any


def _resolve_path(value: Any) -> Path | None:
    if value is None:
        return None
    try:
        return Path(value).resolve()
    except OSError:
        return Path(os.path.abspath(str(value)))


def _bounded_timeout(raw: Any) -> float | int | None:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw > 0:
        return raw
    return None


def _sequence_field(raw: Any, field_name: str) -> tuple[Any, ...]:
    """Reject bare str/bytes/Path so sequence policies never split into characters."""
    if raw is None:
        return ()
    if isinstance(raw, (str, bytes, bytearray, Path)):
        raise TypeError(f'{field_name} must be a sequence, not {type(raw).__name__}')
    return tuple(raw)


@dataclass(frozen=True)
class RuntimeCapabilities:
    """Immutable effective runtime capability and path-policy snapshot.

    Normalizes CLI argparse namespaces, desktop bridge args, and test stubs once
    at the composition boundary so core assembly, delegation, bridge policies,
    and startup diagnostics consume one authoritative source of truth.
    """

    home: Path | None = None
    config_dir: Path | None = None
    protected_paths: tuple[Path, ...] = ()
    native_denied_paths: tuple[Any, ...] = ()
    denied_paths: tuple[Any, ...] = ()
    file_scope: str = 'workspace'
    trusted_paths: tuple[str, ...] = ()

    enable_file_writes: bool = False
    enable_code_run: bool = True
    enable_web: bool = False
    enable_gui: bool = False
    enable_projects: bool = False
    enable_skills: bool = False
    # CLI --enable-codegraph forces readiness; desktop enable_codegraph_plugin
    # delegates readiness to host-managed ProjectCodeGraph.
    enable_codegraph: bool = False
    enable_codegraph_plugin: bool = False
    enable_memory_cadence: bool = True
    enable_task_memory: bool = False
    auto_project_rules: bool = True
    defer_tools: bool = True
    allow_questions: bool = True
    approval_mode: str = 'trusted'

    subagent_host_execute: bool = False
    hook_denied_tools: frozenset[str] = frozenset()
    session_models: tuple[str, ...] | None = None
    run_timeout: float | int | None = None
    unattended_notice: str | None = None

    @classmethod
    def from_namespace(cls, args: Any) -> RuntimeCapabilities:
        if isinstance(args, cls):
            return args
        home = _resolve_path(getattr(args, 'home', None))
        raw_cfg = getattr(args, 'config_dir', None)
        config_dir = _resolve_path(raw_cfg) if raw_cfg is not None else home
        protected = tuple(dict.fromkeys(p for p in (home, config_dir) if p is not None))
        native_denied = _sequence_field(getattr(args, 'deny_path', None), 'deny_path')
        denied = (*protected, *native_denied)
        file_scope = getattr(args, 'file_scope', 'workspace') or 'workspace'
        raw_trusted = _sequence_field(getattr(args, 'trusted_paths', None), 'trusted_paths')
        trusted_paths = tuple(str(p) for p in raw_trusted if str(p).strip())
        raw_session_models = getattr(args, 'session_models', None)
        session_models = (
            _sequence_field(raw_session_models, 'session_models')
            if raw_session_models is not None
            else None
        )
        raw_denied_tools = _sequence_field(getattr(args, 'hook_denied_tools', None), 'hook_denied_tools')
        raw_approval = getattr(args, 'approval_mode', 'trusted') or 'trusted'
        if raw_approval == 'smart':
            raw_approval = 'trusted'
        return cls(
            home=home,
            config_dir=config_dir,
            protected_paths=protected,
            native_denied_paths=native_denied,
            denied_paths=denied,
            file_scope=file_scope,
            trusted_paths=trusted_paths,
            enable_file_writes=bool(getattr(args, 'enable_file_writes', False)),
            enable_code_run=bool(getattr(args, 'enable_code_run', True)),
            enable_web=bool(getattr(args, 'enable_web', False)),
            enable_gui=bool(getattr(args, 'enable_gui', False)),
            enable_projects=bool(getattr(args, 'enable_projects', False)),
            enable_skills=bool(getattr(args, 'enable_skills', False)),
            enable_codegraph=bool(getattr(args, 'enable_codegraph', False)),
            enable_codegraph_plugin=bool(getattr(args, 'enable_codegraph_plugin', False)),
            enable_memory_cadence=bool(getattr(args, 'enable_memory_cadence', True)),
            enable_task_memory=bool(getattr(args, 'enable_task_memory', False)),
            auto_project_rules=bool(getattr(args, 'auto_project_rules', True)),
            defer_tools=bool(getattr(args, 'defer_tools', True)),
            allow_questions=bool(getattr(args, 'allow_questions', True)),
            approval_mode=raw_approval,
            subagent_host_execute=bool(getattr(args, 'subagent_host_execute', False)),
            hook_denied_tools=frozenset(raw_denied_tools),
            session_models=session_models,
            run_timeout=_bounded_timeout(getattr(args, 'run_timeout', None)),
            unattended_notice=getattr(args, 'unattended_notice', None),
        )

    @property
    def code_run_effective(self) -> bool:
        return bool(self.enable_code_run and 'code_run' not in self.hook_denied_tools)

    @property
    def file_writes_effective(self) -> bool:
        return bool(self.enable_file_writes and not ({'file_write', 'file_patch'} <= self.hook_denied_tools))

    @property
    def can_write(self) -> bool:
        return bool(self.code_run_effective or self.file_writes_effective)

    @property
    def can_execute(self) -> bool:
        return bool(self.subagent_host_execute and self.code_run_effective)

    @property
    def history_cross_session_available(self) -> bool:
        return self.code_run_effective

    def protected_paths_with(self, *extras: Any) -> tuple[Path, ...]:
        resolved_extras = tuple(p for p in (_resolve_path(x) for x in extras) if p is not None)
        return tuple(dict.fromkeys((*self.protected_paths, *resolved_extras)))

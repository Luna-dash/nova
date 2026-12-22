"""NOVA Bridge v2 plugin: desktop runtime options & settings.toml execution parameters."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
from typing import Any

from nova.bridge.errors import BRIDGE_INVALID_ARGS, NovaError
from nova.bridge.legacy_compat import LegacyCompatTable
from nova.bridge.model_config import commit_model_config_change
from nova.bridge.registry import AccessPolicy, BridgePluginSpec, OpSpec, TopicSpec
from nova.bridge.runtime import BridgeCallContext
from nova.bridge.schema import EmptyInput


@dataclass(frozen=True, slots=True)
class RuntimeExecutionSettings:
    context_profile: str | None = None
    tool_result_view: str = 'compact'
    context_plugins: list[str] | None = None
    max_steps: int = 180
    run_timeout: float = 0.0
    question_timeout: float | None = None
    model_retries: int | None = None
    model_retry_timeout: float | None = None
    tool_batch_chars: int | None = None
    file_read_chars: int | None = None
    code_run_chars: int | None = None
    context_offset: int | None = None
    context_prepare: int | None = None
    context_trigger: int | None = None
    context_target: int | None = None
    context_note: int | None = None
    no_context_notes: bool = False


@dataclass(frozen=True, slots=True)
class RuntimeStateOutput:
    options: dict[str, Any]
    features: dict[str, bool]
    execution_settings: RuntimeExecutionSettings
    settings_revision: str


@dataclass(frozen=True, slots=True)
class UpdateRuntimeOptionsInput:
    options: dict[str, Any]


@dataclass(frozen=True, slots=True)
class UpdateExecutionSettingsInput:
    revision: str
    values: dict[str, Any]


@dataclass(frozen=True, slots=True)
class RuntimeChangedPayload:
    reason: str
    revision: str = ''
    features: dict[str, bool] = field(default_factory=dict)


_EXECUTION_SETTING_KEYS = frozenset({
    'tool_result_view', 'context_plugins', 'max_steps', 'run_timeout',
    'question_timeout', 'model_retries', 'model_retry_timeout',
    'tool_batch_chars', 'file_read_chars', 'code_run_chars',
    'context_profile', 'context_offset', 'context_prepare',
    'context_trigger', 'context_target', 'context_note', 'no_context_notes',
})


def _opt_int(val: Any) -> int | None:
    if isinstance(val, int) and not isinstance(val, bool):
        return val
    return None


def _opt_float(val: Any) -> float | None:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    return None


def _opt_str(val: Any) -> str | None:
    if isinstance(val, str) and val:
        return val
    return None


def build_runtime_state(bridge: Any) -> dict[str, Any]:
    options = bridge.current_runtime_options()
    features = bridge.features()
    settings_raw: dict[str, Any] = {}
    settings_revision = ''
    cfg_dir = getattr(bridge.args, 'config_dir', None)
    if cfg_dir is not None:
        try:
            from nova.model.settings import read_config
            cfg = read_config(cfg_dir)
            settings_revision = cfg.get('revision', '')
            if isinstance(cfg.get('settings'), dict):
                settings_raw = cfg['settings']
        except Exception:
            pass

    from nova.core.limits import RunLimits
    defaults = RunLimits()
    raw_plugins = settings_raw.get('context_plugins')
    raw_max_steps = _opt_int(settings_raw.get('max_steps'))
    raw_run_timeout = _opt_float(settings_raw.get('run_timeout'))
    exec_settings = {
        'context_profile': _opt_str(settings_raw.get('context_profile')),
        'tool_result_view': _opt_str(settings_raw.get('tool_result_view')) or 'compact',
        'context_plugins': [str(x) for x in raw_plugins] if isinstance(raw_plugins, list) else None,
        'max_steps': raw_max_steps if raw_max_steps is not None else int(defaults.max_steps),
        'run_timeout': raw_run_timeout if raw_run_timeout is not None else float(defaults.timeout),
        'question_timeout': _opt_float(settings_raw.get('question_timeout')),
        'model_retries': _opt_int(settings_raw.get('model_retries')),
        'model_retry_timeout': _opt_float(settings_raw.get('model_retry_timeout')),
        'tool_batch_chars': _opt_int(settings_raw.get('tool_batch_chars')),
        'file_read_chars': _opt_int(settings_raw.get('file_read_chars')),
        'code_run_chars': _opt_int(settings_raw.get('code_run_chars')),
        'context_offset': _opt_int(settings_raw.get('context_offset')),
        'context_prepare': _opt_int(settings_raw.get('context_prepare')),
        'context_trigger': _opt_int(settings_raw.get('context_trigger')),
        'context_target': _opt_int(settings_raw.get('context_target')),
        'context_note': _opt_int(settings_raw.get('context_note')),
        'no_context_notes': bool(settings_raw.get('no_context_notes', False)),
    }
    return {
        'options': options,
        'features': features,
        'execution_settings': exec_settings,
        'settings_revision': settings_revision,
    }


async def _handle_get_options(ctx: BridgeCallContext, _args: dict[str, Any]) -> dict[str, Any]:
    return build_runtime_state(ctx.bridge)


async def _handle_update_options(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    bridge = ctx.bridge
    payload = args.get('options')
    if not isinstance(payload, dict):
        raise NovaError(BRIDGE_INVALID_ARGS, 'options 必须是对象', retryable=False)
    allowed_keys = set(bridge.RUNTIME_BOOL_KEYS) | set(bridge.RUNTIME_EXTRA_KEYS)
    unknown = set(payload) - allowed_keys
    if unknown:
        raise NovaError(BRIDGE_INVALID_ARGS, 'Unknown runtime option fields', retryable=False)

    updated = bridge.current_runtime_options()
    pending_attrs: dict[str, Any] = {}
    for key in bridge.RUNTIME_BOOL_KEYS:
        if key in payload:
            if type(payload[key]) is not bool:
                raise NovaError(BRIDGE_INVALID_ARGS, f'{key} must be a boolean', retryable=False, field_errors={key: '必须为布尔值'})
            updated[key] = payload[key]
            pending_attrs[key] = payload[key]
    if 'default_approval_mode' in payload:
        mode = payload['default_approval_mode']
        if mode not in ('trusted', 'auto'):
            raise NovaError(BRIDGE_INVALID_ARGS, 'default_approval_mode must be trusted or auto', retryable=False)
        updated['default_approval_mode'] = mode
        pending_attrs['default_approval_mode'] = mode
    if 'default_subagent_mode' in payload:
        smode = payload['default_subagent_mode']
        if smode not in ('off', 'auto'):
            raise NovaError(BRIDGE_INVALID_ARGS, 'default_subagent_mode must be off or auto', retryable=False)
        updated['default_subagent_mode'] = smode
        pending_attrs['default_subagent_mode'] = smode
    if 'default_subagent_model' in payload:
        smodel = payload['default_subagent_model']
        if smodel is not None:
            if not isinstance(smodel, str):
                raise NovaError(BRIDGE_INVALID_ARGS, 'default_subagent_model must be a model profile id or null', retryable=False)
            smodel = smodel.strip() or None
        if smodel is not None and getattr(bridge.args, 'config_dir', None) is not None:
            from nova.model.profiles import load_model_config
            from nova.model.resolve import resolve_model
            resolve_model(load_model_config(bridge.args.config_dir), profile_id=smodel)
        updated['default_subagent_model'] = smodel
        pending_attrs['default_subagent_model'] = smodel
    if 'file_scope' in payload:
        scope = payload['file_scope']
        if scope not in ('workspace', 'trusted_paths', 'full'):
            raise NovaError(BRIDGE_INVALID_ARGS, 'file_scope must be workspace, trusted_paths, or full', retryable=False)
        updated['file_scope'] = scope
        pending_attrs['file_scope'] = scope
    if 'trusted_paths' in payload:
        from nova.tools.workspace import validate_trusted_paths
        protected = [p for p in (getattr(bridge.args, 'home', None), getattr(bridge.args, 'config_dir', None)) if p]
        denied = getattr(bridge.args, 'deny_path', ()) or ()
        validated = validate_trusted_paths(payload['trusted_paths'], protected_paths=protected, denied_paths=denied)
        updated['trusted_paths'] = validated
        pending_attrs['trusted_paths'] = validated

    path = bridge.runtime_options_path()
    if path is not None:
        from nova.atomic_io import atomic_text
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_text(path, json.dumps(updated, ensure_ascii=False, indent=2) + '\n')
    for key, value in pending_attrs.items():
        setattr(bridge.args, key, value)
    if pending_attrs.get('enable_web') is False:
        from nova.tools.web import close_browser_bridge
        close_browser_bridge()
    if pending_attrs.get('enable_code_run') is False and hasattr(bridge, 'close_all_background_jobs'):
        await bridge.close_all_background_jobs()
    if 'enable_automation' in pending_attrs:
        await bridge.sync_automation()
    if 'enable_workbench' in pending_attrs:
        await bridge.sync_workbench()
    if 'enable_codegraph_plugin' in pending_attrs and hasattr(bridge, 'sync_codegraph'):
        await bridge.sync_codegraph()
    if hasattr(bridge, 'bridge_runtime'):
        await bridge.bridge_runtime.notify_runtime_change(pending_attrs)
    await ctx.host.invalidate_idle_controllers()

    state = build_runtime_state(bridge)
    ctx.emit_event(
        'runtime',
        'updated',
        {'reason': 'update_options', 'revision': state['settings_revision'], 'features': state['features']},
    )
    return state


async def _handle_update_execution_settings(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    """Dedicated settings.toml writer for RuntimeSettings (decoupled from models.*)."""
    from nova.model.settings import save_config

    values = args.get('values')
    if not isinstance(values, dict):
        raise NovaError(BRIDGE_INVALID_ARGS, 'values 必须是对象', retryable=False)
    unknown = set(values) - _EXECUTION_SETTING_KEYS
    if unknown:
        raise NovaError(
            BRIDGE_INVALID_ARGS,
            f'不允许在此接口修改非执行参数：{", ".join(sorted(unknown))}',
            retryable=False,
        )

    saved = save_config(
        ctx.args.config_dir,
        {'revision': args['revision'], 'kind': 'settings', 'values': values},
    )
    await commit_model_config_change(
        ctx.host,
        revision=saved['revision'],
        reason='execution_settings_updated',
        runtime_reason='update_execution_settings',
        sync_idle_sessions=False,
        sync_execution_args=True,
        saved_settings=saved.get('settings'),
        requested_values=values,
    )
    return build_runtime_state(ctx.bridge)


def build_runtime_plugin() -> BridgePluginSpec:
    desktop_only = AccessPolicy(surfaces=frozenset({'desktop'}))
    return BridgePluginSpec(
        id='runtime',
        ops=(
            OpSpec(
                name='runtime.get_options',
                handler=_handle_get_options,
                input_schema=EmptyInput,
                output_schema=RuntimeStateOutput,
                kind='query',
                access=desktop_only,
            ),
            OpSpec(
                name='runtime.update_options',
                handler=_handle_update_options,
                input_schema=UpdateRuntimeOptionsInput,
                output_schema=RuntimeStateOutput,
                kind='mutation',
                lock='mutation',
                access=desktop_only,
                emits=('runtime',),
            ),
            OpSpec(
                name='runtime.update_execution_settings',
                handler=_handle_update_execution_settings,
                input_schema=UpdateExecutionSettingsInput,
                output_schema=RuntimeStateOutput,
                kind='mutation',
                lock='mutation',
                access=desktop_only,
                emits=('runtime', 'models'),
            ),
        ),
        topics=(
            TopicSpec(
                pattern='runtime',
                payload_schema=RuntimeChangedPayload,
                surfaces=frozenset({'desktop', 'remote'}),
                novalink_topic='runtime',
            ),
        ),
    )


def register_runtime_legacy_compat(table: LegacyCompatTable) -> None:
    """Route legacy runtime_options / save_runtime_options through runtime.* so events always fire."""

    async def _legacy_get_runtime(runtime: Any, _request: dict[str, Any]) -> tuple[bool, Any]:
        state = await runtime.call('runtime.get_options', {})
        return True, state['options']

    async def _legacy_save_runtime(runtime: Any, request: dict[str, Any]) -> tuple[bool, Any]:
        payload = request.get('options') if isinstance(request.get('options'), dict) else {
            k: v for k, v in request.items() if k != 'op'
        }
        state = await runtime.call('runtime.update_options', {'options': payload})
        return True, state['options']

    table.register('runtime_options', _legacy_get_runtime)
    table.register('save_runtime_options', _legacy_save_runtime)

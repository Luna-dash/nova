"""NOVA Bridge v2 plugin: subagent scenario configuration."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from nova.bridge.legacy_compat import LegacyCompatTable
from nova.bridge.registry import AccessPolicy, BridgePluginSpec, OpSpec, TopicSpec
from nova.bridge.runtime import BridgeCallContext
from nova.bridge.schema import EmptyInput


@dataclass(frozen=True, slots=True)
class SubagentScenariosOutput:
    scenarios: list[dict[str, Any]]
    customized: bool
    defaults: list[dict[str, Any]]
    limits: dict[str, int]
    corrupted: bool | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class SaveSubagentScenariosInput:
    scenarios: Any


@dataclass(frozen=True, slots=True)
class SubagentScenariosChangedPayload:
    reason: str


def _project_state(raw: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        'scenarios': list(raw.get('scenarios') or []),
        'customized': bool(raw.get('customized', False)),
        'defaults': list(raw.get('defaults') or []),
        'limits': {str(k): int(v) for k, v in (raw.get('limits') or {}).items()},
    }
    if 'corrupted' in raw:
        out['corrupted'] = bool(raw['corrupted'])
    if 'error' in raw:
        out['error'] = raw['error']
    return out


async def _handle_get_state(ctx: BridgeCallContext, _args: dict[str, Any]) -> dict[str, Any]:
    from nova.subagent_scenarios import read_scenarios_state

    return _project_state(read_scenarios_state(ctx.args.config_dir))


async def _handle_save(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.subagent_scenarios import save_scenarios

    available_models = None
    if getattr(ctx.args, 'config_dir', None) is not None:
        from nova.model.profiles import load_model_config

        try:
            cfg = load_model_config(ctx.args.config_dir)
            available_models = tuple(cfg.models.keys())
        except Exception as exc:
            raise ValueError(f'无法校验场景模型配置（models.toml 读取失败）：{exc}') from exc
        session_models = getattr(ctx.args, 'session_models', None)
        if session_models is not None:
            allowed_set = set(session_models)
            available_models = tuple(m for m in available_models if m in allowed_set)
    saved = save_scenarios(
        ctx.args.config_dir,
        args.get('scenarios'),
        available_models=available_models,
    )
    await ctx.host.invalidate_idle_controllers()
    ctx.emit_event('subagent_scenarios', 'updated', {'reason': 'save'})
    return _project_state(saved)


async def _handle_reset(ctx: BridgeCallContext, _args: dict[str, Any]) -> dict[str, Any]:
    from nova.subagent_scenarios import reset_scenarios

    saved = reset_scenarios(ctx.args.config_dir)
    await ctx.host.invalidate_idle_controllers()
    ctx.emit_event('subagent_scenarios', 'updated', {'reason': 'reset'})
    return _project_state(saved)


def build_subagent_scenarios_plugin() -> BridgePluginSpec:
    desktop_only = AccessPolicy(surfaces=frozenset({'desktop'}))
    return BridgePluginSpec(
        id='subagent_scenarios',
        ops=(
            OpSpec(
                name='subagent_scenarios.get_state',
                handler=_handle_get_state,
                input_schema=EmptyInput,
                output_schema=SubagentScenariosOutput,
                kind='query',
                access=desktop_only,
            ),
            OpSpec(
                name='subagent_scenarios.save',
                handler=_handle_save,
                input_schema=SaveSubagentScenariosInput,
                output_schema=SubagentScenariosOutput,
                kind='mutation',
                lock='mutation',
                access=desktop_only,
                emits=('subagent_scenarios',),
            ),
            OpSpec(
                name='subagent_scenarios.reset',
                handler=_handle_reset,
                input_schema=EmptyInput,
                output_schema=SubagentScenariosOutput,
                kind='mutation',
                lock='mutation',
                access=desktop_only,
                emits=('subagent_scenarios',),
            ),
        ),
        topics=(
            TopicSpec(
                pattern='subagent_scenarios',
                payload_schema=SubagentScenariosChangedPayload,
                surfaces=frozenset({'desktop'}),
            ),
        ),
    )


def register_subagent_scenarios_legacy_compat(table: LegacyCompatTable) -> None:
    async def _get(runtime: Any, _req: dict[str, Any]) -> tuple[bool, Any]:
        return True, await runtime.call('subagent_scenarios.get_state', {})

    async def _save(runtime: Any, req: dict[str, Any]) -> tuple[bool, Any]:
        return True, await runtime.call('subagent_scenarios.save', {'scenarios': req.get('scenarios')})

    async def _reset(runtime: Any, _req: dict[str, Any]) -> tuple[bool, Any]:
        return True, await runtime.call('subagent_scenarios.reset', {})

    table.register('subagent_scenarios', _get)
    table.register('save_subagent_scenarios', _save)
    table.register('reset_subagent_scenarios', _reset)

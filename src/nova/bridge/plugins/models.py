"""NOVA Bridge v2 plugin: authoritative models/channels projection, streaming probe, & 3-TOML watcher."""
from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Literal

from nova.bridge.errors import (
    BRIDGE_CANCELLED,
    MODELS_PROBE_UNREACHABLE,
    NovaError,
    normalize_error,
)
from nova.bridge.events import TomlConfigWatcher
from nova.bridge.legacy_compat import LegacyCompatTable
from nova.bridge.model_config import commit_model_config_change
from nova.bridge.registry import AccessPolicy, BridgePluginSpec, OpSpec, TopicSpec
from nova.bridge.runtime import BridgeCallContext, BridgeHostContext
from nova.bridge.schema import EmptyInput, EmptyOutput


# ---------------------------------------------------------------------------
# Strongly typed wire schemas (single source of truth for codegen)
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class CatalogModelView:
    channel: str
    model_id: str
    name: str | None = None
    context_window: int | None = None
    max_tokens: int | None = None
    vision: bool | None = None
    last_status: str = 'seen'
    configured: bool = False
    profiles: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ChannelCatalogView:
    state: str
    refreshed_at: str | None = None
    last_error: dict[str, Any] | None = None
    live_models: list[CatalogModelView] = field(default_factory=list)
    absent_models: list[CatalogModelView] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ChannelView:
    id: str
    base_url: str
    credential_configured: bool
    credential_source: Literal['vault', 'plaintext', 'none']
    credential_ref: str
    driver: str | None = None
    connect_timeout: float | None = None
    catalog: ChannelCatalogView | None = None
    absent_profile_ids: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ModelRefItem:
    key: str
    label: str


@dataclass(frozen=True, slots=True)
class ModelUsageRefs:
    hard: list[ModelRefItem]
    soft: list[ModelRefItem]


@dataclass(frozen=True, slots=True)
class ModelProfileView:
    id: str
    channel: str
    model_id: str
    protocol: str
    vision: bool
    context_window: int | None
    max_tokens: int | None
    efforts: list[str]
    default_effort: str | None
    catalog_status: Literal['live', 'absent', 'unknown']
    in_session_pool: bool
    roles: list[str]
    usage_refs: ModelUsageRefs
    context_trigger: int | None = None
    reasoning: dict[str, Any] | None = None
    parameters: dict[str, Any] | None = None
    raw_extra: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class ModelsSelectionView:
    main: str | None = None
    compaction: str | None = None
    text: str | None = None
    image: str | None = None


@dataclass(frozen=True, slots=True)
class ModelsFallbacksView:
    main: list[str] = field(default_factory=list)
    compaction: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ModelsState:
    revision: str
    default_profile: str
    channels: list[ChannelView]
    profiles: list[ModelProfileView]
    selection: ModelsSelectionView
    fallbacks: ModelsFallbacksView
    session_pool: list[str]
    defaults: dict[str, Any]
    tags: dict[str, list[str]]
    settings: dict[str, Any]
    synced_sessions: int = 0


@dataclass(frozen=True, slots=True)
class SaveChannelInput:
    revision: str
    id: str
    base_url: str
    api_key: str | None = None
    driver: str | None = None
    connect_timeout: float | None = None


@dataclass(frozen=True, slots=True)
class DeleteChannelInput:
    revision: str
    id: str
    cascade: bool = True
    remove_models: bool = True
    replace_with: str | None = None
    clear_optional: bool = True


@dataclass(frozen=True, slots=True)
class SaveProfileInput:
    revision: str
    id: str
    model: dict[str, Any]
    add_to_pool: bool = True


@dataclass(frozen=True, slots=True)
class BatchAddProfilesInput:
    revision: str
    models: dict[str, dict[str, Any]]
    add_to_pool: bool = True


@dataclass(frozen=True, slots=True)
class RenameProfileInput:
    revision: str
    id: str
    new_name: str
    model: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class DeleteProfileInput:
    revision: str
    id: str
    cascade: bool = True
    replace_with: str | None = None
    clear_optional: bool = True


@dataclass(frozen=True, slots=True)
class UpdateRoutingInput:
    revision: str
    selection: dict[str, Any] | None = None
    compaction: dict[str, Any] | None = None
    fallback: dict[str, Any] | None = None
    session_models: list[str] | None = None
    context_trigger: int | None = None
    clear_context_trigger: bool = False
    context_profile: str | None = None
    context_offset: int | None = None


@dataclass(frozen=True, slots=True)
class ReplaceAdvancedDocumentInput:
    revision: str
    models: dict[str, Any]
    tags: dict[str, list[str]] | None = None
    defaults: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class ReorderProfilesInput:
    revision: str
    order: list[str]


@dataclass(frozen=True, slots=True)
class ReorderChannelsInput:
    revision: str
    order: list[str]


@dataclass(frozen=True, slots=True)
class ProbeChannelInput:
    channel: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    driver: str | None = None
    connect_timeout: float | None = None


@dataclass(frozen=True, slots=True)
class ProbeChannelChunk:
    stage: Literal['connecting', 'fetching', 'done']
    page: int = 1
    count: int = 0
    channel: str | None = None
    status: str | None = None
    live_models: list[CatalogModelView] | None = None
    absent_models: list[CatalogModelView] | None = None
    catalog_summary: ChannelCatalogView | None = None


@dataclass(frozen=True, slots=True)
class ModelsChangedPayload:
    revision: str
    reason: str
    affected_sessions: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Authoritative backend projection helpers
# ---------------------------------------------------------------------------

_KNOWN_PROFILE_KEYS = frozenset({
    'channel', 'model_id', 'protocol', 'vision', 'context_window',
    'max_tokens', 'context_trigger', 'reasoning', 'parameters',
})


def _coerce_optional_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ('true', 'yes', '1'):
            return True
        if low in ('false', 'no', '0'):
            return False
    return None


def _coerce_optional_int(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def _coerce_optional_float(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None


def _coerce_optional_str(value: Any) -> str | None:
    if isinstance(value, str) and value:
        return value
    return None


def _coerce_catalog_model(
    cid: str,
    item: dict[str, Any],
    *,
    profiles: list[str] | tuple[str, ...],
    last_status_default: str = 'seen',
    configured_override: bool | None = None,
) -> dict[str, Any]:
    prof_list = [str(p) for p in profiles]
    return {
        'channel': str(cid),
        'model_id': str(item.get('model_id') or ''),
        'name': _coerce_optional_str(item.get('name')),
        'context_window': _coerce_optional_int(item.get('context_window')),
        'max_tokens': _coerce_optional_int(item.get('max_tokens')),
        'vision': _coerce_optional_bool(item.get('vision')),
        'last_status': str(item.get('last_status') or last_status_default),
        'configured': bool(prof_list) if configured_override is None else bool(configured_override),
        'profiles': prof_list,
    }


def _catalog_summary(bridge: Any) -> dict[str, dict[str, Any]]:
    try:
        from nova.model.admin import catalog_for
        from nova.model.catalog import channel_fingerprint
        from nova.model.profiles import load_model_config
        config = load_model_config(bridge.args.config_dir)
        catalog = catalog_for(bridge.args)
    except Exception:
        return {}
    result: dict[str, dict[str, Any]] = {}
    for cid, channel in config.channels.items():
        try:
            fp = channel_fingerprint(channel)
            status = catalog.status(cid, fp)
            entries = catalog.entries(cid)
        except Exception:
            continue
        live: list[dict[str, Any]] = []
        absent: list[dict[str, Any]] = []
        for entry in entries:
            mid = entry.get('model_id')
            if not isinstance(mid, str) or not mid:
                continue
            profiles = [
                pid for pid, prof in config.models.items()
                if prof.channel == cid and prof.model_id == mid
            ]
            slim = _coerce_catalog_model(cid, entry, profiles=profiles)
            if slim['last_status'] == 'not_seen':
                absent.append(slim)
            else:
                live.append(slim)
        raw_err = status.get('last_error')
        result[cid] = {
            'state': str(status.get('state') or 'missing'),
            'refreshed_at': _coerce_optional_str(status.get('last_refresh')),
            'last_error': raw_err if isinstance(raw_err, dict) else None,
            'live_models': live,
            'absent_models': absent,
        }
    return result


def _usage_refs_for_profile(pid: str, settings: dict[str, Any], tags: dict[str, list[str]]) -> dict[str, list[dict[str, str]]]:
    hard: list[dict[str, str]] = []
    soft: list[dict[str, str]] = []
    sel = settings.get('selection') if isinstance(settings.get('selection'), dict) else {}
    if sel.get('main') == pid:
        hard.append({'key': 'selection.main', 'label': '主默认模型'})
    if sel.get('compaction') == pid:
        soft.append({'key': 'selection.compaction', 'label': '上下文整理模型'})
    if sel.get('text') == pid:
        soft.append({'key': 'selection.text', 'label': '文本默认用途'})
    if sel.get('image') == pid:
        soft.append({'key': 'selection.image', 'label': '图像默认用途'})
    if sel.get('subagent') == pid:
        soft.append({'key': 'selection.subagent', 'label': '子代理默认模型'})
    if sel.get('subagent_research') == pid:
        soft.append({'key': 'selection.subagent_research', 'label': '只读调研子代理模型'})
    if sel.get('subagent_general') == pid:
        soft.append({'key': 'selection.subagent_general', 'label': '实施交付子代理模型'})
    fb = settings.get('fallback') if isinstance(settings.get('fallback'), dict) else {}
    for purpose, chain in fb.items():
        if isinstance(chain, list) and pid in chain:
            soft.append({'key': f'fallback.{purpose}', 'label': f'备用链 ({purpose})'})
    pool = settings.get('session_models')
    if isinstance(pool, list) and pid in pool:
        soft.append({'key': 'session_models', 'label': '会话常用池'})
    for tname, members in tags.items():
        if isinstance(members, list) and pid in members:
            soft.append({'key': f'tags.{tname}', 'label': f'标签 ({tname})'})
    return {'hard': hard, 'soft': soft}


def _roles_for_profile(pid: str, settings: dict[str, Any]) -> list[str]:
    roles: list[str] = []
    sel = settings.get('selection') if isinstance(settings.get('selection'), dict) else {}
    for role_key in ('main', 'compaction', 'text', 'image', 'subagent', 'subagent_research', 'subagent_general'):
        if sel.get(role_key) == pid:
            roles.append(role_key)
    return roles


def build_models_state(bridge: Any, *, synced_sessions: int = 0) -> dict[str, Any]:
    """Build the single authoritative ModelsState projection from disk + cached catalog."""
    from nova.model.profiles import load_model_config
    from nova.model.resolve import resolve_model
    from nova.model.settings import read_config
    from nova.model.thinking import supported_efforts

    cfg_dir = getattr(bridge.args, 'config_dir', None)
    if cfg_dir is None:
        return {
            'revision': 'empty',
            'default_profile': '',
            'channels': [],
            'profiles': [],
            'selection': {'main': None, 'compaction': None, 'text': None, 'image': None},
            'fallbacks': {'main': [], 'compaction': []},
            'session_pool': [],
            'defaults': {},
            'tags': {},
            'settings': {},
            'synced_sessions': synced_sessions,
        }
    raw = read_config(cfg_dir)
    parsed = load_model_config(cfg_dir)
    catalog_map = _catalog_summary(bridge)

    settings = raw.get('settings') if isinstance(raw.get('settings'), dict) else {}
    models_doc = raw.get('models') if isinstance(raw.get('models'), dict) else {}
    raw_models = models_doc.get('models') if isinstance(models_doc.get('models'), dict) else {}
    raw_tags = models_doc.get('tags') if isinstance(models_doc.get('tags'), dict) else {}
    raw_defaults = models_doc.get('defaults') if isinstance(models_doc.get('defaults'), dict) else {}

    sel_raw = settings.get('selection') if isinstance(settings.get('selection'), dict) else {}
    fb_raw = settings.get('fallback') if isinstance(settings.get('fallback'), dict) else {}

    default_profile = ''
    try:
        default_profile = resolve_model(parsed).profile_id
    except Exception:
        default_profile = str(sel_raw.get('main') or '')

    pool_raw = settings.get('session_models')
    session_pool = (
        [str(x) for x in pool_raw if isinstance(x, str)]
        if isinstance(pool_raw, list)
        else list(raw_models.keys())
    )
    pool_set = set(session_pool)

    # Index catalog live/absent sets per channel
    live_by_channel: dict[str, set[str]] = {}
    absent_by_channel: dict[str, set[str]] = {}
    for cid, csum in catalog_map.items():
        live_by_channel[cid] = {str(m['model_id']) for m in csum.get('live_models', []) if m.get('model_id')}
        absent_by_channel[cid] = {str(m['model_id']) for m in csum.get('absent_models', []) if m.get('model_id')}

    profiles: list[dict[str, Any]] = []
    absent_profiles_by_channel: dict[str, list[str]] = {}
    for pid, entry in raw_models.items():
        if not isinstance(entry, dict):
            continue
        cid = str(entry.get('channel') or '')
        mid = str(entry.get('model_id') or '')
        try:
            spec = resolve_model(parsed, profile_id=pid)
            efforts = list(supported_efforts(spec))
            default_effort = spec.reasoning_effort
            protocol = spec.protocol
            vision = bool(spec.vision)
            cw = spec.context_window
            mt = spec.max_tokens
        except Exception:
            efforts = []
            default_effort = None
            protocol = str(entry.get('protocol') or 'oai_chat')
            vision = bool(entry.get('vision', False))
            cw = entry.get('context_window')
            mt = entry.get('max_tokens')

        if mid in live_by_channel.get(cid, ()):
            cstatus = 'live'
        elif mid in absent_by_channel.get(cid, ()) or (
            catalog_map.get(cid, {}).get('state') == 'complete' and bool(live_by_channel.get(cid))
        ):
            cstatus = 'absent'
            absent_profiles_by_channel.setdefault(cid, []).append(pid)
        else:
            cstatus = 'unknown'

        extra = {k: v for k, v in entry.items() if k not in _KNOWN_PROFILE_KEYS}
        profiles.append({
            'id': pid,
            'channel': cid,
            'model_id': mid,
            'protocol': protocol,
            'vision': vision,
            'context_window': _coerce_optional_int(cw),
            'max_tokens': _coerce_optional_int(mt),
            'context_trigger': _coerce_optional_int(entry.get('context_trigger')),
            'efforts': [str(e) for e in efforts],
            'default_effort': _coerce_optional_str(default_effort),
            'catalog_status': cstatus,
            'in_session_pool': pid in pool_set,
            'roles': _roles_for_profile(pid, settings),
            'usage_refs': _usage_refs_for_profile(pid, settings, raw_tags),
            'reasoning': entry.get('reasoning') if isinstance(entry.get('reasoning'), dict) else None,
            'parameters': entry.get('parameters') if isinstance(entry.get('parameters'), dict) else None,
            'raw_extra': extra if extra else None,
        })

    channels: list[dict[str, Any]] = []
    for cid, ch in (raw.get('channels') or {}).items():
        if not isinstance(ch, dict):
            continue
        raw_src = ch.get('credential_source', 'none')
        cred_src = raw_src if raw_src in ('vault', 'plaintext', 'none') else 'none'
        channels.append({
            'id': cid,
            'base_url': str(ch.get('base_url') or ''),
            'driver': _coerce_optional_str(ch.get('driver')),
            'connect_timeout': _coerce_optional_float(ch.get('connect_timeout')),
            'credential_configured': bool(ch.get('credential_configured', False)),
            'credential_source': cred_src,
            'credential_ref': str(ch.get('credential_ref') or ''),
            'catalog': catalog_map.get(cid),
            'absent_profile_ids': absent_profiles_by_channel.get(cid, []),
        })

    tags_clean = {
        str(k): [str(x) for x in v]
        for k, v in raw_tags.items()
        if isinstance(v, list)
    }

    return {
        'revision': raw['revision'],
        'default_profile': default_profile,
        'channels': channels,
        'profiles': profiles,
        'selection': {
            'main': _coerce_optional_str(sel_raw.get('main')),
            'compaction': _coerce_optional_str(sel_raw.get('compaction')),
            'text': _coerce_optional_str(sel_raw.get('text')),
            'image': _coerce_optional_str(sel_raw.get('image')),
        },
        'fallbacks': {
            'main': [str(x) for x in (fb_raw.get('main') or []) if isinstance(x, str)],
            'compaction': [str(x) for x in (fb_raw.get('compaction') or []) if isinstance(x, str)],
        },
        'session_pool': session_pool,
        'defaults': raw_defaults,
        'tags': tags_clean,
        'settings': settings,
        'synced_sessions': synced_sessions,
    }


def _redact_models_for_remote(state: dict[str, Any], _ctx: BridgeCallContext) -> dict[str, Any]:
    """Strip local endpoints, credential references, and raw settings on remote surface."""
    redacted_channels = [
        {
            **ch,
            'base_url': '',
            'credential_ref': '',
        }
        for ch in state.get('channels', [])
    ]
    return {
        **state,
        'channels': redacted_channels,
        'settings': {},
    }


async def _after_models_mutation(
    ctx: BridgeCallContext,
    raw_request: dict[str, Any],
    saved_revision: str,
    reason: str,
) -> dict[str, Any]:
    change = await commit_model_config_change(
        ctx.host,
        revision=saved_revision,
        reason=reason,
        raw_request=raw_request,
        notify_sessions=reason in ('update_routing', 'rename_profile', 'delete_profile', 'delete_channel'),
        runtime_reason=f'models.{reason}',
        sync_execution_args=(reason == 'update_routing'),
    )
    return build_models_state(ctx.bridge, synced_sessions=change.synced_sessions)


# ---------------------------------------------------------------------------
# Op handlers
# ---------------------------------------------------------------------------

async def _handle_get_state(ctx: BridgeCallContext, _args: dict[str, Any]) -> dict[str, Any]:
    return build_models_state(ctx.bridge)


async def _handle_save_channel(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.model.settings import save_config

    values: dict[str, Any] = {'base_url': args['base_url']}
    if args.get('api_key') is not None:
        values['api_key'] = args['api_key']
    if args.get('driver'):
        values['driver'] = args['driver']
    if args.get('connect_timeout') is not None:
        values['connect_timeout'] = args['connect_timeout']

    req = {'revision': args['revision'], 'kind': 'channel', 'name': args['id'], 'values': values}
    saved = save_config(ctx.args.config_dir, req)
    return await _after_models_mutation(ctx, req, saved['revision'], 'save_channel')


async def _handle_delete_channel(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.model.settings import save_config

    values: dict[str, Any] = {
        'cascade': bool(args.get('cascade', True)),
        'remove_models': bool(args.get('remove_models', True)),
        'clear_optional': bool(args.get('clear_optional', True)),
    }
    if args.get('replace_with'):
        values['replace_with'] = args['replace_with']
    req = {'revision': args['revision'], 'kind': 'delete_channel', 'name': args['id'], 'values': values}
    saved = save_config(ctx.args.config_dir, req)
    return await _after_models_mutation(ctx, req, saved['revision'], 'delete_channel')


async def _handle_save_profile(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.model.settings import save_config

    req = {
        'revision': args['revision'],
        'kind': 'model',
        'name': args['id'],
        'values': args['model'],
        'add_to_pool': bool(args.get('add_to_pool', True)),
    }
    saved = save_config(ctx.args.config_dir, req)
    return await _after_models_mutation(ctx, req, saved['revision'], 'save_profile')


async def _handle_batch_add_profiles(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.model.settings import save_config

    req = {
        'revision': args['revision'],
        'kind': 'batch_add_models',
        'values': {
            'models': args['models'],
            'add_to_pool': bool(args.get('add_to_pool', True)),
        },
    }
    saved = save_config(ctx.args.config_dir, req)
    return await _after_models_mutation(ctx, req, saved['revision'], 'batch_add_profiles')


async def _handle_rename_profile(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.model.settings import save_config

    values: dict[str, Any] = {'new_name': args['new_name']}
    if args.get('model') is not None:
        values['model'] = args['model']
    req = {'revision': args['revision'], 'kind': 'rename_model', 'name': args['id'], 'values': values}
    saved = save_config(ctx.args.config_dir, req)
    return await _after_models_mutation(ctx, req, saved['revision'], 'rename_profile')


async def _handle_delete_profile(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.model.settings import save_config

    values: dict[str, Any] = {
        'cascade': bool(args.get('cascade', True)),
        'clear_optional': bool(args.get('clear_optional', True)),
    }
    if args.get('replace_with'):
        values['replace_with'] = args['replace_with']
    req = {'revision': args['revision'], 'kind': 'delete_model', 'name': args['id'], 'values': values}
    saved = save_config(ctx.args.config_dir, req)
    return await _after_models_mutation(ctx, req, saved['revision'], 'delete_profile')


async def _handle_update_routing(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.model.settings import save_config

    values: dict[str, Any] = {}
    for key in ('selection', 'compaction', 'fallback', 'session_models', 'context_profile', 'context_offset'):
        if key in args and args[key] is not None:
            values[key] = args[key]
    if args.get('clear_context_trigger'):
        values['context_trigger'] = None
        values['context_profile'] = None
        values['context_offset'] = None
    elif args.get('context_trigger') is not None:
        values['context_trigger'] = args['context_trigger']
        values['context_profile'] = None
        values['context_offset'] = None
    req = {'revision': args['revision'], 'kind': 'settings', 'values': values}
    saved = save_config(ctx.args.config_dir, req)
    return await _after_models_mutation(ctx, req, saved['revision'], 'update_routing')


async def _handle_replace_advanced_document(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.model.settings import save_config

    values: dict[str, Any] = {'models': args['models']}
    if args.get('tags') is not None:
        values['tags'] = args['tags']
    if args.get('defaults') is not None:
        values['defaults'] = args['defaults']
    req = {'revision': args['revision'], 'kind': 'models', 'values': values}
    saved = save_config(ctx.args.config_dir, req)
    return await _after_models_mutation(ctx, req, saved['revision'], 'replace_advanced_document')


async def _handle_reorder_profiles(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.model.settings import save_config

    req = {'revision': args['revision'], 'kind': 'reorder_models', 'values': {'order': list(args['order'])}}
    saved = save_config(ctx.args.config_dir, req)
    return await _after_models_mutation(ctx, req, saved['revision'], 'reorder_profiles')


async def _handle_reorder_channels(ctx: BridgeCallContext, args: dict[str, Any]) -> dict[str, Any]:
    from nova.model.settings import save_config

    req = {'revision': args['revision'], 'kind': 'reorder_channels', 'values': {'order': list(args['order'])}}
    saved = save_config(ctx.args.config_dir, req)
    return await _after_models_mutation(ctx, req, saved['revision'], 'reorder_channels')


async def _handle_probe_channel(ctx: BridgeCallContext, args: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
    """Streaming, truly cancellable channel probe supporting both saved channels and unsaved drafts."""
    from nova.model.admin import catalog_for, list_models
    from nova.model.credentials import read_credential, resolve_channel_secret_value
    from nova.model.drivers import discover_cancellable
    from nova.model.profiles import ChannelConfig, _identifier, _number, _url, load_model_config

    bridge = ctx.bridge
    config = load_model_config(bridge.args.config_dir)
    catalog = catalog_for(bridge.args)

    channel_id = args.get('channel')
    draft_base_url = args.get('base_url')
    draft_api_key = args.get('api_key')
    draft_driver = args.get('driver')
    draft_timeout = args.get('connect_timeout')
    has_draft_override = any(
        val is not None and val != ''
        for val in (draft_base_url, draft_api_key, draft_driver, draft_timeout)
    )

    is_draft_probe = has_draft_override or not channel_id or channel_id not in config.channels

    if is_draft_probe:
        saved_ch = config.channels.get(channel_id) if channel_id else None
        raw_url = (
            draft_base_url
            if isinstance(draft_base_url, str) and draft_base_url.strip()
            else (saved_ch.base_url if saved_ch else '')
        )
        base_url = _url(raw_url, 'channel.base_url')
        raw_driver = (
            draft_driver
            if isinstance(draft_driver, str) and draft_driver.strip()
            else (saved_ch.driver if saved_ch else 'oai_models')
        )
        driver = _identifier(raw_driver, 'channel.driver')
        raw_timeout = (
            draft_timeout
            if draft_timeout is not None and draft_timeout != ''
            else (saved_ch.connect_timeout if saved_ch else 15.0)
        )
        timeout = _number(raw_timeout, 'channel.connect_timeout', exclusive=True)
        probe_channel = ChannelConfig(base_url=base_url, driver=driver, connect_timeout=timeout)
        if isinstance(draft_api_key, str) and draft_api_key.strip():
            from nova.credential_vault import VaultError

            try:
                secret = resolve_channel_secret_value(
                    draft_api_key,
                    config_path=Path(bridge.args.config_dir) / 'channels.toml',
                    channel_id=str(channel_id or 'draft'),
                    vault=bridge.credential_vault,
                )
            except VaultError as exc:
                if exc.code == 'invalid_ref':
                    raise NovaError('credentials/invalid_ref', str(exc), retryable=False) from None
                raise normalize_error(exc) from None
            except ValueError:
                raise NovaError('models/probe_auth_failed', 'API Key 包含无效字符或为空', retryable=False) from None
        elif saved_ch is not None:
            secret = read_credential(saved_ch, channel_id=channel_id, vault=bridge.credential_vault)
        else:
            raise NovaError('models/probe_auth_failed', '请先填写 API Key 再拉取模型列表', retryable=False)
    else:
        assert isinstance(channel_id, str)
        probe_channel = config.channels[channel_id]
        try:
            secret = read_credential(probe_channel, channel_id=channel_id, vault=bridge.credential_vault)
        except ValueError as exc:
            from nova.model.drivers import DiscoveryError
            err = DiscoveryError(str(exc) or f'channel credential is empty: {channel_id}', kind='auth')
            catalog.record_failure(channel_id, err)
            raise normalize_error(err) from None

    progress_queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
    result_box: list[Any] = []
    err_box: list[BaseException] = []

    async def _on_progress(info: dict[str, Any]) -> None:
        await progress_queue.put({
            'stage': info.get('stage', 'connecting'),
            'page': int(info.get('page', 1)),
            'count': int(info.get('count', 0)),
            'channel': str(channel_id or ''),
        })

    async def _worker() -> None:
        try:
            entries = await discover_cancellable(
                probe_channel,
                secret,
                cancel_token=ctx.cancel_token,
                on_progress=_on_progress,
            )
            result_box.append(entries)
        except BaseException as exc:
            err_box.append(exc)
        finally:
            await progress_queue.put(None)

    worker_task = asyncio.create_task(_worker())
    unsub = ctx.cancel_token.bind_task(worker_task)
    try:
        while True:
            item = await progress_queue.get()
            if item is None:
                break
            yield item
        await worker_task
    finally:
        unsub()
        if not worker_task.done():
            worker_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await worker_task

    if err_box:
        exc = err_box[0]
        ctx.cancel_token.raise_if_cancelled()
        norm = normalize_error(exc)
        if not is_draft_probe and norm.code != BRIDGE_CANCELLED:
            with contextlib.suppress(Exception):
                catalog.record_failure(channel_id, exc, secret=secret)
                ctx.emit_event('models', 'catalog_failed', {'revision': '', 'reason': 'probe_failed', 'affected_sessions': []})
        raise norm

    entries = result_box[0] if result_box else ()
    cid_label = str(channel_id or '')

    if is_draft_probe:
        live_models = []
        for entry in entries:
            payload = entry.payload()
            profiles = [
                pid for pid, prof in config.models.items()
                if cid_label and prof.channel == cid_label and prof.model_id == payload['model_id']
            ]
            live_models.append(_coerce_catalog_model(cid_label, payload, profiles=profiles))
        yield {
            'stage': 'done',
            'page': 1,
            'count': len(live_models),
            'channel': cid_label,
            'status': 'probed',
            'live_models': live_models,
            'absent_models': [],
            'catalog_summary': None,
        }
        return

    # Persist discovery into local catalog for saved channels and broadcast update.
    catalog.publish(cid_label, probe_channel, entries)
    all_items = list_models(config, catalog, cid_label)['discovered']
    live_models = [
        _coerce_catalog_model(
            cid_label,
            item,
            profiles=list(item.get('profiles') or ()),
            configured_override=bool(item.get('configured', False)),
        )
        for item in all_items
        if item.get('last_status') != 'not_seen'
    ]
    live_ids = {item['model_id'] for item in live_models}
    absent_models = [
        _coerce_catalog_model(
            cid_label,
            item,
            profiles=list(item.get('profiles') or ()),
            last_status_default='not_seen',
            configured_override=bool(item.get('configured', False)),
        )
        for item in all_items
        if item.get('last_status') == 'not_seen' and item.get('configured')
    ]
    absent_ids = {item['model_id'] for item in absent_models}
    if live_ids:
        for pid, prof in config.models.items():
            if prof.channel == cid_label and prof.model_id not in live_ids and prof.model_id not in absent_ids:
                absent_ids.add(prof.model_id)
                absent_models.append({
                    'channel': cid_label,
                    'model_id': prof.model_id,
                    'name': pid,
                    'context_window': prof.context_window,
                    'max_tokens': prof.max_tokens,
                    'vision': prof.vision,
                    'last_status': 'not_seen',
                    'configured': True,
                    'profiles': [pid],
                })
    summary = _catalog_summary(bridge).get(cid_label)
    ctx.emit_event(
        'models',
        'catalog_refreshed',
        {'revision': '', 'reason': f'probe:{cid_label}', 'affected_sessions': []},
        invalidate=('models',),
    )
    yield {
        'stage': 'done',
        'page': 1,
        'count': len(live_models),
        'channel': cid_label,
        'status': 'refreshed',
        'live_models': live_models,
        'absent_models': absent_models,
        'catalog_summary': summary,
    }


# ---------------------------------------------------------------------------
# Plugin lifecycle (startup transaction recovery + external 3-TOML watcher)
# ---------------------------------------------------------------------------

async def _startup_models(host: BridgeHostContext) -> None:
    cfg_dir = getattr(host.args, 'config_dir', None)
    if cfg_dir is None:
        return
    from nova.model.settings import read_revision, recover_pending_config_txn

    try:
        recover_pending_config_txn(cfg_dir)
    except OSError:
        # Transient startup file lock: journal remains intact for the next config read/write.
        pass

    async def _on_external_change(new_rev: str) -> None:
        with contextlib.suppress(Exception):
            await commit_model_config_change(
                host,
                revision=new_rev,
                reason='external_toml_edit',
                raw_request={'kind': 'models'},
                note_watcher=False,
                notify_sessions=True,
                models_event='external_changed',
                sync_execution_args=True,
            )

    watcher = TomlConfigWatcher(
        Path(cfg_dir),
        ('channels.toml', 'models.toml', 'settings.toml'),
        lambda: read_revision(cfg_dir),
        _on_external_change,
    )
    host.plugin_state('models')['toml_watcher'] = watcher
    watcher.start()


async def _close_models(host: BridgeHostContext) -> None:
    watcher = host.plugin_state('models').pop('toml_watcher', None)
    if watcher is not None:
        await watcher.stop()


def build_models_plugin() -> BridgePluginSpec:
    return BridgePluginSpec(
        id='models',
        ops=(
            OpSpec(
                name='models.get_state',
                handler=_handle_get_state,
                input_schema=EmptyInput,
                output_schema=ModelsState,
                kind='query',
                timeout_ms=15_000,
                access=AccessPolicy(
                    surfaces=frozenset({'desktop', 'remote'}),
                    remote_output_adapter=_redact_models_for_remote,
                ),
                cache_scope='models',
                description='Read authoritative models, channels, catalog, selection, and fallback projection',
            ),
            OpSpec(
                name='models.save_channel',
                handler=_handle_save_channel,
                input_schema=SaveChannelInput,
                output_schema=ModelsState,
                kind='mutation',
                lock='mutation',
                timeout_ms=15_000,
                emits=('models', 'sessions.list'),
            ),
            OpSpec(
                name='models.delete_channel',
                handler=_handle_delete_channel,
                input_schema=DeleteChannelInput,
                output_schema=ModelsState,
                kind='mutation',
                lock='mutation',
                timeout_ms=15_000,
                emits=('models', 'sessions.list'),
            ),
            OpSpec(
                name='models.save_profile',
                handler=_handle_save_profile,
                input_schema=SaveProfileInput,
                output_schema=ModelsState,
                kind='mutation',
                lock='mutation',
                timeout_ms=15_000,
                emits=('models', 'sessions.list'),
            ),
            OpSpec(
                name='models.batch_add_profiles',
                handler=_handle_batch_add_profiles,
                input_schema=BatchAddProfilesInput,
                output_schema=ModelsState,
                kind='mutation',
                lock='mutation',
                timeout_ms=15_000,
                emits=('models', 'sessions.list'),
            ),
            OpSpec(
                name='models.rename_profile',
                handler=_handle_rename_profile,
                input_schema=RenameProfileInput,
                output_schema=ModelsState,
                kind='mutation',
                lock='mutation',
                timeout_ms=15_000,
                emits=('models', 'sessions.list'),
            ),
            OpSpec(
                name='models.delete_profile',
                handler=_handle_delete_profile,
                input_schema=DeleteProfileInput,
                output_schema=ModelsState,
                kind='mutation',
                lock='mutation',
                timeout_ms=15_000,
                emits=('models', 'sessions.list'),
            ),
            OpSpec(
                name='models.update_routing',
                handler=_handle_update_routing,
                input_schema=UpdateRoutingInput,
                output_schema=ModelsState,
                kind='mutation',
                lock='mutation',
                timeout_ms=15_000,
                emits=('models', 'sessions.list'),
            ),
            OpSpec(
                name='models.replace_advanced_document',
                handler=_handle_replace_advanced_document,
                input_schema=ReplaceAdvancedDocumentInput,
                output_schema=ModelsState,
                kind='mutation',
                lock='mutation',
                timeout_ms=15_000,
                emits=('models', 'sessions.list'),
            ),
            OpSpec(
                name='models.reorder_profiles',
                handler=_handle_reorder_profiles,
                input_schema=ReorderProfilesInput,
                output_schema=ModelsState,
                kind='mutation',
                lock='mutation',
                timeout_ms=15_000,
                emits=('models',),
                description='Persist canonical model profile order across models.toml and session_models',
            ),
            OpSpec(
                name='models.reorder_channels',
                handler=_handle_reorder_channels,
                input_schema=ReorderChannelsInput,
                output_schema=ModelsState,
                kind='mutation',
                lock='mutation',
                timeout_ms=15_000,
                emits=('models',),
                description='Persist canonical channel order and stably group models by channel order',
            ),
            OpSpec(
                name='models.probe_channel',
                handler=_handle_probe_channel,
                input_schema=ProbeChannelInput,
                output_schema=EmptyOutput,
                chunk_schema=ProbeChannelChunk,
                kind='stream',
                execution='concurrent',
                timeout_ms=90_000,
                emits=('models',),
                description='Stream channel model discovery progress with true socket cancellation',
            ),
        ),
        topics=(
            TopicSpec(
                pattern='models',
                payload_schema=ModelsChangedPayload,
                surfaces=frozenset({'desktop', 'remote'}),
                novalink_topic='models',
            ),
        ),
        startup=_startup_models,
        close=_close_models,
    )


def register_models_legacy_compat(table: LegacyCompatTable) -> None:
    """Keep legacy flat model ops working identically while emitting v2 DomainEventBus events."""

    async def _legacy_refresh(runtime: Any, request: dict[str, Any]) -> tuple[bool, Any]:
        # Consume models.probe_channel stream and return exact legacy dict shape.
        args = {
            k: request[k]
            for k in ('channel', 'base_url', 'api_key', 'driver', 'connect_timeout')
            if k in request and request[k] is not None
        }
        final: dict[str, Any] | None = None
        async for chunk in runtime.stream('models.probe_channel', args):
            if chunk.get('stage') == 'done':
                final = chunk
        if final is None:
            raise NovaError(MODELS_PROBE_UNREACHABLE, '探测未返回结果', retryable=True)
        live = final.get('live_models') or []
        return True, {
            'channel': final.get('channel') or '',
            'status': final.get('status') or 'refreshed',
            'count': int(final.get('count', len(live))),
            'live_models': live,
            'absent_models': final.get('absent_models') or [],
            'discovered': live,
            'catalog_summary': final.get('catalog_summary'),
        }

    async def _legacy_models(runtime: Any, _request: dict[str, Any]) -> tuple[bool, Any]:
        from nova.bridge import session_ops

        return True, session_ops.model_settings(runtime.bridge)

    async def _legacy_model_config(runtime: Any, _request: dict[str, Any]) -> tuple[bool, Any]:
        from nova.model.settings import read_config

        payload = read_config(runtime.bridge.args.config_dir)
        payload['catalog'] = _catalog_summary(runtime.bridge)
        return True, payload

    async def _legacy_save_model_config(runtime: Any, request: dict[str, Any]) -> tuple[bool, Any]:
        from nova.model.settings import save_config

        host = runtime.host
        async with host.mutation_lock():
            saved = save_config(host.args.config_dir, request)
            kind = str(request.get('kind') or 'save')
            change = await commit_model_config_change(
                host,
                revision=saved['revision'],
                reason=kind,
                raw_request=request,
                notify_sessions=kind in ('settings', 'rename_model', 'delete_model', 'delete_channel'),
                sync_execution_args=(kind == 'settings'),
                saved_settings=saved.get('settings'),
                requested_values=request.get('values'),
            )
            saved['synced_sessions'] = change.synced_sessions
            saved['catalog'] = _catalog_summary(host.bridge)
            return True, saved

    table.register('models', _legacy_models)
    table.register('model_config', _legacy_model_config)
    table.register('save_model_config', _legacy_save_model_config)
    table.register('refresh_model_channel', _legacy_refresh)

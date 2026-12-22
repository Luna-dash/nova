"""Explicit, non-secret model administration; no implicit discovery."""
from dataclasses import asdict
import json
import os  # noqa: F401  (tests patch nova.model.admin.os.environ)
from pathlib import Path

from .catalog import ModelCatalog, channel_fingerprint
from .drivers import DiscoveryError, discover
from .profiles import load_model_config
from .resolve import resolve_model
from .credentials import read_credential


class AdminError(ValueError):
    pass


def config_from_args(args):
    return load_model_config(args.config_dir)


def catalog_for(args):
    config_root = Path(getattr(args, 'config_dir', args.home)).expanduser().resolve()
    root = config_root.parent / 'cache' if config_root.name == 'config' else config_root
    return ModelCatalog(root / 'models')


def _channel_id(config, channel_id=None):
    if channel_id:
        if channel_id not in config.channels:
            raise AdminError(f'unknown channel: {channel_id}')
        return channel_id
    if len(config.channels) == 1:
        return next(iter(config.channels))
    raise AdminError('--channel is required when more than one channel is configured')


def validate_config(config):
    # Resolve all assigned purposes and fallback chains without credentials or network access.
    # Unassigned draft profiles remain legal and main is not mandatory here.
    readiness = {}
    purposes = list(dict.fromkeys(('main', 'compaction', *config.selection.keys())))
    for purpose in purposes:
        selected = (config.selection.get(purpose) or
                    (config.selection.get('main') if purpose == 'compaction' else None))
        if selected is None:
            readiness[purpose] = {'ready': False, 'profile': None}
            continue
        spec = resolve_model(config, purpose=purpose)
        readiness[purpose] = {'ready': True, 'profile': spec.profile_id}
    for purpose, chain in config.fallback.items():
        if not isinstance(chain, (list, tuple)):
            continue
        for profile_id in chain:
            resolve_model(config, profile_id=profile_id, purpose=purpose)
    return {'valid': True,
            'readiness': readiness,
            'channels': len(config.channels), 'models': len(config.models),
            'unassigned_models': sorted(set(config.models) - set(config.selection.values())),
            'network_attempted': False, 'credential_read': False}


def list_channels(config, catalog=None):
    result = []
    for channel_id, channel in config.channels.items():
        item = {'channel': channel_id, 'driver': channel.driver,
                'credential': {'file': channel.credential_file, 'channel': channel_id},
                'configured': True, 'credential_read': False, 'network_attempted': False}
        if catalog:
            item['catalog'] = catalog.status(channel_id, channel_fingerprint(channel))
        result.append(item)
    return result


def list_models(config, catalog, channel_id=None):
    selected = _channel_id(config, channel_id) if channel_id or len(config.channels) == 1 else None
    channel_ids = [selected] if selected is not None else list(config.channels)
    discovered = []
    for current_id in channel_ids:
        state = catalog.status(current_id, channel_fingerprint(config.channels[current_id]))['state']
        for entry in catalog.entries(current_id):
            item = {'channel': current_id, **entry, 'catalog_state': state}
            item['profiles'] = [profile_id for profile_id, profile in config.models.items()
                                if profile.channel == current_id and
                                profile.model_id == item.get('model_id')]
            item['configured'] = bool(item['profiles'])
            discovered.append(item)
    known = {(item.get('channel'), item.get('model_id')) for item in discovered}
    profiles = []
    for profile_id, profile in config.models.items():
        if selected is not None and profile.channel != selected:
            continue
        profiles.append({'profile': profile_id, 'channel': profile.channel,
                         'model_id': profile.model_id, 'name': profile_id,
                         'protocol': profile.protocol, 'vision': profile.vision,
                         'context_window': profile.context_window,
                         'max_tokens': profile.max_tokens, 'source': 'manual'})
    tags = {profile_id: [] for profile_id in config.models}
    for tag, profile_ids in config.tags.items():
        for profile_id in profile_ids:
            tags[profile_id].append(tag)
    for item in profiles:
        item['tags'] = sorted(tags.get(item['profile'], ()))
        item['assigned'] = item['profile'] in config.selection.values()
    # Retain the unmatched-only legacy view; profiles is independent of refresh.
    manual = [item for item in profiles if (item['channel'], item['model_id']) not in known]
    return {'channel': selected, 'manual': manual, 'profiles': profiles, 'discovered': discovered,
            'unconfigured_discovered': sum(not item['configured'] for item in discovered)}


def show_model(config, model_id, purpose='main'):
    resolved = resolve_model(config, model_id, purpose=purpose)
    values = asdict(resolved)
    values.pop('base_url', None)
    values['base_url'] = {'configured': True, 'source': resolved.source.get('base_url')}
    values['unredacted_endpoint'] = False
    return values


def list_tags(config):
    assigned = {profile_id for profiles in config.tags.values() for profile_id in profiles}
    return {'tags': [{'tag': tag, 'models': list(profiles)}
                     for tag, profiles in sorted(config.tags.items())],
            'untagged_models': sorted(set(config.models) - assigned),
            'unassigned_models': sorted(set(config.models) - set(config.selection.values()))}


def refresh_channel(config, catalog, channel_id, *, opener=None, environ=None, vault=None):
    """The only admin operation that reads a credential or accesses a provider."""
    selected = _channel_id(config, channel_id)
    channel = config.channels[selected]
    try:
        secret = read_credential(channel, channel_id=selected, vault=vault)
    except ValueError as exc:
        message = str(exc) if channel.credential_file else (
            f'channel credential is empty: {channel_id}')
        error = DiscoveryError(message, kind='auth')
        payload = catalog.record_failure(selected, error)
        raise AdminError('refresh failed; previous catalog preserved: ' +
                         json.dumps(payload, ensure_ascii=False)) from None
    fingerprint = channel_fingerprint(channel)
    try:
        entries = discover(channel, secret, opener=opener)
        count = catalog.publish(selected, channel, entries)
    except Exception as exc:
        error = catalog.record_failure(selected, exc, secret=secret)
        raise AdminError('refresh failed; previous catalog preserved: ' +
                         json.dumps(error, ensure_ascii=False)) from None
    return {'channel': selected, 'status': 'refreshed', 'count': count,
            'catalog': catalog.status(selected, fingerprint)}


def output_json(value):
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)

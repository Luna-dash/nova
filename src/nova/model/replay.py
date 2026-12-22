"""Opaque provider replay state, separate from visible assistant text.

State is reusable only on the same protocol, endpoint path and model. Credentials
are neither part of the identity nor persisted in the envelope.
"""
from copy import deepcopy
from urllib.parse import urlsplit


def replay_source(config, client=None):
    raw_url = str(getattr(client, 'base_url', None) or config.base_url or 'https://api.openai.com/v1')
    if raw_url.endswith('$') and len(raw_url) > 1:
        raw_url = raw_url[:-1]
    endpoint = urlsplit(raw_url)
    scheme = endpoint.scheme.lower()
    port = endpoint.port or (443 if scheme == 'https' else 80)
    return {'protocol': config.protocol, 'model': config.model,
            'endpoint': f'{scheme}://{endpoint.hostname}:{port}{endpoint.path.rstrip("/")}'}


def replay_items(content, protocol, source=None):
    state = content.get('metadata', {}).get('provider_replay', {})
    if not isinstance(state, dict) or state.get('version') != 1:
        return []
    origin = state.get('source')
    if not isinstance(origin, dict) or origin.get('protocol') != protocol:
        return []
    if source is not None and origin != source:
        return []
    items = state.get('items')
    return deepcopy(items) if isinstance(items, list) else []


def replay_metadata(source, items):
    return {'provider_replay': {'version': 1, 'source': source, 'items': items}} if items else {}

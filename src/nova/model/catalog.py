"""Non-secret model discovery cache with atomic publication."""
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re

from nova.atomic_io import atomic_text

CACHE_VERSION = 1
MAX_CACHE_BYTES = 16 * 1024 * 1024
ENTRY_FIELDS = ('model_id', 'name', 'provider', 'protocol', 'vision',
                'context_window', 'max_tokens', 'source', 'first_seen', 'last_seen',
                'last_complete', 'last_status')


class CatalogError(ValueError):
    pass


def _now():
    return datetime.now(timezone.utc).isoformat()


def channel_fingerprint(channel):
    # The fingerprint is for invalidation only; do not persist the endpoint.
    value = json.dumps({
        'base_url': channel.base_url, 'driver': channel.driver,
        'connect_timeout': channel.connect_timeout,
    }, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')
    return hashlib.sha256(value).hexdigest()


def _atomic_json(path, value):
    atomic_text(path, json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n')


def _redact(text, secret=None):
    text = re.sub(r'(?i)bearer\s+[^\s,;]+', 'Bearer [redacted]', str(text))
    text = re.sub(r'https?://[^\s,;]+', '[endpoint]', text)
    if secret:
        text = text.replace(secret, '[redacted]')
    return text[:1000]


def failure_payload(exc, secret=None):
    # DiscoveryError is intentionally safe; arbitrary exceptions are not copied.
    if hasattr(exc, 'payload') and callable(exc.payload):
        payload = exc.payload()
        result = {
            'kind': str(payload.get('kind', 'request')),
            'message': _redact(payload.get('message', 'refresh failed'), secret),
            'retryable': bool(payload.get('retryable', False)),
        }
        retry_after = payload.get('retry_after')
        if isinstance(retry_after, (int, float)) and math.isfinite(retry_after):
            result['retry_after'] = retry_after
        return result
    return {'kind': 'error', 'message': f'{type(exc).__name__}: refresh failed', 'retryable': False}


class ModelCatalog:
    def __init__(self, home):
        self.home = Path(home)
        self.path = self.home / 'model_catalog.json'
        self.error_path = self.home / 'model_catalog_error.json'

    def load(self):
        if not self.path.exists():
            return {'version': CACHE_VERSION, 'channels': {}}
        try:
            if self.path.stat().st_size > MAX_CACHE_BYTES:
                raise CatalogError('model catalog cache exceeds the size limit')
            value = json.loads(self.path.read_text(encoding='utf-8'))
        except CatalogError:
            raise
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise CatalogError('model catalog cache is unreadable') from exc
        if not isinstance(value, dict) or value.get('version') != CACHE_VERSION:
            raise CatalogError('model catalog cache version is unsupported')
        if not isinstance(value.get('channels'), dict):
            raise CatalogError('model catalog cache channels are invalid')
        return value

    def entries(self, channel_id):
        channel = self.load()['channels'].get(channel_id, {})
        entries = channel.get('models', []) if isinstance(channel, dict) else []
        if not isinstance(entries, list):
            raise CatalogError('model catalog entries are invalid')
        return tuple(dict(entry) for entry in entries if isinstance(entry, dict))

    def status(self, channel_id, fingerprint=None):
        data = self.load()['channels'].get(channel_id, {})
        if not isinstance(data, dict):
            data = {}
        state = 'missing' if not data else 'complete'
        if data and fingerprint is not None and data.get('fingerprint') != fingerprint:
            state = 'stale'
        result = {
            'state': state,
            'model_count': len(data.get('models', [])) if isinstance(data.get('models', []), list) else 0,
            'last_refresh': data.get('refreshed_at'),
        }
        if self.error_path.exists():
            try:
                failure = json.loads(self.error_path.read_text(encoding='utf-8'))
                if failure.get('channel') == channel_id:
                    result['last_error'] = failure.get('error')
            except (OSError, UnicodeError, json.JSONDecodeError, AttributeError):
                result['last_error'] = {'kind': 'error', 'message': 'failure diagnostic is unreadable'}
        return result

    def publish(self, channel_id, channel, entries):
        fingerprint = channel_fingerprint(channel)
        current = []
        for entry in entries:
            value = entry.payload() if hasattr(entry, 'payload') else dict(entry)
            if not isinstance(value, dict) or not isinstance(value.get('model_id'), str) or not value['model_id']:
                raise CatalogError('cannot publish an invalid catalog entry')
            # Whitelist fields so raw provider responses and credentials cannot enter cache.
            current.append({key: value.get(key) for key in ENTRY_FIELDS if key in value})
        data = self.load()
        previous = data['channels'].get(channel_id, {})
        old_entries = previous.get('models', []) if isinstance(previous, dict) else []
        if not isinstance(old_entries, list):
            old_entries = []
        old_by_id = {entry.get('model_id'): entry for entry in old_entries if isinstance(entry, dict)}
        timestamp = _now()
        seen = set()
        merged = []
        for entry in current:
            model_id = entry['model_id']
            seen.add(model_id)
            old = old_by_id.get(model_id, {})
            entry['source'] = 'discovery'
            entry['first_seen'] = old.get('first_seen', timestamp)
            entry['last_seen'] = timestamp
            entry['last_complete'] = timestamp
            entry['last_status'] = 'seen'
            merged.append(entry)
        for old in old_entries:
            if not isinstance(old, dict) or old.get('model_id') in seen:
                continue
            # Keep historical entries, but make their absence explicit.
            retained = {key: old.get(key) for key in ENTRY_FIELDS if key in old}
            retained['last_complete'] = timestamp
            retained['last_status'] = 'not_seen'
            merged.append(retained)
        data['channels'][channel_id] = {
            'fingerprint': fingerprint, 'status': 'complete', 'refreshed_at': timestamp,
            'models': merged,
        }
        _atomic_json(self.path, data)
        try:
            self.error_path.unlink()
        except FileNotFoundError:
            pass
        return len(current)

    def record_failure(self, channel_id, exc, *, secret=None):
        value = {
            'version': CACHE_VERSION, 'channel': channel_id, 'failed_at': _now(),
            'error': failure_payload(exc, secret),
        }
        _atomic_json(self.error_path, value)
        return value['error']

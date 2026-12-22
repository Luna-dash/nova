"""Leaf helpers for TOML configuration layers; imports nothing from nova."""
import tomllib

# Program settings accepted in settings.toml; model overrides are explicit CLI intent only.
MODEL_OVERRIDE_FIELDS = frozenset({
    'max_tokens', 'reasoning_effort', 'timeout', 'read_timeout', 'context_safety', 'no_usage',
})
RUN_FIELDS = frozenset({
    'run_timeout', 'question_timeout', 'max_steps',
    'model_retries', 'model_retry_timeout', 'tool_batch_chars', 'file_read_chars',
    'code_run_chars', 'context_profile', 'context_prepare', 'context_trigger', 'context_target',
    'context_note', 'no_context_notes',
    'memory_review_enabled', 'memory_review_interval',
    'memory_laya_url', 'memory_laya_credential_env',
    'memory_text_model', 'memory_selector_debug', 'memory_selector_route',
    'tool_result_view', 'context_plugins', 'context_offset', 'session_models',
})

RETENTION_DEFAULTS = {
    'enabled': True,
    'warm_after_days': 30,
    'trash_retention_days': 14,
    'checkpoint_max_turns': 60,
    'checkpoint_retention_days': 30,
    'cold_archive_after_days': 0,
    'max_storage_mib': 2048,
}
RETENTION_FIELDS = frozenset(RETENTION_DEFAULTS)
_RETENTION_BOUNDS = {
    'warm_after_days': (0, 3650),
    'trash_retention_days': (0, 3650),
    'checkpoint_max_turns': (0, 5000),
    'checkpoint_retention_days': (0, 3650),
    'cold_archive_after_days': (0, 3650),
    'max_storage_mib': (0, 1_048_576),
}


class ModelConfigError(ValueError):
    """A stable, non-secret configuration error."""


def normalize_retention_config(raw=None):
    """Validate and fill defaults for the [retention] settings.toml table."""
    result = dict(RETENTION_DEFAULTS)
    if raw is None:
        return result
    if type(raw) is not dict:
        raise ModelConfigError('retention must be a table')
    unknown = sorted(set(raw) - RETENTION_FIELDS)
    if unknown:
        raise ModelConfigError(f'retention has unknown fields: {", ".join(unknown)}')
    if 'enabled' in raw:
        if type(raw['enabled']) is not bool:
            raise ModelConfigError('retention.enabled must be a boolean')
        result['enabled'] = raw['enabled']
    for key, (lo, hi) in _RETENTION_BOUNDS.items():
        if key not in raw:
            continue
        val = raw[key]
        if type(val) is not int or val < lo or val > hi:
            raise ModelConfigError(f'retention.{key} must be an integer between {lo} and {hi}')
        if key == 'max_storage_mib' and 0 < val < 128:
            raise ModelConfigError('retention.max_storage_mib must be 0 (disabled) or between 128 and 1048576')
        result[key] = val
    return result


def _table(value, path):
    if type(value) is not dict:
        raise ModelConfigError(f'{path} must be a table')
    return value


def _fields(value, allowed, required, path):
    table = _table(value, path)
    unknown = sorted(set(table) - set(allowed))
    missing = sorted(set(required) - set(table))
    if unknown:
        raise ModelConfigError(f'{path} has unknown fields: {", ".join(unknown)}')
    if missing:
        raise ModelConfigError(f'{path} is missing fields: {", ".join(missing)}')
    return table


def read_layer(path, allowed):
    if not path.is_file():
        raise ModelConfigError(f'Missing configuration file: {path}')
    if path.stat().st_size > 262144:
        raise ModelConfigError(f'Configuration exceeds 256 KiB: {path}')
    try:
        data = tomllib.loads(path.read_text(encoding='utf-8'))
    except (ValueError, OSError):
        # TOML errors can quote credential-bearing source lines.
        raise ModelConfigError(f'Invalid TOML configuration: {path}') from None
    _fields(data, allowed, (), str(path))
    return data

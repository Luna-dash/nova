"""Validated desktop editing of the existing three-file model configuration.

Credentials are write-only. No network requests during reading or saving.
"""
from copy import deepcopy
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import stat
import threading
import time

import tomlkit

from nova.atomic_io import atomic_text
from nova.model.profiles import parse_model_config
from nova.model.schema import RUN_FIELDS, ModelConfigError, normalize_retention_config

class ModelConfigConflictError(ModelConfigError):
    """Raised when an optimistic concurrency (CAS) check detects concurrent on-disk model config edits."""


_LOCK = threading.RLock()
_FILES = ('channels.toml', 'models.toml', 'settings.toml')
_TXN_FILENAME = '.config_txn.json'
EDITABLE_SETTINGS_FIELDS = frozenset({
    'selection', 'compaction', 'fallback', 'session_models', 'context_offset', 'retention',
    'tool_result_view', 'context_plugins',
    'max_steps', 'run_timeout', 'question_timeout',
    'model_retries', 'model_retry_timeout',
    'tool_batch_chars', 'file_read_chars', 'code_run_chars',
    'context_profile', 'context_prepare', 'context_trigger', 'context_target', 'context_note', 'no_context_notes',
})


def _file_sha(text: str) -> str:
    return sha256(text.encode('utf-8')).hexdigest()


def _snapshot_disk_state(root: Path) -> tuple[dict[str, str | None], dict[str, str | None], str]:
    """Read raw on-disk state of the 3 TOML files without TOML parsing or semantic validation.

    Returns ``(texts, shas, fingerprint)``:
    - ``texts[name]`` is normalized UTF-8 text if the file exists and decodes cleanly, else ``None``.
    - ``shas[name]`` is SHA-256 hex of the normalized text (or raw bytes if non-UTF-8), or ``None`` if absent.
    - ``fingerprint`` equals :func:`read_revision` whenever all 3 files exist as valid UTF-8, and
      otherwise encodes each file's presence + digest so partial or corrupt local states still receive
      strict optimistic concurrency (CAS) protection.
    Raises ``OSError`` if any existing file cannot be read (e.g. permission denied or directory).
    """
    texts: dict[str, str | None] = {}
    shas: dict[str, str | None] = {}
    for name in _FILES:
        path = root / name
        try:
            raw_bytes = path.read_bytes()
        except FileNotFoundError:
            texts[name] = None
            shas[name] = None
            continue
        try:
            text = raw_bytes.decode('utf-8').replace('\r\n', '\n').replace('\r', '\n')
        except UnicodeDecodeError:
            texts[name] = None
            shas[name] = sha256(raw_bytes).hexdigest()
        else:
            texts[name] = text
            shas[name] = _file_sha(text)

    if all(texts[name] is not None for name in _FILES):
        fingerprint = sha256('\0'.join(texts[name] or '' for name in _FILES).encode('utf-8')).hexdigest()
    else:
        parts = [
            f'{name}:missing' if shas[name] is None else f'{name}:raw:{shas[name]}'
            for name in _FILES
        ]
        fingerprint = 'partial:' + sha256('\0'.join(parts).encode('utf-8')).hexdigest()
    return texts, shas, fingerprint


def read_disk_snapshot(config_dir) -> tuple[dict[str, str | None], str]:
    """Recover any pending txn and return ``(texts, fingerprint)`` under ``_LOCK`` without parsing TOML."""
    root = Path(config_dir)
    with _LOCK:
        recover_pending_config_txn(root)
        texts, _shas, fingerprint = _snapshot_disk_state(root)
        return texts, fingerprint


def _documents(root):
    raw = {name: (root / name).read_text(encoding='utf-8') for name in _FILES}
    revision = sha256('\0'.join(raw.values()).encode()).hexdigest()
    return {name: tomlkit.parse(text) for name, text in raw.items()}, revision


def read_revision(config_dir) -> str:
    """Read current 3-TOML joint revision hash without mutating disk."""
    root = Path(config_dir)
    raw = [(root / name).read_text(encoding='utf-8') for name in _FILES]
    return sha256('\0'.join(raw).encode()).hexdigest()


def _quarantine_txn(txn_path: Path) -> None:
    try:
        if txn_path.exists():
            corrupt = txn_path.with_name(f'.config_txn.corrupt.{time.time_ns()}')
            os.replace(txn_path, corrupt)
    except OSError:
        pass


def _plan_txn_recovery(
    raw_txn: bytes,
    current_raw: dict[str, str | None],
    current_shas: dict[str, str | None],
) -> tuple[str, list[tuple[str, str]]]:
    """Pure in-memory planner for config journal recovery.

    Returns ``(decision, writes)`` where ``decision`` is ``'apply'``, ``'drop'``, or ``'quarantine'``.
    Never performs filesystem I/O so transient OS errors cannot be misclassified as journal corruption.
    """
    try:
        txn = json.loads(raw_txn.decode('utf-8'))
        if not isinstance(txn, dict) or txn.get('version') != 1:
            return 'quarantine', []
        files_meta = txn.get('files')
        if not isinstance(files_meta, dict) or set(files_meta) != set(_FILES):
            return 'quarantine', []
        if any(not isinstance(files_meta.get(name), dict) for name in _FILES):
            return 'quarantine', []

        raw_order = txn.get('write_order')
        if raw_order is None:
            write_order = list(_FILES)
        elif isinstance(raw_order, list) and all(isinstance(x, str) and x in _FILES for x in raw_order):
            write_order = list(dict.fromkeys(raw_order))
            for fname in _FILES:
                if fname not in write_order:
                    write_order.append(fname)
        else:
            return 'quarantine', []

        if (
            txn.get('require_channels_final')
            and current_shas['channels.toml'] != files_meta['channels.toml'].get('final_sha256')
        ):
            # Crash happened before channels.toml was swapped; base files are still intact, so drop the pending journal.
            return 'drop', []

        for name in _FILES:
            meta = files_meta[name]
            allowed: set[str | None] = {
                h for h in (meta.get('base_sha256'), meta.get('stage_sha256'), meta.get('final_sha256'))
                if isinstance(h, str) and h
            }
            if 'base_sha256' in meta and meta['base_sha256'] is None:
                allowed.add(None)
            if current_shas[name] not in allowed:
                return 'quarantine', []

        target_texts: dict[str, str] = {}
        for name in ('models.toml', 'settings.toml'):
            meta = files_meta[name]
            if 'final_text' in meta and isinstance(meta['final_text'], str):
                if _file_sha(meta['final_text']) != meta.get('final_sha256'):
                    return 'quarantine', []
                target_texts[name] = meta['final_text']
            elif current_raw[name] is not None:
                target_texts[name] = current_raw[name] or ''
            else:
                return 'quarantine', []

        ch_meta = files_meta['channels.toml']
        ch_current = current_raw['channels.toml']
        if ch_current is None:
            return 'quarantine', []
        del_ch = txn.get('delete_channel_id')
        reorder_ch = txn.get('reorder_channel_ids')
        if isinstance(del_ch, str) and del_ch and current_shas['channels.toml'] != ch_meta.get('final_sha256'):
            ch_doc = tomlkit.parse(ch_current)
            ch_doc.get('channels', {}).pop(del_ch, None)
            rendered_ch = tomlkit.dumps(ch_doc)
            if _file_sha(rendered_ch) != ch_meta.get('final_sha256'):
                return 'quarantine', []
            target_texts['channels.toml'] = rendered_ch
        elif (
            isinstance(reorder_ch, list)
            and reorder_ch
            and all(isinstance(cid, str) for cid in reorder_ch)
            and current_shas['channels.toml'] != ch_meta.get('final_sha256')
        ):
            ch_doc = tomlkit.parse(ch_current)
            _reorder_super_table(ch_doc, 'channels', reorder_ch)
            rendered_ch = tomlkit.dumps(ch_doc)
            if _file_sha(rendered_ch) != ch_meta.get('final_sha256'):
                return 'quarantine', []
            target_texts['channels.toml'] = rendered_ch
        else:
            target_texts['channels.toml'] = ch_current

        target_docs = {name: tomlkit.parse(text) for name, text in target_texts.items()}
        _validate(target_docs)

        writes = [
            (name, target_texts[name])
            for name in write_order
            if name in target_texts and current_shas.get(name) != files_meta[name].get('final_sha256')
        ]
        return 'apply', writes
    except (
        UnicodeDecodeError,
        json.JSONDecodeError,
        tomlkit.exceptions.TOMLKitError,
        ModelConfigError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
    ):
        return 'quarantine', []


def recover_pending_config_txn(config_dir) -> bool:
    """Safely roll forward an interrupted multi-file TOML write using per-file SHA-256 verification.

    Never called from pure read-only ``profiles.load_model_config()``; called under ``HomeLock``
    at desktop/CLI startup and inside ``settings._LOCK`` before reads/writes.
    ``channels.toml`` plaintext/secrets are NEVER stored in the journal.

    Content/schema/external-conflict errors quarantine the stale journal and return ``False``;
    transient ``OSError`` failures (e.g. disk full or locked target file) preserve the journal
    on disk and propagate so callers never overwrite or read past an unfinished transaction.
    """
    root = Path(config_dir)
    txn_path = root / _TXN_FILENAME
    with _LOCK:
        try:
            st = txn_path.lstat()
        except FileNotFoundError:
            return False
        if not stat.S_ISREG(st.st_mode):
            _quarantine_txn(txn_path)
            return False
        try:
            raw_txn = txn_path.read_bytes()
        except FileNotFoundError:
            return False

        current_raw, current_shas, _ = _snapshot_disk_state(root)
        decision, writes = _plan_txn_recovery(raw_txn, current_raw, current_shas)
        if decision == 'quarantine':
            _quarantine_txn(txn_path)
            return False
        if decision == 'drop':
            txn_path.unlink(missing_ok=True)
            return False

        for name, content in writes:
            atomic_text(root / name, content)
        txn_path.unlink(missing_ok=True)
        return True


def _public(docs, revision):
    from nova.credential_vault import is_credential_ref
    channels = deepcopy(docs['channels.toml'].unwrap().get('channels', {}))
    for channel in channels.values():
        raw_key = channel.pop('api_key', '')
        stripped = raw_key.strip() if isinstance(raw_key, str) else ''
        is_ref = is_credential_ref(stripped)
        channel['credential_configured'] = bool(stripped)
        channel['credential_source'] = 'vault' if is_ref else ('plaintext' if stripped else 'none')
        channel['credential_ref'] = stripped if is_ref else ''
    return {'revision': revision, 'channels': channels,
            'models': docs['models.toml'].unwrap(),
            'settings': docs['settings.toml'].unwrap()}


def read_config(config_dir):
    with _LOCK:
        recover_pending_config_txn(config_dir)
        docs, revision = _documents(Path(config_dir))
        return _public(docs, revision)


def _validate(docs):
    channels = deepcopy(docs['channels.toml'].unwrap().get('channels', {}))
    for channel in channels.values():
        channel.pop('api_key', None)
    settings = docs['settings.toml'].unwrap()
    config = parse_model_config({**docs['models.toml'].unwrap(), 'channels': channels,
        **{key: value for key, value in settings.items() if key in ('selection', 'compaction', 'fallback')},
        'run': {key: value for key, value in settings.items() if key in RUN_FIELDS}})
    from nova.model.resolve import resolve_model
    for profile in config.models:
        resolve_model(config, profile_id=profile)
    for purpose in config.selection:
        resolve_model(config, purpose=purpose)
    for purpose, chain in config.fallback.items():
        if not isinstance(chain, (list, tuple)):
            continue
        for profile_id in chain:
            resolve_model(config, profile_id=profile_id, purpose=purpose)
    unknown = set(settings) - {'selection', 'compaction', 'fallback', 'retention', *RUN_FIELDS}
    if unknown:
        raise ModelConfigError('Unknown settings fields')
    if 'retention' in settings:
        normalize_retention_config(settings['retention'])
    offset = settings.get('context_offset', 0)
    if type(offset) is not int:
        raise ModelConfigError('context_offset must be an integer')
    pool = settings.get('session_models')
    if pool is not None and (type(pool) is not list or any(type(item) is not str or item not in config.models for item in pool)
                            or len(set(pool)) != len(pool)):
        raise ModelConfigError('session_models must contain unique configured profile identifiers')
    from nova.model.context_optimizer import resolve_context_optimizer
    if 'tool_result_view' in settings:
        try:
            resolve_context_optimizer(settings['tool_result_view'])
        except ValueError as exc:
            raise ModelConfigError(str(exc)) from None
    if 'context_plugins' in settings:
        plugins = settings['context_plugins']
        if type(plugins) is not list or any(type(item) is not str for item in plugins):
            raise ModelConfigError('context_plugins must be an array of plugin names')
        try:
            resolve_context_optimizer(plugins=plugins)
        except ValueError as exc:
            raise ModelConfigError(str(exc)) from None
    if 'context_profile' in settings:
        from nova.context.contracts import resolve_context_profile
        try:
            resolve_context_profile(settings['context_profile'])
        except ValueError as exc:
            raise ModelConfigError(str(exc)) from None
    if 'no_context_notes' in settings and type(settings['no_context_notes']) is not bool:
        raise ModelConfigError('no_context_notes must be a boolean')
    for key in ('max_steps', 'question_timeout', 'run_timeout', 'model_retries', 'model_retry_timeout',
                'tool_batch_chars', 'file_read_chars', 'code_run_chars',
                'context_prepare', 'context_trigger', 'context_target', 'context_note'):
        if key not in settings:
            continue
        val = settings[key]
        is_float_ok = key in ('run_timeout', 'question_timeout', 'model_retry_timeout')
        if type(val) not in ((int, float) if is_float_ok else (int,)) or not math.isfinite(val):
            raise ModelConfigError(f'{key} must be a valid number')
        if key in ('max_steps', 'question_timeout') and val <= 0:
            raise ModelConfigError(f'{key} must be positive')
        if key == 'context_trigger' and val < 4000:
            raise ModelConfigError('context_trigger must be an integer >= 4000')
        if val < 0:
            raise ModelConfigError(f'{key} must be non-negative')
    return config


_PURPOSE_LABELS = {
    'main': '默认会话模型 (selection.main)',
    'compaction': '上下文整理模型 (selection.compaction)',
    'text': '文本用途模型 (selection.text)',
    'image': '图像理解模型 (selection.image)',
    'subagent': '子代理默认模型 (selection.subagent)',
    'subagent_research': '只读调研子代理模型 (selection.subagent_research)',
    'subagent_general': '实施交付子代理模型 (selection.subagent_general)',
}
_SELECTION_PURPOSES = ('main', 'compaction', 'text', 'image', 'subagent', 'subagent_research', 'subagent_general')


def _dedupe_list(items):
    seen = set()
    result = []
    for item in items:
        if item not in seen:
            seen.add(item)
            result.append(item)
    return result


def _clean_model_references(models_doc, settings_doc, targets, *, replace_with=None, clear_optional=True):
    """Remove or rebind references to ``targets`` across models.toml and settings.toml.

    Returns ``(models_changed, settings_changed, blocking_labels)``.
    """
    target_set = set(targets)
    models_changed = False
    settings_changed = False
    blocking = []

    tags = models_doc.get('tags')
    if isinstance(tags, dict):
        for tag, members in list(tags.items()):
            if isinstance(members, list) and any(m in target_set for m in members):
                new_members = [m for m in members if m not in target_set]
                if replace_with is not None:
                    new_members = _dedupe_list([replace_with if m in target_set else m for m in members])
                tags[tag] = new_members
                models_changed = True

    pool = settings_doc.get('session_models')
    if isinstance(pool, list) and any(m in target_set for m in pool):
        if replace_with is not None:
            settings_doc['session_models'] = _dedupe_list(
                [replace_with if m in target_set else m for m in pool]
            )
        else:
            settings_doc['session_models'] = [m for m in pool if m not in target_set]
        settings_changed = True

    fallback = settings_doc.get('fallback')
    if isinstance(fallback, dict):
        for purpose in ('main', 'compaction'):
            chain = fallback.get(purpose)
            if isinstance(chain, list) and any(m in target_set for m in chain):
                if replace_with is not None:
                    fallback[purpose] = _dedupe_list(
                        [replace_with if m in target_set else m for m in chain]
                    )
                else:
                    fallback[purpose] = [m for m in chain if m not in target_set]
                settings_changed = True

    selection = settings_doc.get('selection')
    if isinstance(selection, dict):
        if 'approval' in selection:
            del selection['approval']
            settings_changed = True
        for purpose in _SELECTION_PURPOSES:
            current = selection.get(purpose)
            if current in target_set:
                if replace_with is not None:
                    selection[purpose] = replace_with
                    settings_changed = True
                elif purpose != 'main' and clear_optional:
                    del selection[purpose]
                    settings_changed = True
                else:
                    blocking.append(_PURPOSE_LABELS.get(purpose, f'selection.{purpose}'))

    if replace_with is not None and isinstance(settings_doc.get('session_models'), list):
        if replace_with not in settings_doc['session_models']:
            settings_doc['session_models'] = [*settings_doc['session_models'], replace_with]
            settings_changed = True

    return models_changed, settings_changed, blocking


def _rewrite_model_references(models_doc, settings_doc, old_name, new_name):
    """Atomically rewrite all references from ``old_name`` to ``new_name``."""
    models_changed = False
    settings_changed = False

    tags = models_doc.get('tags')
    if isinstance(tags, dict):
        for tag, members in list(tags.items()):
            if isinstance(members, list) and old_name in members:
                tags[tag] = _dedupe_list([new_name if m == old_name else m for m in members])
                models_changed = True

    pool = settings_doc.get('session_models')
    if isinstance(pool, list) and old_name in pool:
        settings_doc['session_models'] = _dedupe_list([new_name if m == old_name else m for m in pool])
        settings_changed = True

    fallback = settings_doc.get('fallback')
    if isinstance(fallback, dict):
        for purpose in ('main', 'compaction'):
            chain = fallback.get(purpose)
            if isinstance(chain, list) and old_name in chain:
                fallback[purpose] = _dedupe_list([new_name if m == old_name else m for m in chain])
                settings_changed = True

    selection = settings_doc.get('selection')
    if isinstance(selection, dict):
        if 'approval' in selection:
            del selection['approval']
            settings_changed = True
        for purpose in _SELECTION_PURPOSES:
            if selection.get(purpose) == old_name:
                selection[purpose] = new_name
                settings_changed = True

    return models_changed, settings_changed


def _reorder_super_table(doc, section: str, order: list[str]) -> bool:
    """Rebuild a TOML super-table (``[models]`` / ``[channels]``) in ``order`` while preserving sub-table formatting."""
    existing = doc.get(section)
    if not isinstance(existing, dict):
        return False
    current_keys = list(existing.keys())
    if current_keys == order:
        return False
    rebuilt = tomlkit.table(is_super_table=True)
    for key in order:
        rebuilt[key] = existing[key]
    doc[section] = rebuilt
    return True


def _validate_exact_order(raw_order: object, existing_keys: list[str], label: str) -> list[str]:
    if type(raw_order) is not list or not all(isinstance(item, str) for item in raw_order):
        raise ModelConfigError(f'{label}排序参数必须是字符串数组')
    if len(raw_order) != len(set(raw_order)):
        raise ModelConfigError(f'{label}排序包含重复项')
    if set(raw_order) != set(existing_keys):
        raise ModelConfigError(f'{label}排序与当前配置项不一致，请刷新后重试')
    return list(raw_order)


def _sync_session_pool_order(settings_doc, model_order: list[str]) -> bool:
    """Align ``settings.session_models`` relative ordering to ``model_order`` without changing membership."""
    raw_pool = settings_doc.get('session_models')
    if not isinstance(raw_pool, list):
        return False
    pool_set = {str(item) for item in raw_pool}
    aligned = [mid for mid in model_order if mid in pool_set]
    for item in raw_pool:
        sid = str(item)
        if sid not in aligned:
            aligned.append(sid)
    if aligned == [str(item) for item in raw_pool]:
        return False
    settings_doc['session_models'] = aligned
    return True


def save_config(config_dir, request):
    """Validated atomic editing across the three-file model configuration."""
    root = Path(config_dir)
    with _LOCK:
        recover_pending_config_txn(root)
        base_raw = {name: (root / name).read_text(encoding='utf-8') for name in _FILES}
        docs = {name: tomlkit.parse(text) for name, text in base_raw.items()}
        revision = sha256('\0'.join(base_raw.values()).encode()).hexdigest()
        if request.get('revision') != revision:
            raise ModelConfigError('配置已被其他操作修改，请重新载入后保存')
        kind, name, values = request.get('kind'), request.get('name'), request.get('values')
        valid_kinds = (
            'channel', 'model', 'models', 'settings',
            'delete_channel', 'delete_model',
            'batch_add_models', 'rename_model',
            'reorder_models', 'reorder_channels',
        )
        if kind not in valid_kinds or type(values) is not dict:
            raise ModelConfigError('Invalid model settings operation')
        if kind in ('channel', 'model', 'delete_channel', 'delete_model', 'rename_model'):
            from nova.model.profiles import _identifier
            _identifier(name, 'model' if kind == 'rename_model' else kind)
        write_order = []
        stage_models_text = None
        delete_channel_id = None
        reorder_channel_ids = None

        if kind == 'delete_model':
            models_doc = docs['models.toml']
            settings_doc = docs['settings.toml']
            table = models_doc.get('models', {})
            if name not in table:
                raise ModelConfigError('Entry no longer exists')
            cascade = values.get('cascade') is True
            replace_with = values.get('replace_with')
            if replace_with == '':
                replace_with = None
            if replace_with is not None:
                from nova.model.profiles import _identifier
                _identifier(replace_with, 'replace_with')
                if replace_with == name or replace_with not in table:
                    raise ModelConfigError(f'替代模型「{replace_with}」不存在')
            del table[name]
            if cascade:
                clear_optional = values.get('clear_optional', True) is True
                _, settings_changed, blocking = _clean_model_references(
                    models_doc,
                    settings_doc,
                    (name,),
                    replace_with=replace_with,
                    clear_optional=clear_optional,
                )
                if blocking:
                    raise ModelConfigError(
                        f'模型「{name}」正被引用（{"、".join(blocking)}），请先选择替代模型。'
                    )
                if settings_changed:
                    write_order.append('settings.toml')
            write_order.append('models.toml')

        elif kind == 'delete_channel':
            channels_doc = docs['channels.toml']
            models_doc = docs['models.toml']
            settings_doc = docs['settings.toml']
            table = channels_doc.get('channels', {})
            if name not in table:
                raise ModelConfigError('Entry no longer exists')
            cascade = values.get('cascade') is True
            remove_models = values.get('remove_models') is True
            models_table = models_doc.get('models', {})
            channel_models = [
                pid for pid, entry in list(models_table.items())
                if isinstance(entry, dict) and entry.get('channel') == name
            ]
            if cascade and remove_models and channel_models:
                replace_with = values.get('replace_with')
                if replace_with == '':
                    replace_with = None
                if replace_with is not None:
                    from nova.model.profiles import _identifier
                    _identifier(replace_with, 'replace_with')
                    if replace_with not in models_table or replace_with in channel_models:
                        raise ModelConfigError(f'替代模型「{replace_with}」必须属于其他渠道')
                for pid in channel_models:
                    del models_table[pid]
                clear_optional = values.get('clear_optional', True) is True
                _, settings_changed, blocking = _clean_model_references(
                    models_doc,
                    settings_doc,
                    channel_models,
                    replace_with=replace_with,
                    clear_optional=clear_optional,
                )
                if blocking:
                    raise ModelConfigError(
                        f'渠道「{name}」下有模型正被引用（{"、".join(blocking)}），请先选择其他渠道的替代模型。'
                    )
                if settings_changed:
                    write_order.append('settings.toml')
                write_order.append('models.toml')
            del table[name]
            delete_channel_id = name
            write_order.append('channels.toml')

        elif kind == 'channel':
            doc = docs['channels.toml']
            if set(values) - {'base_url', 'driver', 'connect_timeout', 'api_key'}:
                raise ModelConfigError('Unknown channel fields')
            table = doc.setdefault('channels', {})
            old = table.get(name, {})
            # Blank credential means keep existing; never send a secret back to the UI.
            raw_key = values.get('api_key')
            if raw_key is not None and type(raw_key) is not str:
                raise ModelConfigError('Channel api_key must be a string')
            cleaned_key = raw_key.strip() if isinstance(raw_key, str) else ''
            if cleaned_key.startswith('credential://'):
                from nova.credential_vault import parse_credential_ref
                if not parse_credential_ref(cleaned_key):
                    raise ModelConfigError('凭证引用格式应为 credential://服务代号/字段代号')
            entry = {**values, 'api_key': cleaned_key or old.get('api_key', '')}
            table[name] = entry
            write_order.append('channels.toml')

        elif kind == 'model':
            models_doc = docs['models.toml']
            settings_doc = docs['settings.toml']
            models_table = models_doc.setdefault('models', {})
            is_new = name not in models_table
            models_table[name] = values
            write_order.append('models.toml')
            if is_new and request.get('add_to_pool') is True:
                pool = settings_doc.get('session_models')
                if isinstance(pool, list) and name not in pool:
                    settings_doc['session_models'] = [*pool, name]
                    write_order.append('settings.toml')

        elif kind == 'batch_add_models':
            from nova.model.profiles import _identifier
            models_doc = docs['models.toml']
            settings_doc = docs['settings.toml']
            raw_batch = values.get('models')
            if type(raw_batch) is not dict or not raw_batch:
                raise ModelConfigError('请选择至少一个要添加的模型')
            skip_existing = values.get('skip_existing', True) is True
            add_to_pool = values.get('add_to_pool', True) is True
            models_table = models_doc.setdefault('models', {})
            added = []
            for pid, entry in raw_batch.items():
                _identifier(pid, 'model')
                if type(entry) is not dict:
                    raise ModelConfigError(f'models.{pid} must be a table')
                if pid in models_table and skip_existing:
                    continue
                models_table[pid] = entry
                added.append(pid)
            if added:
                write_order.append('models.toml')
                if add_to_pool and isinstance(settings_doc.get('session_models'), list):
                    pool = list(settings_doc['session_models'])
                    changed_pool = False
                    for pid in added:
                        if pid not in pool:
                            pool.append(pid)
                            changed_pool = True
                    if changed_pool:
                        settings_doc['session_models'] = pool
                        write_order.append('settings.toml')

        elif kind == 'rename_model':
            from nova.model.profiles import _identifier
            models_doc = docs['models.toml']
            settings_doc = docs['settings.toml']
            models_table = models_doc.get('models', {})
            if name not in models_table:
                raise ModelConfigError('Entry no longer exists')
            raw_new_name = values.get('new_name')
            new_name = name if raw_new_name is None else raw_new_name
            _identifier(new_name, 'model')
            updated_model = values.get('model')
            if updated_model is not None and type(updated_model) is not dict:
                raise ModelConfigError('Updated model configuration must be a table')
            existing_entry = deepcopy(models_table[name].unwrap() if hasattr(models_table[name], 'unwrap') else dict(models_table[name]))
            final_entry = updated_model if updated_model is not None else existing_entry
            if new_name != name:
                if new_name in models_table:
                    raise ModelConfigError(f'模型配置标识「{new_name}」已存在')
                # Build 3-phase staging models.toml (contains both old_name and new_name)
                # so no crash point ever leaves settings.toml with a dangling reference.
                stage_doc = deepcopy(models_doc)
                stage_doc.get('models', {})[new_name] = deepcopy(final_entry)
                del models_table[name]
                models_table[new_name] = final_entry
                _, settings_changed = _rewrite_model_references(models_doc, settings_doc, name, new_name)
                if settings_changed:
                    stage_models_text = tomlkit.dumps(stage_doc)
                    write_order.append('settings.toml')
                write_order.append('models.toml')
            else:
                models_table[name] = final_entry
                write_order.append('models.toml')

        elif kind == 'reorder_models':
            models_doc = docs['models.toml']
            settings_doc = docs['settings.toml']
            models_table = models_doc.get('models', {})
            existing_keys = list(models_table.keys()) if isinstance(models_table, dict) else []
            order = _validate_exact_order(values.get('order'), existing_keys, '模型')
            if _reorder_super_table(models_doc, 'models', order):
                write_order.append('models.toml')
            if _sync_session_pool_order(settings_doc, order):
                write_order.append('settings.toml')

        elif kind == 'reorder_channels':
            channels_doc = docs['channels.toml']
            models_doc = docs['models.toml']
            settings_doc = docs['settings.toml']
            channels_table = channels_doc.get('channels', {})
            existing_ch = list(channels_table.keys()) if isinstance(channels_table, dict) else []
            ch_order = _validate_exact_order(values.get('order'), existing_ch, '渠道')
            if _reorder_super_table(channels_doc, 'channels', ch_order):
                write_order.append('channels.toml')
                reorder_channel_ids = ch_order
            # Stably group models by the new channel order while preserving each channel's internal model order
            models_table = models_doc.get('models', {})
            if isinstance(models_table, dict) and models_table:
                ch_rank = {cid: idx for idx, cid in enumerate(ch_order)}
                grouped_models = sorted(
                    list(models_table.keys()),
                    key=lambda mid: ch_rank.get(str((models_table.get(mid) or {}).get('channel', '')), len(ch_order)),
                )
                if _reorder_super_table(models_doc, 'models', grouped_models):
                    write_order.append('models.toml')
                if _sync_session_pool_order(settings_doc, grouped_models):
                    write_order.append('settings.toml')

        elif kind == 'models':
            doc = docs['models.toml']
            if set(values) - {'models', 'tags', 'defaults'}:
                raise ModelConfigError('Unknown model configuration fields')
            for key in ('models', 'tags', 'defaults'):
                doc.pop(key, None)
            doc.update(values)
            write_order.append('models.toml')

        else:
            doc = docs['settings.toml']
            if set(values) - EDITABLE_SETTINGS_FIELDS:
                raise ModelConfigError('Unknown model routing fields')
            for legacy in ('memory_text_model', 'memory_review_enabled', 'memory_review_interval',
                           'memory_laya_url', 'memory_laya_credential_env',
                           'memory_selector_debug', 'memory_selector_route'):
                doc.pop(legacy, None)
            for key, value in values.items():
                if value is None:
                    doc.pop(key, None)
                elif key == 'selection' and isinstance(value, dict):
                    cleaned_sel = {k: v for k, v in value.items() if k != 'approval'}
                    doc[key] = cleaned_sel
                elif key == 'retention':
                    normalized = normalize_retention_config(value)
                    tbl = tomlkit.table()
                    for rk, rv in normalized.items():
                        tbl[rk] = rv
                    doc['retention'] = tbl
                else:
                    doc[key] = value
            write_order.append('settings.toml')

        _validate(docs)
        rendered = {name: tomlkit.dumps(docs[name]) for name in _FILES}
        unique_order = list(dict.fromkeys(write_order))
        multi_file = len(unique_order) >= 2 or stage_models_text is not None
        txn_path = root / _TXN_FILENAME
        if multi_file:
            files_meta = {}
            for fname in _FILES:
                entry_meta = {
                    'base_sha256': _file_sha(base_raw[fname]),
                    'final_sha256': _file_sha(rendered[fname]),
                }
                if fname == 'models.toml' and stage_models_text is not None:
                    entry_meta['stage_sha256'] = _file_sha(stage_models_text)
                # Security invariant: NEVER write channels.toml content/secrets into the journal.
                if fname != 'channels.toml' and fname in unique_order:
                    entry_meta['final_text'] = rendered[fname]
                files_meta[fname] = entry_meta
            txn_payload = {
                'version': 1,
                'write_order': unique_order,
                'files': files_meta,
            }
            if delete_channel_id is not None:
                txn_payload['delete_channel_id'] = delete_channel_id
            if reorder_channel_ids is not None:
                txn_payload['reorder_channel_ids'] = reorder_channel_ids
            atomic_text(txn_path, json.dumps(txn_payload, ensure_ascii=False, indent=2) + '\n')

        if stage_models_text is not None:
            atomic_text(root / 'models.toml', stage_models_text)
        for filename in unique_order:
            atomic_text(root / filename, rendered[filename])
        if multi_file:
            try:
                txn_path.unlink(missing_ok=True)
            except OSError:
                pass
        fresh, revision = _documents(root)
        return _public(fresh, revision)


def migrate_channel_credential_to_vault(config_dir, channel_id, vault, *, card_name=None):
    """Move a plaintext channel api_key into the encrypted vault and replace it with credential://."""
    import re
    from nova.credential_vault import NAME, VaultError, is_credential_ref, website_url
    from nova.model.profiles import _identifier
    if vault is None:
        raise VaultError('Credential vault is unavailable', code='vault_unavailable')
    _identifier(channel_id, 'channel')
    root = Path(config_dir)
    with _LOCK:
        recover_pending_config_txn(root)
        docs, _ = _documents(root)
        channels = docs['channels.toml'].get('channels', {})
        if channel_id not in channels:
            raise ModelConfigError(f'Unknown channel: {channel_id}')
        entry = channels[channel_id]
        raw_key = entry.get('api_key', '')
        if not isinstance(raw_key, str) or not raw_key.strip():
            raise ModelConfigError('该渠道尚未配置 API Key，无法迁移')
        cleaned = raw_key.strip()
        if is_credential_ref(cleaned):
            raise ModelConfigError('该渠道已使用保险库凭证引用，无需重复迁移')
        if card_name is None:
            slug = re.sub(r'[^a-z0-9_-]+', '_', channel_id.lower()).strip('_-') or 'default'
            card_name = f'channel_{slug}'[:64]
        if not NAME.fullmatch(card_name):
            raise VaultError('Invalid credential card name', code='invalid_card')
        # Ensure vault is unlocked before modifying anything.
        vault_status = vault.status()
        if vault_status['locked']:
            raise VaultError('Vault locked; open desktop Credentials to unlock', code='vault_locked')
        existing = next((c for c in vault_status['cards'] if c['name'] == card_name), None)
        base_url = str(entry.get('base_url', '') or '').strip().rstrip('$')
        site = ''
        if base_url:
            try:
                site = website_url(base_url)
            except VaultError:
                site = ''
        channel_tag = channel_id[:32]
        if existing is not None:
            fields = [
                {
                    'name': f['name'], 'label': f.get('label', ''), 'header': f.get('header', ''),
                    'prefix': f.get('prefix', ''), 'env_var': f.get('env_var', ''),
                    'sensitive': f.get('sensitive', True),
                }
                for f in existing['fields']
            ]
            target_field = next((f for f in fields if f['name'] == 'api_key'), None)
            if target_field is not None:
                target_field['value'] = cleaned
                target_field['sensitive'] = True
            else:
                fields.append({
                    'name': 'api_key', 'label': 'API Key', 'value': cleaned,
                    'header': '', 'prefix': '', 'env_var': '', 'sensitive': True,
                })
            card_payload = {
                'name': card_name,
                'title': existing['title'],
                'website': existing.get('website') or site,
                'kind': existing.get('kind', 'api_key'),
                'tags': list(dict.fromkeys([*(existing.get('tags') or ()), 'model-channel', channel_tag]))[:12],
                'notes': existing.get('notes') or f'模型渠道 {channel_id} API Key',
                'endpoint': existing.get('endpoint', ''),
                'method': existing.get('method', 'GET'),
                'enabled': existing.get('enabled', False),
                'fields': fields,
            }
        else:
            card_payload = {
                'name': card_name,
                'title': f'模型渠道 · {channel_id}'[:100],
                'website': site,
                'kind': 'api_key',
                'tags': ['model-channel', channel_tag][:12],
                'notes': f'由 channels.toml 迁移的模型渠道 {channel_id} 凭证'[:240],
                'endpoint': '',
                'method': 'GET',
                'enabled': False,
                'fields': [{
                    'name': 'api_key', 'label': 'API Key', 'value': cleaned,
                    'header': '', 'prefix': '', 'env_var': '', 'sensitive': True,
                }],
            }
        reference = f'credential://{card_name}/api_key'
        entry['api_key'] = reference
        _validate(docs)
        rendered_channels = tomlkit.dumps(docs['channels.toml'])
        updated_vault = vault.save(card_payload)
        atomic_text(root / 'channels.toml', rendered_channels)
        vault.record_audit(
            'channel_migrate', outcome='ok', service=card_name,
            references=[reference], actor='desktop', detail=f'channel:{channel_id}',
        )
        fresh, new_revision = _documents(root)
        return {
            'channel': channel_id,
            'reference': reference,
            'config': _public(fresh, new_revision),
            'vault': updated_vault,
        }


def read_raw_bundle(config_dir) -> tuple[dict[str, str], str]:
    """Read and validate the 3 raw TOML model config files under ``_LOCK``."""
    root = Path(config_dir)
    with _LOCK:
        recover_pending_config_txn(root)
        raw = {name: (root / name).read_text(encoding='utf-8') for name in _FILES}
        try:
            docs = {name: tomlkit.parse(text) for name, text in raw.items()}
        except Exception as exc:
            raise ModelConfigError(f'TOML 语法错误：{exc}') from None
        _validate(docs)
        revision = sha256('\0'.join(raw.values()).encode()).hexdigest()
        return raw, revision


def apply_synced_bundle(
    config_dir,
    files: dict[str, str],
    *,
    backup_root: Path | None = None,
    version_tag: str = 'remote',
    max_backups: int = 10,
    expected_revision: str | None = None,
) -> dict:
    """Validate, CAS-check, backup, and crash-safely replace all 3 model config TOMLs from a synced bundle."""
    if not isinstance(files, dict) or set(files.keys()) != set(_FILES):
        raise ModelConfigError('同步配置包缺少必需的 TOML 文件（channels.toml / models.toml / settings.toml）')
    for fname in _FILES:
        if not isinstance(files.get(fname), str):
            raise ModelConfigError(f'同步配置包中的 {fname} 必须是字符串')

    root = Path(config_dir)
    with _LOCK:
        recover_pending_config_txn(root)
        # Validate target documents strictly before touching disk.
        try:
            target_docs = {name: tomlkit.parse(files[name]) for name in _FILES}
        except Exception as exc:
            raise ModelConfigError(f'云端 TOML 语法错误，已拒绝覆盖本机配置：{exc}') from None
        _validate(target_docs)

        # Read current raw on-disk state inside _LOCK for idempotency + strict optimistic concurrency (CAS),
        # covering partial-file and corrupt-file states identically to complete configs.
        base_texts, base_shas, current_revision = _snapshot_disk_state(root)

        # Idempotent short-circuit: target already active on disk (never treat identical state as conflict).
        if all(base_texts[fname] == files[fname] for fname in _FILES):
            fresh, new_revision = _documents(root)
            return {
                'changed': False,
                'revision': new_revision,
                'backup_path': None,
                'config': _public(fresh, new_revision),
            }

        if expected_revision is not None and current_revision != expected_revision:
            raise ModelConfigConflictError(
                '下载期间本机模型配置已被其他操作修改（revision mismatch），已中止覆盖以保护本地改动'
            )

        backup_path: str | None = None
        if backup_root is not None:
            from datetime import datetime, timezone
            stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
            safe_tag = ''.join(ch for ch in str(version_tag) if ch.isalnum() or ch in ('-', '_', '.'))[:24] or 'sync'
            snap_dir = Path(backup_root) / f'{stamp}-{safe_tag}'
            snap_dir.mkdir(parents=True, exist_ok=True)
            for fname in _FILES:
                src = root / fname
                if src.is_file():
                    if base_texts[fname] is not None:
                        atomic_text(snap_dir / fname, base_texts[fname] or '')
                    else:
                        tmp_bak = snap_dir / f'.{fname}.tmp'
                        tmp_bak.write_bytes(src.read_bytes())
                        os.replace(tmp_bak, snap_dir / fname)
            backup_path = str(snap_dir)
            # Keep only the latest `max_backups` backup directories.
            try:
                dirs = sorted(
                    [p for p in Path(backup_root).iterdir() if p.is_dir()],
                    key=lambda p: p.name,
                    reverse=True,
                )
                for old in dirs[max_backups:]:
                    for child in old.iterdir():
                        child.unlink(missing_ok=True)
                    old.rmdir()
            except OSError:
                pass

        # Crash-safe multi-file replace: ALWAYS record models.toml/settings.toml roll-forward journal
        # (including when initial files are absent via base_sha256=null) WITHOUT storing any channels.toml secrets,
        # then swap channels -> models -> settings.
        root.mkdir(parents=True, exist_ok=True)
        txn_path = root / _TXN_FILENAME
        files_meta = {}
        for fname in _FILES:
            entry_meta: dict[str, str | None] = {
                'base_sha256': base_shas[fname],
                'final_sha256': _file_sha(files[fname]),
            }
            if fname != 'channels.toml':
                entry_meta['final_text'] = files[fname]
            files_meta[fname] = entry_meta
        txn_payload = {
            'version': 1,
            'write_order': list(_FILES),
            'require_channels_final': True,
            'files': files_meta,
        }
        atomic_text(txn_path, json.dumps(txn_payload, ensure_ascii=False, indent=2) + '\n')

        for fname in _FILES:
            atomic_text(root / fname, files[fname])
        try:
            txn_path.unlink(missing_ok=True)
        except OSError:
            pass
        fresh, new_revision = _documents(root)
        return {
            'changed': True,
            'revision': new_revision,
            'backup_path': backup_path,
            'config': _public(fresh, new_revision),
        }

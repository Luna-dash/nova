"""Built-in direct encrypted NOVA model config sync client (NVMS1) with read/write separation.

Orchestrates stateful per-home config persistence, OS secret storage, CAS two-phase fetch/commit,
and daily auto-sync on top of pure crypto/diff helpers (``sync_diff``) and direct HTTPS transport
(``sync_transport``).
"""
from __future__ import annotations

from dataclasses import dataclass
import datetime as dt
import hashlib
import json
import logging
import os
from pathlib import Path
import sys
import threading
import time
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    import httpx

from nova.model.settings import (
    ModelConfigConflictError,
    ModelConfigError,
    apply_synced_bundle,
    read_disk_snapshot,
    read_raw_bundle,
)
from nova.model.sync_diff import (
    BUNDLE_FORMAT,
    HKDF_SALT,
    INFO_DATA_KEY,
    INFO_KEYNAME,
    INFO_META_KEY,
    MAGIC,
    MAX_CONTAINER,
    ONBOARDING_PREFIX,
    ModelSyncError,
    _device_label,
    _safe_remote_meta_view,
    _validate_secret_input,
    build_container,
    decode_bundle,
    decrypt_block,
    derive_data_key,
    derive_meta_key,
    derive_storage_key,
    encode_bundle,
    encrypt_block,
    export_onboarding_code,
    find_vault_ref_warnings,
    mask_secret,
    normalize_sync_url,
    parse_container,
    parse_onboarding_code,
    sha256_hex,
    summarize_bundle_diff,
)
from nova.model.sync_transport import (
    RemoteSnapshot,
    SyncHttpTransport,
    _norm_etag,
)
from nova.personas import atomic_text

log = logging.getLogger(__name__)

ENV_SYNC_URL = 'NOVA_MODEL_SYNC_URL'
ENV_SYNC_KEY = 'NOVA_MODEL_SYNC_KEY'
ENV_WRITE_TOKEN = 'NOVA_MODEL_SYNC_WRITE_TOKEN'

__all__ = [
    'BUNDLE_FORMAT',
    'ENV_SYNC_KEY',
    'ENV_SYNC_URL',
    'ENV_WRITE_TOKEN',
    'HKDF_SALT',
    'INFO_DATA_KEY',
    'INFO_KEYNAME',
    'INFO_META_KEY',
    'MAGIC',
    'MAX_CONTAINER',
    'ONBOARDING_PREFIX',
    'ModelSyncError',
    'ModelSyncService',
    'PreparedDailyAutoSync',
    'PreparedSyncFetch',
    'RemoteSnapshot',
    'SyncHttpTransport',
    'SyncSecretStore',
    'build_container',
    'decode_bundle',
    'decrypt_block',
    'derive_data_key',
    'derive_meta_key',
    'derive_storage_key',
    'encode_bundle',
    'encrypt_block',
    'export_onboarding_code',
    'find_vault_ref_warnings',
    'mask_secret',
    'normalize_sync_url',
    'parse_container',
    'parse_onboarding_code',
    'sha256_hex',
    'summarize_bundle_diff',
]


# ---------------------------------------------------------------------------
# OS Credential Manager secret storage (isolated per NOVA home directory)
# ---------------------------------------------------------------------------

class SyncSecretStore:
    """Pluggable OS secret store; defaults to Windows Credential Manager via win32cred."""

    def __init__(self, home_dir: Path) -> None:
        resolved = str(Path(home_dir).expanduser().resolve())
        norm = resolved.casefold() if sys.platform == 'win32' else resolved
        scope = hashlib.sha256(norm.encode('utf-8')).hexdigest()[:16]
        self._targets = {
            'read': f'NOVA/model-sync-read/{scope}',
            'write': f'NOVA/model-sync-write/{scope}',
        }

    def supported(self) -> bool:
        if sys.platform != 'win32':
            return False
        try:
            import win32cred  # noqa: F401
            return True
        except ImportError:
            return False

    def backend_source(self) -> str:
        return 'wincred' if self.supported() else 'unavailable'

    def read(self, slot: str) -> str | None:
        if not self.supported():
            return None
        import pywintypes
        import win32cred
        target = self._targets[slot]
        try:
            row = win32cred.CredRead(target, win32cred.CRED_TYPE_GENERIC, 0)
        except pywintypes.error as exc:
            if exc.winerror == 1168:
                return None
            return None
        blob = row.get('CredentialBlob')
        if isinstance(blob, bytes):
            try:
                text = blob.decode('utf-16-le')
            except UnicodeDecodeError:
                text = blob.decode('utf-8', errors='ignore')
        else:
            text = str(blob or '')
        cleaned = text.strip()
        return cleaned or None

    def write(self, slot: str, value: str) -> None:
        if not self.supported():
            raise ModelSyncError(
                'sync_credential_storage_unavailable',
                '当前系统不支持凭据管理器，请改用环境变量 NOVA_MODEL_SYNC_KEY / NOVA_MODEL_SYNC_WRITE_TOKEN 配置',
                http_status=500,
            )
        import pywintypes
        import win32cred
        target = self._targets[slot]
        try:
            win32cred.CredWrite(
                dict(
                    Type=win32cred.CRED_TYPE_GENERIC,
                    TargetName=target,
                    UserName=f'nova-model-sync-{slot}',
                    CredentialBlob=value,
                    Persist=win32cred.CRED_PERSIST_LOCAL_MACHINE,
                ),
                0,
            )
        except pywintypes.error:
            raise ModelSyncError(
                'sync_credential_storage_error',
                '写入 Windows 凭据管理器失败',
                http_status=500,
            ) from None

    def delete(self, slot: str) -> None:
        if not self.supported():
            return
        import pywintypes
        import win32cred
        target = self._targets[slot]
        try:
            win32cred.CredDelete(target, win32cred.CRED_TYPE_GENERIC, 0)
        except pywintypes.error as exc:
            if exc.winerror != 1168:
                raise ModelSyncError(
                    'sync_credential_storage_error',
                    '清除 Windows 凭据管理器中的密钥失败',
                    http_status=500,
                ) from None


def _default_auto_sync() -> dict[str, Any]:
    return {
        'enabled': False,
        'mode': 'auto',
        'last_attempt_day': None,
        'last_checked': None,
        'last_updated': None,
        'result': 'never',
        'message': '尚未检查',
    }


# ---------------------------------------------------------------------------
# Stateful NOVA ModelSyncService (per-home config, credentials, backup, auto-sync)
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class PreparedSyncFetch:
    """Network-completed cloud bundle ready for lock-protected CAS commit to disk."""

    status: str  # 'not_modified' | 'unchanged' | 'ready'
    storage_key: str
    version: int
    sha256_short: str | None
    message: str
    warnings: tuple[str, ...] = ()
    baseline_revision: str | None = None
    remote_files: dict[str, str] | None = None
    synced_entry: dict[str, Any] | None = None


@dataclass(slots=True)
class PreparedDailyAutoSync:
    """In-flight daily auto-sync handoff separating unlocked network I/O from short locked disk commit."""

    mode: str
    prepared_fetch: PreparedSyncFetch | None = None
    outcome: str = 'error'
    message: str = '自动同步未完成，请检查网络或同步配置'
    finalized: bool = False

    @property
    def needs_commit(self) -> bool:
        return self.prepared_fetch is not None and self.prepared_fetch.status == 'ready'


_LOCAL_CONFLICT_MESSAGE = '下载期间本机模型配置已被修改，已中止覆盖以保护本地改动；请刷新后重新对比同步'
_AUTO_CONFLICT_MESSAGE = '检测到本机模型配置在自动同步期间已修改，已跳过覆盖以保护本地改动；可在模型管理页对比差异后手动同步'


class ModelSyncService:
    """High-level NOVA model config cloud sync engine."""

    def __init__(
        self,
        home_dir: Path,
        config_dir: Path,
        *,
        secret_store: SyncSecretStore | None = None,
        http_client_factory: Callable[[float], httpx.Client] | None = None,
        now_fn: Callable[[], dt.datetime] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        self.home_dir = Path(home_dir)
        self.config_dir = Path(config_dir)
        self.state_path = self.home_dir / 'state' / 'model-sync.json'
        self.backup_root = self.home_dir / 'state' / 'model-sync-backups'
        self.secret_store = secret_store or SyncSecretStore(self.home_dir)
        self._transport = SyncHttpTransport(
            http_client_factory=http_client_factory,
            sleep_fn=sleep_fn,
        )
        self._now = now_fn or (lambda: dt.datetime.now().astimezone())
        self._sleep = sleep_fn or time.sleep
        self._lock = threading.RLock()
        self._auto_running = False

    # -- persisted non-secret state -----------------------------------------

    def _load_state_file(self) -> dict[str, Any]:
        with self._lock:
            if not self.state_path.is_file():
                return {'sync_url': '', 'auto_sync': _default_auto_sync(), 'buckets': {}}
            try:
                raw = json.loads(self.state_path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                return {'sync_url': '', 'auto_sync': _default_auto_sync(), 'buckets': {}}
            if not isinstance(raw, dict):
                return {'sync_url': '', 'auto_sync': _default_auto_sync(), 'buckets': {}}
            auto = _default_auto_sync()
            if isinstance(raw.get('auto_sync'), dict):
                for key in auto:
                    if key in raw['auto_sync']:
                        auto[key] = raw['auto_sync'][key]
                if auto.get('mode') not in ('auto', 'notify'):
                    auto['mode'] = 'auto'
            buckets = raw.get('buckets') if isinstance(raw.get('buckets'), dict) else {}
            return {
                'sync_url': str(raw.get('sync_url') or ''),
                'auto_sync': auto,
                'buckets': dict(buckets),
            }

    def _update_state_file(self, mutator: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
        with self._lock:
            data = self._load_state_file()
            mutator(data)
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_text(self.state_path, json.dumps(data, ensure_ascii=False, indent=2) + '\n')
            return data

    def _bucket_key(self, storage_key: str) -> str:
        return hashlib.sha256(storage_key.encode('ascii')).hexdigest()[:16]

    def _load_bucket(self, storage_key: str) -> dict[str, Any]:
        data = self._load_state_file()
        bucket = data['buckets'].get(self._bucket_key(storage_key))
        return dict(bucket) if isinstance(bucket, dict) else {}

    def _save_bucket(self, storage_key: str, entry: dict[str, Any]) -> None:
        bkey = self._bucket_key(storage_key)

        def _mut(doc: dict[str, Any]) -> None:
            doc.setdefault('buckets', {})[bkey] = entry

        self._update_state_file(_mut)

    def _record_remote_observation(self, storage_key: str, seen: dict[str, Any]) -> None:
        """Record observed remote metadata without altering the locally-synced baseline."""
        bkey = self._bucket_key(storage_key)

        def _mut(doc: dict[str, Any]) -> None:
            buckets = doc.setdefault('buckets', {})
            prev = dict(buckets.get(bkey)) if isinstance(buckets.get(bkey), dict) else {}
            prev['last_seen'] = seen
            prev['checked_at'] = seen.get('checked_at')
            buckets[bkey] = prev

        self._update_state_file(_mut)

    def _save_synced_bucket(self, storage_key: str, entry: dict[str, Any]) -> None:
        """Advance both the authoritative synced baseline and last_seen after apply/upload."""
        full = dict(entry)
        full['last_seen'] = {
            'etag': entry.get('etag'),
            'source_sha256': entry.get('source_sha256'),
            'version': entry.get('version'),
            'size': entry.get('size'),
            'ts': entry.get('ts'),
            'device': entry.get('device'),
            'client': entry.get('client'),
            'checked_at': entry.get('checked_at'),
        }
        self._save_bucket(storage_key, full)

    # -- resolution helpers -------------------------------------------------

    def resolve_url(self) -> tuple[str, str, bool]:
        """Return ``(saved_url, effective_url, env_override)``."""
        saved = self._load_state_file().get('sync_url', '')
        env_raw = os.environ.get(ENV_SYNC_URL, '').strip()
        if env_raw:
            try:
                return saved, normalize_sync_url(env_raw), True
            except ModelSyncError:
                return saved, '', True
        return saved, saved, False

    def resolve_read_key(self) -> tuple[str | None, str]:
        env_key = os.environ.get(ENV_SYNC_KEY, '').strip()
        if env_key:
            return env_key, 'env'
        stored = self.secret_store.read('read')
        if stored:
            return stored, self.secret_store.backend_source()
        return None, 'none'

    def resolve_write_token(self) -> tuple[str | None, str]:
        env_tok = os.environ.get(ENV_WRITE_TOKEN, '').strip()
        if env_tok:
            return env_tok, 'env'
        stored = self.secret_store.read('write')
        if stored:
            return stored, self.secret_store.backend_source()
        return None, 'none'

    def _require_url(self) -> str:
        _, eff, _ = self.resolve_url()
        if not eff:
            raise ModelSyncError(
                'sync_url_not_configured',
                '尚未配置同步服务域名：请在「设置 → 模型同步」中填写同步地址或导入接入码',
                http_status=400,
            )
        return eff

    def _require_read_key(self) -> str:
        key, _ = self.resolve_read_key()
        if not key:
            raise ModelSyncError(
                'sync_key_not_configured',
                '尚未配置只读同步密钥：请在「设置 → 模型同步」中填写同步密钥或导入接入码',
                http_status=400,
            )
        return key

    def _require_write_token(self) -> str:
        tok, _ = self.resolve_write_token()
        if not tok:
            raise ModelSyncError(
                'sync_write_key_not_configured',
                '当前设备为只读模式：未配置高级上传口令，禁止覆盖云端配置',
                http_status=403,
            )
        return tok

    # -- public config & key mutations --------------------------------------

    def get_config_view(self) -> dict[str, Any]:
        saved_url, effective_url, env_url_override = self.resolve_url()
        read_key, read_source = self.resolve_read_key()
        write_tok, write_source = self.resolve_write_token()
        state = self._load_state_file()
        auto = dict(state['auto_sync'])
        now = self._now()
        next_check = now.replace(hour=12, minute=0, second=0, microsecond=0)
        if now >= next_check:
            next_check += dt.timedelta(days=1)
        auto_view = {
            'enabled': bool(auto.get('enabled', False)),
            'mode': str(auto.get('mode') or 'auto'),
            'running': self._auto_running,
            'schedule': '每天 12:00（本机时间）',
            'next_check': next_check.isoformat() if auto.get('enabled') else None,
            'last_attempt_day': auto.get('last_attempt_day'),
            'last_checked': auto.get('last_checked'),
            'last_updated': auto.get('last_updated'),
            'result': str(auto.get('result') or 'never'),
            'message': str(auto.get('message') or '尚未检查'),
        }

        last_remote_meta = None
        if read_key:
            bucket = self._load_bucket(derive_storage_key(read_key))
            seen = bucket.get('last_seen') if isinstance(bucket.get('last_seen'), dict) else bucket
            if seen.get('version'):
                last_remote_meta = {
                    'version': int(seen.get('version', 0)),
                    'ts': seen.get('ts'),
                    'size': seen.get('size'),
                    'device': seen.get('device'),
                    'client': seen.get('client'),
                    'sha256_short': str(seen.get('source_sha256') or '')[:12] or None,
                    'etag': seen.get('etag'),
                }

        return {
            'sync_url': saved_url,
            'effective_url': effective_url,
            'env_url_override': env_url_override,
            'credential_storage_supported': self.secret_store.supported(),
            'key_configured': bool(read_key),
            'key_source': read_source,
            'key_preview': mask_secret(read_key),
            'write_key_configured': bool(write_tok),
            'write_key_source': write_source,
            'write_key_preview': mask_secret(write_tok),
            'can_upload': bool(effective_url and read_key and write_tok),
            'configured': bool(effective_url and read_key),
            'auto_sync': auto_view,
            'last_remote_meta': last_remote_meta,
        }

    def save_url(self, sync_url: str) -> dict[str, Any]:
        normalized = normalize_sync_url(sync_url)

        def _mut(doc: dict[str, Any]) -> None:
            doc['sync_url'] = normalized

        self._update_state_file(_mut)
        return self.get_config_view()

    def save_read_key(self, sync_key: str | None = None, *, clear: bool = False) -> dict[str, Any]:
        cleaned = '' if clear else (sync_key or '').strip()
        if not clear and not cleaned:
            raise ModelSyncError('invalid_sync_key', '请输入有效的只读同步密钥', http_status=400)
        _validate_secret_input(cleaned, code='invalid_sync_key', label='只读同步密钥')
        if clear:
            self.secret_store.delete('read')
        else:
            self.secret_store.write('read', cleaned)
        return self.get_config_view()

    def save_write_token(self, write_token: str | None = None, *, clear: bool = False) -> dict[str, Any]:
        cleaned = '' if clear else (write_token or '').strip()
        if not clear and not cleaned:
            raise ModelSyncError('invalid_write_token', '请输入有效的高级上传口令', http_status=400)
        _validate_secret_input(cleaned, code='invalid_write_token', label='高级上传口令')
        if clear:
            self.secret_store.delete('write')
        else:
            self.secret_store.write('write', cleaned)
        return self.get_config_view()

    def export_onboarding(self) -> str:
        url = self._require_url()
        key = self._require_read_key()
        return export_onboarding_code(url, key)

    def import_onboarding(self, code: str) -> dict[str, Any]:
        url, key = parse_onboarding_code(code)
        self.secret_store.write('read', key)

        def _mut(doc: dict[str, Any]) -> None:
            doc['sync_url'] = url

        self._update_state_file(_mut)
        return self.get_config_view()

    def configure_auto_sync(self, *, enabled: bool, mode: str | None = None) -> dict[str, Any]:
        if mode is not None and mode not in ('auto', 'notify'):
            raise ModelSyncError('invalid_auto_sync_mode', '自动同步模式仅支持 auto 或 notify', http_status=400)

        def _mut(doc: dict[str, Any]) -> None:
            auto = doc.setdefault('auto_sync', _default_auto_sync())
            auto['enabled'] = bool(enabled)
            if mode is not None:
                auto['mode'] = mode
            if not enabled:
                auto['message'] = '已关闭每日自动同步'
            elif auto.get('result') == 'never':
                auto['message'] = '每日自动同步已开启，将在本机 12:00 后自动检查'

        self._update_state_file(_mut)
        return self.get_config_view()

    # -- transport facade & connection diagnostic ---------------------------

    def fetch_remote_container(
        self,
        base_url: str,
        passphrase: str,
        *,
        if_none_match: str | None = None,
        timeout: float = 12.0,
    ) -> RemoteSnapshot:
        snap, observation = self._transport.fetch_container(
            base_url, passphrase, if_none_match=if_none_match, timeout=timeout,
        )
        if observation is not None:
            self._record_remote_observation(derive_storage_key(passphrase), observation)
        return snap

    def test_connection(self, *, timeout: float = 12.0) -> dict[str, Any]:
        base_url = self._require_url()
        steps: list[dict[str, Any]] = [{'id': 'url', 'label': '同步地址', 'ok': True, 'detail': base_url}]
        read_key, _ = self.resolve_read_key()
        write_tok, _ = self.resolve_write_token()

        if not read_key:
            try:
                latency_ms, origin, req_id = self._transport.probe_endpoint(base_url, timeout=timeout)
            except ModelSyncError as exc:
                steps.append({
                    'id': 'network', 'label': '连接与 TLS', 'ok': False,
                    'detail': exc.message, 'request_id': exc.request_id,
                })
                return {'ok': False, 'remote_exists': False, 'can_upload': False, 'steps': steps}
            detail = f'直连可达（{latency_ms} ms' + (f'，源站 {origin}' if origin else '') + '）'
            steps.append({'id': 'network', 'label': '连接与 TLS', 'ok': True, 'detail': detail, 'request_id': req_id})
            steps.append({'id': 'decrypt', 'label': '同步密钥校验', 'ok': False, 'detail': '尚未配置只读同步密钥'})
            steps.append({'id': 'permission', 'label': '设备权限', 'ok': True, 'detail': '未配置同步密钥'})
            return {
                'ok': False,
                'remote_exists': False,
                'can_upload': False,
                'latency_ms': latency_ms,
                'origin': origin,
                'request_id': req_id,
                'steps': steps,
            }

        try:
            snap = self.fetch_remote_container(base_url, read_key, timeout=timeout)
        except ModelSyncError as exc:
            if exc.code == 'sync_decrypt_failed':
                steps.append({'id': 'network', 'label': '连接与 TLS', 'ok': True, 'detail': '连接正常', 'request_id': exc.request_id})
                steps.append({'id': 'decrypt', 'label': '云端容器解密', 'ok': False, 'detail': exc.message, 'request_id': exc.request_id})
            else:
                steps.append({'id': 'network', 'label': '连接与 TLS', 'ok': False, 'detail': exc.message, 'request_id': exc.request_id})
            return {'ok': False, 'remote_exists': False, 'can_upload': bool(write_tok), 'steps': steps}

        net_detail = f'直连可达（{snap.latency_ms} ms' + (f'，源站 {snap.origin}' if snap.origin else '') + '）'
        steps.append({'id': 'network', 'label': '连接与 TLS', 'ok': True, 'detail': net_detail, 'request_id': snap.request_id})
        if snap.exists and snap.meta is not None:
            steps.append({
                'id': 'decrypt',
                'label': '云端容器与解密',
                'ok': True,
                'detail': f"校验通过（v{snap.meta.get('version')}，{snap.meta.get('size')} B）",
            })
        else:
            steps.append({
                'id': 'decrypt',
                'label': '云端容器与解密',
                'ok': True,
                'detail': '服务可达，当前 NOVA 云端槽位为空（404），可由主设备首次上传',
            })
        perm_detail = '读写权限（已配置高级上传口令）' if write_tok else '只读权限（仅可下载）'
        steps.append({'id': 'permission', 'label': '设备权限', 'ok': True, 'detail': perm_detail})
        return {
            'ok': True,
            'remote_exists': snap.exists,
            'remote_meta': _safe_remote_meta_view(snap.meta, snap.etag),
            'can_upload': bool(write_tok),
            'latency_ms': snap.latency_ms,
            'origin': snap.origin,
            'request_id': snap.request_id,
            'steps': steps,
        }

    # -- bidirectional status & structured diff -----------------------------

    def inspect_status(self, *, timeout: float = 12.0) -> dict[str, Any]:
        base_url = self._require_url()
        read_key = self._require_read_key()
        write_tok, _ = self.resolve_write_token()
        storage_key = derive_storage_key(read_key)
        cached = self._load_bucket(storage_key)

        try:
            local_files, _ = read_raw_bundle(self.config_dir)
            local_bytes = encode_bundle(local_files)
            local_sha = sha256_hex(local_bytes)
            local_exists = True
        except (OSError, ModelConfigError):
            local_files = None
            local_sha = None
            local_exists = False

        snap = self.fetch_remote_container(base_url, read_key, timeout=timeout)
        if not snap.exists:
            return {
                'state': 'remote_empty',
                'in_sync': False,
                'local_exists': local_exists,
                'local_sha256_short': local_sha[:12] if local_sha else None,
                'remote_exists': False,
                'remote_meta': None,
                'can_upload': bool(write_tok),
                'latency_ms': snap.latency_ms,
                'origin': snap.origin,
                'request_id': snap.request_id,
                'fetch_diff': None,
                'upload_diff': summarize_bundle_diff(None, local_files) if local_files else None,
                'vault_ref_warnings': find_vault_ref_warnings(local_files),
            }

        assert snap.meta is not None and snap.plain is not None
        remote_files = decode_bundle(snap.plain)
        remote_sha = str(snap.meta.get('source_sha256') or '')
        last_synced_sha = cached.get('source_sha256')

        if local_exists and local_sha == remote_sha:
            state = 'in_sync'
        elif not local_exists:
            state = 'local_missing'
        elif last_synced_sha and local_sha == last_synced_sha and remote_sha != last_synced_sha:
            state = 'remote_newer'
        elif last_synced_sha and remote_sha == last_synced_sha and local_sha != last_synced_sha:
            state = 'local_ahead'
        else:
            state = 'diverged'

        warnings = list(dict.fromkeys([
            *find_vault_ref_warnings(local_files),
            *find_vault_ref_warnings(remote_files),
        ]))
        return {
            'state': state,
            'in_sync': state == 'in_sync',
            'local_exists': local_exists,
            'local_sha256_short': local_sha[:12] if local_sha else None,
            'remote_exists': True,
            'remote_meta': _safe_remote_meta_view(snap.meta, snap.etag),
            'can_upload': bool(write_tok),
            'latency_ms': snap.latency_ms,
            'origin': snap.origin,
            'request_id': snap.request_id,
            'fetch_diff': summarize_bundle_diff(local_files, remote_files),
            'upload_diff': summarize_bundle_diff(remote_files, local_files) if local_files else None,
            'vault_ref_warnings': warnings,
        }

    # -- optimistic-locked upload with readback verification ----------------

    def upload(
        self,
        *,
        expected_etag: str | None = None,
        force: bool = False,
        timeout: float = 25.0,
        retries: int = 4,
    ) -> dict[str, Any]:
        base_url = self._require_url()
        read_key = self._require_read_key()
        write_tok = self._require_write_token()

        try:
            local_files, _ = read_raw_bundle(self.config_dir)
        except ModelConfigError as exc:
            raise ModelSyncError('sync_local_invalid', f'本地模型配置校验未通过，拒绝上传：{exc}', http_status=400) from None
        except OSError as exc:
            raise ModelSyncError('sync_local_missing', f'未能读取本地模型配置：{exc}', http_status=400) from None

        src_bytes = encode_bundle(local_files)
        source_sha = sha256_hex(src_bytes)
        storage_key = derive_storage_key(read_key)
        url = f"{base_url.rstrip('/')}/{storage_key}"
        get_headers = {
            'User-Agent': 'NOVA-model-sync/1.0',
            'Cache-Control': 'no-cache',
            'Accept': 'application/octet-stream',
        }

        with self._transport.open_client(timeout) as client:
            remote_version = 0
            rmeta: dict[str, Any] = {}
            current_etag: str | None = None

            cur_resp = self._transport.get_with_retry(client, url, headers=get_headers, phase='上传前读取云端版本')
            cur_bytes = None if cur_resp.status_code == 404 else cur_resp.content
            if cur_resp.status_code == 200:
                current_etag = _norm_etag(cur_resp.headers.get('ETag') or cur_resp.headers.get('etag')) or (
                    sha256_hex(cur_bytes) if cur_bytes else None
                )
            if cur_bytes:
                try:
                    rmeta, _ = parse_container(read_key, cur_bytes)
                    remote_version = int(rmeta.get('version', 0))
                except Exception as exc:
                    log.warning('existing NOVA sync container unreadable during upload (%s); overwriting as v1', type(exc).__name__)
                    rmeta = {}

            if expected_etag is not None and not force:
                want_base = _norm_etag(expected_etag)
                if current_etag is None or want_base != current_etag:
                    raise ModelSyncError(
                        'sync_conflict',
                        '云端配置在你确认之后已被其他设备更新，请重新对比差异后再决定是否覆盖',
                        http_status=409,
                    )

            if not force and remote_version and rmeta.get('source_sha256') == source_sha:
                if current_etag:
                    self._save_synced_bucket(
                        storage_key,
                        {
                            'etag': current_etag,
                            'source_sha256': source_sha,
                            'version': remote_version,
                            'size': rmeta.get('size'),
                            'ts': rmeta.get('ts'),
                            'device': rmeta.get('device'),
                            'client': rmeta.get('client'),
                            'checked_at': dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat().replace('+00:00', 'Z'),
                        },
                    )
                return {
                    'uploaded': False,
                    'pending_confirmation': False,
                    'version': remote_version,
                    'sha256_short': source_sha[:12],
                    'size': len(src_bytes),
                    'message': f'云端已是最新配置（v{remote_version}），无需重复上传。',
                    'vault_ref_warnings': find_vault_ref_warnings(local_files),
                }

            version = remote_version + 1
            container, meta = build_container(
                read_key,
                version,
                src_bytes,
                device=_device_label(),
                client='nova-desktop',
                base_sha256=rmeta.get('source_sha256') if rmeta else None,
            )
            if len(container) > MAX_CONTAINER:
                raise ModelSyncError(
                    'sync_container_too_large',
                    f'加密配置包超过上限（{len(container)} B > {MAX_CONTAINER} B）',
                    http_status=413,
                )

            confirmed, obs = self._transport.put_container_with_readback(
                client,
                url,
                container,
                write_token=write_tok,
                current_etag=current_etag,
                cur_status_code=cur_resp.status_code,
                force=force,
                get_headers=get_headers,
                retries=retries,
            )
            if not confirmed:
                return {
                    'uploaded': True,
                    'pending_confirmation': True,
                    'version': version,
                    'sha256_short': source_sha[:12],
                    'size': len(container),
                    'message': f'云端已接收 v{version}（状态：待确认），回读暂未匹配（{obs}）。请稍后点「对比云端」核对。',
                    'vault_ref_warnings': find_vault_ref_warnings(local_files),
                }

        self._save_synced_bucket(
            storage_key,
            {
                'etag': sha256_hex(container),
                'source_sha256': source_sha,
                'version': version,
                'size': meta.get('size'),
                'ts': meta.get('ts'),
                'device': meta.get('device'),
                'client': meta.get('client'),
                'checked_at': dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat().replace('+00:00', 'Z'),
            },
        )
        return {
            'uploaded': True,
            'pending_confirmation': False,
            'version': version,
            'sha256_short': source_sha[:12],
            'size': len(container),
            'message': f'配置已加密上传至云端（v{version}，{len(container)} B），其他设备可立即下载同步。',
            'vault_ref_warnings': find_vault_ref_warnings(local_files),
        }

    # -- two-phase conditional fetch: unlocked network prepare + CAS commit --

    def prepare_fetch(self, *, timeout: float = 12.0) -> PreparedSyncFetch:
        """Read local baseline and fetch/decrypt remote bundle WITHOUT holding any mutation lock."""
        base_url = self._require_url()
        read_key = self._require_read_key()
        storage_key = derive_storage_key(read_key)
        cached = self._load_bucket(storage_key)

        local_sha: str | None = None
        try:
            local_files, baseline_revision = read_raw_bundle(self.config_dir)
            local_sha = sha256_hex(encode_bundle(local_files))
        except (FileNotFoundError, ModelConfigError, UnicodeDecodeError):
            # Missing, partial, or syntactically/semantically corrupt local config:
            # still lock onto the exact raw on-disk fingerprint so CAS never degrades to None.
            try:
                _texts, baseline_revision = read_disk_snapshot(self.config_dir)
            except OSError as exc:
                raise ModelSyncError(
                    'sync_local_unreadable',
                    f'无法读取本机模型配置目录：{exc}；已中止同步以保护本地文件',
                    http_status=500,
                ) from None
        except OSError as exc:
            raise ModelSyncError(
                'sync_local_unreadable',
                f'无法读取本机模型配置目录：{exc}；已中止同步以保护本地文件',
                http_status=500,
            ) from None

        if_none_match = None
        if local_sha and cached.get('etag') and cached.get('source_sha256') == local_sha:
            if_none_match = str(cached['etag'])

        snap = self.fetch_remote_container(base_url, read_key, if_none_match=if_none_match, timeout=timeout)
        if not snap.exists:
            raise ModelSyncError(
                'sync_remote_not_found',
                '云端暂无 NOVA 模型配置（404），请先在主设备上传一次',
                http_status=404,
                request_id=snap.request_id,
            )
        if snap.not_modified:
            return PreparedSyncFetch(
                status='not_modified',
                storage_key=storage_key,
                version=int(cached.get('version', 0)),
                sha256_short=local_sha[:12] if local_sha else None,
                message='本机配置已是最新（304），无需下载。',
            )

        assert snap.meta is not None and snap.plain is not None
        remote_sha = str(snap.meta.get('source_sha256') or '')
        version = int(snap.meta.get('version', 0))
        remote_files = decode_bundle(snap.plain)
        warnings = tuple(find_vault_ref_warnings(remote_files))

        synced_entry = {
            'etag': snap.etag,
            'source_sha256': remote_sha,
            'version': version,
            'size': snap.meta.get('size'),
            'ts': snap.meta.get('ts'),
            'device': snap.meta.get('device'),
            'client': snap.meta.get('client'),
            'checked_at': dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat().replace('+00:00', 'Z'),
        }

        if local_sha and local_sha == remote_sha:
            return PreparedSyncFetch(
                status='unchanged',
                storage_key=storage_key,
                version=version,
                sha256_short=remote_sha[:12],
                message=f'本机配置已与云端 v{version} 完全一致。',
                warnings=warnings,
                baseline_revision=baseline_revision,
                synced_entry=synced_entry,
            )

        return PreparedSyncFetch(
            status='ready',
            storage_key=storage_key,
            version=version,
            sha256_short=remote_sha[:12],
            message=f'已从云端同步模型配置（v{version}），旧配置已自动备份。',
            warnings=warnings,
            baseline_revision=baseline_revision,
            remote_files=remote_files,
            synced_entry=synced_entry,
        )

    def commit_fetch(self, prepared: PreparedSyncFetch) -> dict[str, Any]:
        """Apply a prepared cloud bundle to disk under optimistic revision CAS protection."""
        if prepared.status == 'not_modified':
            return {
                'changed': False,
                'version': prepared.version,
                'sha256_short': prepared.sha256_short,
                'backup_path': None,
                'vault_ref_warnings': list(prepared.warnings),
                'message': prepared.message,
            }
        if prepared.status == 'unchanged':
            if prepared.synced_entry is not None:
                self._save_synced_bucket(prepared.storage_key, prepared.synced_entry)
            return {
                'changed': False,
                'version': prepared.version,
                'sha256_short': prepared.sha256_short,
                'backup_path': None,
                'vault_ref_warnings': list(prepared.warnings),
                'message': prepared.message,
            }

        assert prepared.remote_files is not None
        try:
            applied = apply_synced_bundle(
                self.config_dir,
                prepared.remote_files,
                backup_root=self.backup_root,
                version_tag=f'v{prepared.version}',
                expected_revision=prepared.baseline_revision,
            )
        except ModelConfigConflictError:
            raise ModelSyncError(
                'sync_local_conflict',
                _LOCAL_CONFLICT_MESSAGE,
                http_status=409,
                retryable=True,
            ) from None
        except ModelConfigError as exc:
            raise ModelSyncError('sync_bundle_invalid', str(exc), http_status=400) from None
        except OSError as exc:
            raise ModelSyncError(
                'sync_local_unreadable',
                f'写入前无法读取或更新本机模型配置目录：{exc}',
                http_status=500,
            ) from None

        if prepared.synced_entry is not None:
            self._save_synced_bucket(prepared.storage_key, prepared.synced_entry)

        changed = bool(applied.get('changed', True))
        return {
            'changed': changed,
            'version': prepared.version,
            'sha256_short': prepared.sha256_short,
            'backup_path': applied.get('backup_path'),
            'revision': applied['revision'],
            'vault_ref_warnings': list(prepared.warnings),
            'message': prepared.message if changed else f'本机配置已与云端 v{prepared.version} 完全一致。',
        }

    def fetch(self, *, timeout: float = 12.0) -> dict[str, Any]:
        """Convenience synchronous fetch = prepare_fetch() + CAS-protected commit_fetch()."""
        return self.commit_fetch(self.prepare_fetch(timeout=timeout))

    # -- daily auto-sync tick (once per local calendar day at/after 12:00) --

    def is_daily_auto_sync_due(self) -> bool:
        """Fast local check (no network I/O) for whether today's auto-sync window is due."""
        with self._lock:
            state = self._load_state_file()
            auto = state['auto_sync']
            now = self._now()
            day = now.date().isoformat()
            return not (
                self._auto_running
                or not auto.get('enabled')
                or now.hour < 12
                or auto.get('last_attempt_day') == day
            )

    def prepare_daily_auto_sync_if_due(self) -> PreparedDailyAutoSync | None:
        """Reserve today's daily attempt and run network check/download OUTSIDE any mutation lock."""
        with self._lock:
            state = self._load_state_file()
            auto = state['auto_sync']
            now = self._now()
            day = now.date().isoformat()
            if (
                self._auto_running
                or not auto.get('enabled')
                or now.hour < 12
                or auto.get('last_attempt_day') == day
            ):
                return None
            mode = str(auto.get('mode') or 'auto')

            # Reserve today's attempt BEFORE network I/O so restarts never hammer the server.
            def _reserve(doc: dict[str, Any]) -> None:
                a = doc.setdefault('auto_sync', _default_auto_sync())
                a['last_attempt_day'] = day
                a['last_checked'] = now.isoformat()

            self._update_state_file(_reserve)
            self._auto_running = True

        prep = PreparedDailyAutoSync(mode=mode)
        try:
            if mode == 'notify':
                st = self.inspect_status()
                if st.get('in_sync'):
                    prep.outcome, prep.message = 'unchanged', '云端与本机一致，无需下载'
                elif not st.get('remote_exists'):
                    prep.outcome, prep.message = 'unchanged', '云端尚无配置，请先在主设备上传'
                else:
                    ver = (st.get('remote_meta') or {}).get('version')
                    vtxt = f'（v{ver}）' if ver else ''
                    prep.outcome, prep.message = 'update_available', f'发现云端新模型配置{vtxt}，可在模型管理页对比差异后下载'
            else:
                prep.prepared_fetch = self.prepare_fetch()
        except ModelSyncError as exc:
            prep.outcome = 'error'
            prep.message = f'自动同步未完成：{exc.message}'
        except Exception:
            log.warning('daily NOVA model auto-sync failed', exc_info=True)
            prep.outcome = 'error'
            prep.message = '自动同步未完成，请检查本机配置与同步设置'
        return prep

    def commit_daily_auto_sync(self, prep: PreparedDailyAutoSync) -> dict[str, Any]:
        """Finalize a prepared daily auto-sync, applying to disk with CAS protection when needed."""
        changed = False
        applied_revision: str | None = None
        outcome = prep.outcome
        message = prep.message
        try:
            if prep.prepared_fetch is not None:
                # Re-check current auto-sync policy under lock right before committing to disk
                # so disabling auto-sync or switching to notify mode mid-download never overwrites local config.
                with self._lock:
                    current_auto = self._load_state_file().get('auto_sync') or {}
                    still_enabled = bool(current_auto.get('enabled'))
                    current_mode = str(current_auto.get('mode') or 'auto')
                if not still_enabled:
                    outcome = 'unchanged'
                    message = '每日自动同步已在下载期间关闭，已跳过覆盖本机配置'
                elif current_mode == 'notify':
                    if prep.prepared_fetch.status == 'ready':
                        ver = prep.prepared_fetch.version
                        vtxt = f'（v{ver}）' if ver else ''
                        outcome = 'update_available'
                        message = f'发现云端新模型配置{vtxt}，可在模型管理页对比差异后下载'
                    else:
                        outcome = 'unchanged'
                        message = '云端与本机一致，无需下载'
                else:
                    res = self.commit_fetch(prep.prepared_fetch)
                    changed = bool(res.get('changed'))
                    if changed:
                        applied_revision = res.get('revision')
                        outcome, message = 'updated', f"已自动从云端更新模型配置（v{res.get('version')}）"
                    else:
                        outcome, message = 'unchanged', '云端与本机一致，无需下载'
        except ModelSyncError as exc:
            if exc.code == 'sync_local_conflict':
                # Never silently overwrite concurrent local edits; notify user instead.
                outcome = 'update_available'
                message = _AUTO_CONFLICT_MESSAGE
            else:
                outcome = 'error'
                message = f'自动同步未完成：{exc.message}'
        except Exception:
            log.warning('daily NOVA model auto-sync commit failed', exc_info=True)
            outcome = 'error'
            message = '自动同步未完成，请检查本机配置与同步设置'
        finally:
            self._finalize_auto_sync_run(prep, outcome, message)

        return {'outcome': outcome, 'changed': changed, 'revision': applied_revision, 'message': message}

    def abort_daily_auto_sync(self, prep: PreparedDailyAutoSync, message: str = '自动同步已取消') -> None:
        """Ensure `_auto_running` is released if caller is cancelled between prepare and commit."""
        if prep.finalized:
            return
        self._finalize_auto_sync_run(prep, 'error', message)

    def _finalize_auto_sync_run(self, prep: PreparedDailyAutoSync, outcome: str, message: str) -> None:
        if prep.finalized:
            return
        prep.finalized = True
        finished_at = self._now().isoformat()

        def _commit(doc: dict[str, Any]) -> None:
            a = doc.setdefault('auto_sync', _default_auto_sync())
            a['result'] = outcome
            a['message'] = message
            if outcome == 'updated':
                a['last_updated'] = finished_at

        with self._lock:
            self._auto_running = False
            self._update_state_file(_commit)

    def run_daily_auto_sync_if_due(self) -> dict[str, Any] | None:
        """Execute at most one automatic check/fetch per local calendar day when enabled."""
        prep = self.prepare_daily_auto_sync_if_due()
        if prep is None:
            return None
        return self.commit_daily_auto_sync(prep)

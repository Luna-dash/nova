"""Pure crypto, bundle encoding, onboarding code, and masked diff helpers for NVMS1 model sync."""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import ipaddress
import json
import secrets
import socket
import struct
from typing import Any
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
import tomlkit

from nova.credential_vault import is_credential_ref
from nova.model.settings import _FILES

# Dedicated NOVA cryptographic domain — never collides with GA-Hub's GA-mykey-sync/v1 / GAMK2.
HKDF_SALT = b'NOVA-model-sync/v1'
INFO_KEYNAME = b'manifest-path'
INFO_META_KEY = b'manifest-key'
INFO_DATA_KEY = b'blob-key'

MAGIC = b'NVMS1'
ONBOARDING_PREFIX = 'nvms1:'
BUNDLE_FORMAT = 'nova-model-config-bundle'
MAX_CONTAINER = 1_000_000
_MAX_SECRET_LEN = 512


class ModelSyncError(Exception):
    """Structured error raised during NOVA model config sync operations."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        http_status: int = 500,
        retryable: bool = False,
        request_id: str | None = None,
        remote_code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.retryable = retryable
        self.request_id = request_id
        self.remote_code = remote_code

    def to_details(self) -> dict[str, Any]:
        details: dict[str, Any] = {'sync_error': self.code}
        if self.request_id:
            details['request_id'] = self.request_id
        if self.remote_code:
            details['remote_code'] = self.remote_code
        return details


# ---------------------------------------------------------------------------
# HKDF-SHA256 & NVMS1 AES-256-GCM container protocol
# ---------------------------------------------------------------------------

def _hkdf(passphrase: str, info: bytes, length: int) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(),
        length=length,
        salt=HKDF_SALT,
        info=info,
    ).derive(passphrase.encode('utf-8'))


def derive_storage_key(passphrase: str) -> str:
    return _hkdf(passphrase, INFO_KEYNAME, 16).hex()


def derive_meta_key(passphrase: str) -> bytes:
    return _hkdf(passphrase, INFO_META_KEY, 32)


def derive_data_key(passphrase: str) -> bytes:
    return _hkdf(passphrase, INFO_DATA_KEY, 32)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def mask_secret(value: str | None) -> str:
    if not value:
        return ''
    text = value.strip()
    if len(text) <= 8:
        return '*' * len(text)
    return f'{text[:4]}***{text[-4:]}'


def encrypt_block(key: bytes, plaintext: bytes, aad: bytes = b'') -> bytes:
    nonce = secrets.token_bytes(12)
    ct = AESGCM(key).encrypt(nonce, plaintext, aad or None)
    return MAGIC + nonce + ct


def decrypt_block(key: bytes, blob: bytes, aad: bytes = b'') -> bytes:
    if not blob.startswith(MAGIC):
        raise ValueError('容器 magic mismatch（同步密钥不匹配或目标槽位非 NOVA 模型同步数据）')
    if len(blob) < len(MAGIC) + 12 + 16:
        raise ValueError('容器长度不完整')
    nonce = blob[len(MAGIC):len(MAGIC) + 12]
    ct = blob[len(MAGIC) + 12:]
    try:
        return AESGCM(key).decrypt(nonce, ct, aad or None)
    except Exception as exc:
        raise ValueError('容器解密校验失败（同步密钥不匹配或数据损坏）') from exc


def build_container(
    passphrase: str,
    version: int,
    data: bytes,
    *,
    device: str | None = None,
    client: str = 'nova-desktop',
    base_sha256: str | None = None,
) -> tuple[bytes, dict[str, Any]]:
    meta: dict[str, Any] = {
        'v': 1,
        'format': BUNDLE_FORMAT,
        'version': version,
        'ts': dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat().replace('+00:00', 'Z'),
        'source_sha256': sha256_hex(data),
        'size': len(data),
        'alg': 'AES-256-GCM/HKDF-SHA256',
    }
    if device:
        meta['device'] = device
    if client:
        meta['client'] = client
    if base_sha256:
        meta['base_sha256'] = base_sha256
    meta_ct = encrypt_block(
        derive_meta_key(passphrase),
        json.dumps(meta, ensure_ascii=False, separators=(',', ':')).encode('utf-8'),
        aad=b'meta',
    )
    data_ct = encrypt_block(
        derive_data_key(passphrase),
        data,
        aad=f'data/v{version}'.encode('utf-8'),
    )
    container = MAGIC + struct.pack('>I', len(meta_ct)) + meta_ct + data_ct
    return container, meta


def parse_container(passphrase: str, container: bytes) -> tuple[dict[str, Any], bytes]:
    if not container.startswith(MAGIC):
        raise ValueError('容器 magic mismatch（同步密钥不匹配或云端数据非 NVMS1 格式）')
    off = len(MAGIC)
    if len(container) < off + 4:
        raise ValueError('容器元数据头损坏')
    (meta_len,) = struct.unpack('>I', container[off:off + 4])
    off += 4
    if meta_len < len(MAGIC) + 12 + 16 or off + meta_len > len(container):
        raise ValueError('容器元数据长度非法')
    meta_ct = container[off:off + meta_len]
    data_ct = container[off + meta_len:]
    meta = json.loads(decrypt_block(derive_meta_key(passphrase), meta_ct, aad=b'meta').decode('utf-8'))
    version = int(meta['version'])
    data = decrypt_block(derive_data_key(passphrase), data_ct, aad=f'data/v{version}'.encode('utf-8'))
    return meta, data


# ---------------------------------------------------------------------------
# Bundle encoding, validation & safe masked structured diff
# ---------------------------------------------------------------------------

def encode_bundle(files: dict[str, str]) -> bytes:
    canonical = {
        'v': 1,
        'format': BUNDLE_FORMAT,
        'files': {name: str(files[name]) for name in _FILES},
    }
    return json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')


def decode_bundle(data: bytes) -> dict[str, str]:
    try:
        parsed = json.loads(data.decode('utf-8'))
    except Exception as exc:
        raise ModelSyncError('sync_bundle_invalid', f'云端配置包不是有效 JSON：{exc}', http_status=400) from None
    if not isinstance(parsed, dict) or parsed.get('v') != 1 or parsed.get('format') != BUNDLE_FORMAT:
        raise ModelSyncError('sync_bundle_invalid', '云端配置包格式或版本不受支持', http_status=400)
    files = parsed.get('files')
    if not isinstance(files, dict) or set(files.keys()) != set(_FILES):
        raise ModelSyncError('sync_bundle_invalid', '云端配置包缺少必需的 TOML 文件', http_status=400)
    out: dict[str, str] = {}
    for name in _FILES:
        val = files.get(name)
        if not isinstance(val, str):
            raise ModelSyncError('sync_bundle_invalid', f'云端配置包中的 {name} 内容无效', http_status=400)
        out[name] = val
    return out


def _safe_parse_toml(text: str) -> dict[str, Any]:
    if not text or not text.strip():
        return {}
    try:
        return tomlkit.parse(text).unwrap()
    except Exception:
        return {}


def find_vault_ref_warnings(files: dict[str, str] | None) -> list[str]:
    if not files:
        return []
    ch_doc = _safe_parse_toml(files.get('channels.toml', ''))
    channels = ch_doc.get('channels') if isinstance(ch_doc.get('channels'), dict) else {}
    warnings: list[str] = []
    for cid, entry in channels.items():
        if isinstance(entry, dict) and is_credential_ref(entry.get('api_key')):
            warnings.append(f'渠道「{cid}」使用本地保险库引用（{entry["api_key"]}），目标设备需具备对应凭证卡片')
    return warnings


def summarize_bundle_diff(
    base_files: dict[str, str] | None,
    target_files: dict[str, str] | None,
) -> dict[str, Any]:
    """Compute a safe, masked structured diff of ``base_files -> target_files`` (never leaks API keys)."""
    base_ch_doc = _safe_parse_toml((base_files or {}).get('channels.toml', ''))
    target_ch_doc = _safe_parse_toml((target_files or {}).get('channels.toml', ''))
    base_m_doc = _safe_parse_toml((base_files or {}).get('models.toml', ''))
    target_m_doc = _safe_parse_toml((target_files or {}).get('models.toml', ''))
    base_s_doc = _safe_parse_toml((base_files or {}).get('settings.toml', ''))
    target_s_doc = _safe_parse_toml((target_files or {}).get('settings.toml', ''))

    base_channels = base_ch_doc.get('channels') if isinstance(base_ch_doc.get('channels'), dict) else {}
    target_channels = target_ch_doc.get('channels') if isinstance(target_ch_doc.get('channels'), dict) else {}

    channels_added: list[dict[str, Any]] = []
    channels_removed: list[dict[str, Any]] = []
    channels_modified: list[dict[str, Any]] = []

    for cid, entry in target_channels.items():
        if not isinstance(entry, dict):
            continue
        if cid not in base_channels:
            channels_added.append({'id': cid, 'detail': str(entry.get('base_url') or '')})
            continue
        b_entry = base_channels[cid] if isinstance(base_channels[cid], dict) else {}
        all_keys = sorted(set(b_entry.keys()) | set(entry.keys()))
        changed = [k for k in all_keys if b_entry.get(k) != entry.get(k)]
        if changed:
            channels_modified.append({'id': cid, 'changed_fields': changed})
    for cid, entry in base_channels.items():
        if cid not in target_channels and isinstance(entry, dict):
            channels_removed.append({'id': cid, 'detail': str(entry.get('base_url') or '')})

    base_models = base_m_doc.get('models') if isinstance(base_m_doc.get('models'), dict) else {}
    target_models = target_m_doc.get('models') if isinstance(target_m_doc.get('models'), dict) else {}

    models_added: list[dict[str, Any]] = []
    models_removed: list[dict[str, Any]] = []
    models_modified: list[dict[str, Any]] = []
    unchanged_models = 0

    for pid, entry in target_models.items():
        if not isinstance(entry, dict):
            continue
        meta_item = {
            'id': pid,
            'channel': str(entry.get('channel') or ''),
            'model_id': str(entry.get('model_id') or ''),
        }
        if pid not in base_models:
            models_added.append(meta_item)
            continue
        b_entry = base_models[pid] if isinstance(base_models[pid], dict) else {}
        all_keys = sorted(set(b_entry.keys()) | set(entry.keys()))
        changed = [k for k in all_keys if b_entry.get(k) != entry.get(k)]
        if changed:
            models_modified.append({**meta_item, 'changed_fields': changed})
        else:
            unchanged_models += 1
    for pid, entry in base_models.items():
        if pid not in target_models and isinstance(entry, dict):
            models_removed.append({
                'id': pid,
                'channel': str(entry.get('channel') or ''),
                'model_id': str(entry.get('model_id') or ''),
            })

    common_base_order = [pid for pid in base_models if pid in target_models]
    common_target_order = [pid for pid in target_models if pid in base_models]
    common_ch_base = [cid for cid in base_channels if cid in target_channels]
    common_ch_target = [cid for cid in target_channels if cid in base_channels]
    order_changed = (common_base_order != common_target_order) or (common_ch_base != common_ch_target)

    routing_changed: list[str] = []
    if base_s_doc.get('selection') != target_s_doc.get('selection'):
        routing_changed.append('默认用途分配 (selection)')
    if base_s_doc.get('fallback') != target_s_doc.get('fallback'):
        routing_changed.append('故障备用链 (fallback)')
    if base_s_doc.get('session_models') != target_s_doc.get('session_models'):
        routing_changed.append('会话常用池 (session_models)')
    if base_s_doc.get('compaction') != target_s_doc.get('compaction'):
        routing_changed.append('上下文整理参数 (compaction)')
    if base_m_doc.get('defaults') != target_m_doc.get('defaults') or base_m_doc.get('tags') != target_m_doc.get('tags'):
        routing_changed.append('模型全局默认值 / 标签')
    exec_keys = {
        k for k in (set(base_s_doc.keys()) | set(target_s_doc.keys()))
        if k not in {'selection', 'fallback', 'session_models', 'compaction'}
    }
    if any(base_s_doc.get(k) != target_s_doc.get(k) for k in exec_keys):
        routing_changed.append('执行与上下文参数 (settings.toml)')

    return {
        'channels_added': channels_added,
        'channels_removed': channels_removed,
        'channels_modified': channels_modified,
        'models_added': models_added,
        'models_removed': models_removed,
        'models_modified': models_modified,
        'unchanged_models': unchanged_models,
        'order_changed': order_changed,
        'routing_changed': routing_changed,
    }


# ---------------------------------------------------------------------------
# URL & Secret validation + Onboarding code (nvms1:...)
# ---------------------------------------------------------------------------

def _is_loopback_host(host: str | None) -> bool:
    if not host:
        return False
    low = host.strip().lower().strip('[]')
    if low in ('localhost', '::1') or low.endswith('.localhost'):
        return True
    try:
        return ipaddress.ip_address(low).is_loopback
    except ValueError:
        return False


def normalize_sync_url(raw: str) -> str:
    cleaned = (raw or '').strip()
    if not cleaned:
        return ''
    if any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        raise ModelSyncError('invalid_sync_url', '同步服务域名不能包含空白或控制字符', http_status=400)
    if '://' not in cleaned:
        cleaned = f'https://{cleaned}'
    parts = urlsplit(cleaned)
    if parts.scheme not in ('https', 'http') or not parts.netloc:
        raise ModelSyncError('invalid_sync_url', '同步服务地址格式无效，请输入有效域名或 https:// 地址', http_status=400)
    if parts.scheme == 'http' and not _is_loopback_host(parts.hostname):
        raise ModelSyncError(
            'invalid_sync_url',
            '同步服务地址必须使用 https://（仅本机回环地址允许 http://）',
            http_status=400,
        )
    if parts.username or parts.password:
        raise ModelSyncError('invalid_sync_url', '同步服务地址不应包含用户名或密码', http_status=400)
    if parts.query or parts.fragment:
        raise ModelSyncError('invalid_sync_url', '同步服务地址不应包含查询参数或片段', http_status=400)
    path = parts.path.rstrip('/')
    return f'{parts.scheme}://{parts.netloc}{path}'


def _validate_secret_input(cleaned: str, *, code: str, label: str) -> None:
    if cleaned and any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        raise ModelSyncError(code, f'{label}不能包含空白或控制字符', http_status=400)
    if len(cleaned) > _MAX_SECRET_LEN:
        raise ModelSyncError(code, f'{label}长度超过上限（{_MAX_SECRET_LEN} 字符）', http_status=400)


def export_onboarding_code(sync_url: str, read_key: str) -> str:
    """Encode sync URL + read-only key into a single onboarding code (never includes write token)."""
    url = normalize_sync_url(sync_url)
    if not url:
        raise ModelSyncError('sync_url_not_configured', '请先填写并保存同步服务域名，再导出接入码', http_status=400)
    key = (read_key or '').strip()
    if not key:
        raise ModelSyncError('sync_key_not_configured', '请先配置只读同步密钥，再导出接入码', http_status=400)
    payload = json.dumps({'v': 1, 'url': url, 'key': key}, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    encoded = base64.urlsafe_b64encode(payload).decode('ascii').rstrip('=')
    return f'{ONBOARDING_PREFIX}{encoded}'


def parse_onboarding_code(raw: str) -> tuple[str, str]:
    text = (raw or '').strip()
    if not text.startswith(ONBOARDING_PREFIX):
        raise ModelSyncError('invalid_onboarding_code', f'接入码格式无效（应以 {ONBOARDING_PREFIX} 开头）', http_status=400)
    body = text[len(ONBOARDING_PREFIX):].strip()
    if not body:
        raise ModelSyncError('invalid_onboarding_code', '接入码内容为空', http_status=400)
    padded = body + '=' * (-len(body) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode(padded.encode('ascii')).decode('utf-8'))
    except Exception:
        raise ModelSyncError('invalid_onboarding_code', '接入码无法解析，请确认复制完整', http_status=400) from None
    if not isinstance(data, dict) or data.get('v') != 1:
        raise ModelSyncError('invalid_onboarding_code', '接入码版本不受支持', http_status=400)
    raw_url = data.get('url')
    raw_key = data.get('key')
    if not isinstance(raw_url, str) or not raw_url.strip() or not isinstance(raw_key, str) or not raw_key.strip():
        raise ModelSyncError('invalid_onboarding_code', '接入码缺少同步域名或只读密钥', http_status=400)
    url = normalize_sync_url(raw_url)
    key = raw_key.strip()
    _validate_secret_input(key, code='invalid_onboarding_code', label='接入码中的密钥')
    return url, key


def _device_label() -> str:
    try:
        host = socket.gethostname().strip()
        return host[:64] if host else 'desktop'
    except OSError:
        return 'desktop'


def _safe_remote_meta_view(meta: dict[str, Any] | None, etag: str | None) -> dict[str, Any] | None:
    if not meta:
        return None
    sha = str(meta.get('source_sha256') or '')
    return {
        'version': int(meta.get('version', 0)),
        'ts': meta.get('ts'),
        'size': meta.get('size'),
        'device': meta.get('device'),
        'client': meta.get('client'),
        'sha256_short': sha[:12] if sha else None,
        'etag': etag,
    }

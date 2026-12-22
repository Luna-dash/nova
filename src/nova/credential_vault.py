"""Desktop-owned encrypted credentials. No public operation returns secret values.

This is an API boundary, not an OS sandbox against same-user arbitrary code.
"""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit
from uuid import uuid4
import weakref

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

MAGIC = b'NOVA-VAULT-1\n'
NAME = re.compile(r'[a-z][a-z0-9_-]{0,63}\Z')
CREDENTIAL_REF = re.compile(r'credential://([a-z][a-z0-9_-]{0,63})/([a-z][a-z0-9_-]{0,63})\Z')
HEADER = re.compile(r'[A-Za-z][A-Za-z0-9-]{0,63}\Z')
ENV_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]{0,63}\Z')
PRESETS = ('api_key', 'access_token', 'username', 'password', 'client_id', 'client_secret')
MAX_BYTES = 4 * 1024 * 1024
MAX_FIELD_HISTORY = 5
MAX_AUDIT_ENTRIES = 1000
MAX_AUDIT_BYTES = 512 * 1024
DEFAULT_IDLE_SECONDS = 900
MIN_IDLE_SECONDS = 60
MAX_IDLE_SECONDS = 86400
_ACTIVE_LOCK = threading.Lock()
_ACTIVE_VAULTS: dict[str, weakref.ref[CredentialVault]] = {}
RESERVED_ENV = frozenset({
    'PATH', 'HOME', 'USERPROFILE', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP',
    'COMSPEC', 'PATHEXT', 'LANG', 'LC_ALL', 'ENV', 'BASH_ENV', 'ZDOTDIR',
    'SHELLOPTS', 'BASHOPTS', 'IFS', 'CDPATH', 'NODE_OPTIONS', 'RUSTC_WRAPPER',
    'LOCALAPPDATA', 'APPDATA', 'PROGRAMDATA',
})
RESERVED_ENV_PREFIXES = ('PYTHON', 'LD_', 'DYLD_', 'NOVA_', 'PSMODULE', 'DOTNET_')


class VaultError(ValueError):
    """Safe fixed-message error; never interpolate secrets or transport errors."""

    def __init__(self, message, *, code='vault_error'):
        super().__init__(message)
        self.code = code


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _vault_registry_key(path: Path) -> str:
    resolved = str(Path(path).resolve())
    return resolved.casefold() if sys.platform == 'win32' else resolved


def is_credential_ref(value) -> bool:
    return isinstance(value, str) and value.startswith('credential://')


def parse_credential_ref(reference) -> tuple[str, str] | None:
    if not isinstance(reference, str):
        return None
    match = CREDENTIAL_REF.fullmatch(reference)
    return match.groups() if match else None


def active_vault_for(path: Path) -> CredentialVault | None:
    key = _vault_registry_key(path)
    with _ACTIVE_LOCK:
        ref = _ACTIVE_VAULTS.get(key)
        return ref() if ref is not None else None


def resolve_vault_for_config(config_file: Path, *, vault=None) -> CredentialVault:
    if vault is not None:
        return vault
    cfg_dir = Path(config_file).expanduser().resolve().parent
    candidates = []
    if cfg_dir.name == 'config':
        candidates.append(cfg_dir.parent / 'state' / 'credentials.vault')
    candidates.append(cfg_dir / 'credentials.vault')
    # Prefer an already-active (e.g. Desktop-unlocked) vault instance for the matching path.
    for candidate in candidates:
        active = active_vault_for(candidate)
        if active is not None:
            return active
    for candidate in candidates:
        if candidate.is_file():
            loaded = CredentialVault(candidate)
            loaded.auto_unlock()
            return loaded
    raise VaultError('Credential vault is not initialized; create and unlock it in Desktop Credentials',
                     code='vault_unavailable')


def _sanitize_audit_text(value, *, max_len=80) -> str:
    text = str(value or '').replace('\r', ' ').replace('\n', ' ').replace('\t', ' ').strip()
    return text[:max_len]


def _valid_env_name(name):
    if not isinstance(name, str) or not ENV_NAME.fullmatch(name):
        return False
    upper = name.upper()
    return upper not in RESERVED_ENV and not upper.startswith(RESERVED_ENV_PREFIXES)


def _validate_idle_seconds(value):
    if type(value) is not int or (value != 0 and not MIN_IDLE_SECONDS <= value <= MAX_IDLE_SECONDS):
        raise VaultError('Auto-lock timeout must be 0 (never) or between 60 and 86400 seconds',
                         code='invalid_settings')
    return value


def service_url(value):
    if not isinstance(value, str) or len(value) > 2048 or any(c.isspace() for c in value):
        raise VaultError('Invalid HTTPS endpoint', code='invalid_endpoint')
    try:
        url = urlsplit(value)
        if (url.scheme != 'https' or not url.hostname or url.username is not None
                or url.password is not None or url.fragment or url.query or url.port not in (None, 443)
                or '\\' in value):
            raise ValueError
        url.hostname.encode('ascii')
    except (ValueError, UnicodeError):
        raise VaultError('Use an HTTPS endpoint without credentials, query, fragment or custom port',
                         code='invalid_endpoint') from None
    return value


def website_url(value):
    """Metadata only: never authorizes a request or supplies its destination."""
    if not isinstance(value, str) or len(value) > 2048 or any(c.isspace() for c in value):
        raise VaultError('Invalid website URL', code='invalid_website')
    try:
        url = urlsplit(value)
        if (url.scheme not in ('http', 'https') or not url.hostname or url.username is not None
                or url.password is not None or url.query or url.fragment or '\\' in value):
            raise ValueError
        url.hostname.encode('ascii')
        _ = url.port
    except (ValueError, UnicodeError):
        raise VaultError('Use a website URL without credentials, query or fragment',
                         code='invalid_website') from None
    return value


def _derive(password, salt):
    if not isinstance(password, str) or not 12 <= len(password) <= 1024:
        raise VaultError('Master password must contain 12–1024 characters', code='invalid_password')
    return Scrypt(salt=salt, length=32, n=2**15, r=8, p=1).derive(password.encode('utf-8'))


class WindowsVaultKeyStore:
    """Optional per-user Windows Credential Manager storage for the derived vault key."""

    def __init__(self, vault_path: Path):
        key = hashlib.sha256(str(Path(vault_path).resolve()).casefold().encode('utf-8')).hexdigest()[:32]
        self.target = 'Nova Credential Vault/' + key

    def supported(self) -> bool:
        if sys.platform != 'win32':
            return False
        try:
            import win32cred  # noqa: F401
            return True
        except ImportError:
            return False

    def read(self):
        if not self.supported():
            return None
        import pywintypes
        import win32cred
        try:
            row = win32cred.CredRead(self.target, win32cred.CRED_TYPE_GENERIC, 0)
        except pywintypes.error as exc:
            if exc.winerror == 1168:
                return None
            return None
        try:
            payload = json.loads(row['CredentialBlob'].decode('utf-16-le'))
            if payload.get('v') != 1:
                return None
            salt = base64.b64decode(payload['salt'])
            key = base64.b64decode(payload['key'])
            if len(salt) != 16 or len(key) != 32:
                return None
            return salt, key
        except Exception:
            return None

    def has_entry(self) -> bool:
        return self.read() is not None

    def save(self, salt: bytes, key: bytes):
        if not self.supported():
            raise VaultError('Local remembered unlock is unavailable on this platform',
                             code='remember_unavailable')
        import pywintypes
        import win32cred
        blob = json.dumps({
            'v': 1,
            'salt': base64.b64encode(salt).decode('ascii'),
            'key': base64.b64encode(key).decode('ascii'),
        })
        try:
            win32cred.CredWrite(dict(
                Type=win32cred.CRED_TYPE_GENERIC,
                TargetName=self.target,
                UserName='nova-vault',
                CredentialBlob=blob,
                Persist=win32cred.CRED_PERSIST_LOCAL_MACHINE,
            ), 0)
        except pywintypes.error:
            raise VaultError('Cannot save remembered unlock key to Windows Credential Manager',
                             code='remember_unavailable') from None

    def delete(self):
        if not self.supported():
            return
        import pywintypes
        import win32cred
        try:
            win32cred.CredDelete(self.target, win32cred.CRED_TYPE_GENERIC, 0)
        except pywintypes.error as exc:
            if exc.winerror != 1168:
                raise VaultError('Cannot clear remembered unlock key', code='remember_unavailable') from None


class CredentialVault:
    def __init__(self, path: Path, *, idle_seconds=None, key_store=None):
        self.path = Path(path)
        self._settings_path = self.path.with_suffix('.settings.json')
        self._audit_path = self.path.with_suffix('.audit.jsonl')
        self._key_store = WindowsVaultKeyStore(self.path) if key_store is None else key_store
        if idle_seconds is None:
            self.idle_seconds = self._load_settings().get('idle_seconds', DEFAULT_IDLE_SECONDS)
        else:
            self.idle_seconds = _validate_idle_seconds(idle_seconds)
        self._key = None
        self._salt = None
        self._digest = None
        self._deadline = 0.0
        self._timer = None
        self._manually_locked = False
        self._mutex = threading.RLock()
        self._audit_lock = threading.Lock()
        self._register_active(prefer_unlocked=True)

    def _register_active(self, *, prefer_unlocked=False):
        key = _vault_registry_key(self.path)
        with _ACTIVE_LOCK:
            if prefer_unlocked:
                existing_ref = _ACTIVE_VAULTS.get(key)
                existing = existing_ref() if existing_ref is not None else None
                if existing is not None and existing is not self and existing._key is not None:
                    return
            _ACTIVE_VAULTS[key] = weakref.ref(self)

    def record_audit(self, action: str, *, outcome: str = 'ok', service: str = '', references=(),
                     actor: str = 'vault', session_id: str = '', run_id: str = '',
                     call_id: str = '', detail: str = '') -> None:
        """Append non-secret metadata to the local audit log. Never record secret values."""
        clean_refs = []
        for ref in (references or ()):
            text = _sanitize_audit_text(ref, max_len=140)
            if text.startswith('credential://'):
                clean_refs.append(text)
            if len(clean_refs) >= 32:
                break
        entry = {
            'ts': _utc_now(),
            'action': _sanitize_audit_text(action, max_len=48),
            'outcome': outcome if outcome in ('ok', 'denied', 'error') else 'error',
            'actor': _sanitize_audit_text(actor, max_len=48),
            'service': _sanitize_audit_text(service, max_len=64),
            'references': clean_refs,
            'session_id': _sanitize_audit_text(session_id, max_len=64),
            'run_id': _sanitize_audit_text(run_id, max_len=64),
            'call_id': _sanitize_audit_text(call_id, max_len=64),
            'detail': _sanitize_audit_text(detail, max_len=80),
        }
        line = json.dumps(entry, ensure_ascii=False, separators=(',', ':')) + '\n'
        with self._audit_lock:
            try:
                self._audit_path.parent.mkdir(parents=True, exist_ok=True)
                with self._audit_path.open('a', encoding='utf-8') as stream:
                    stream.write(line)
                if self._audit_path.stat().st_size > MAX_AUDIT_BYTES:
                    self._trim_audit_locked()
            except OSError:
                pass

    def _trim_audit_locked(self) -> None:
        try:
            lines = self._audit_path.read_text(encoding='utf-8', errors='replace').splitlines()
            keep = lines[-(MAX_AUDIT_ENTRIES // 2):]
            fd, temporary = tempfile.mkstemp(prefix='.vault-audit-', dir=self._audit_path.parent)
            try:
                with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                    stream.write('\n'.join(keep) + ('\n' if keep else ''))
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, self._audit_path)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
        except OSError:
            pass

    def audit_log(self, *, limit: int = 100, service: str | None = None, action: str | None = None) -> list[dict]:
        """Return newest-first non-secret audit entries."""
        bounded = max(1, min(int(limit) if isinstance(limit, int) else 100, MAX_AUDIT_ENTRIES))
        svc_filter = service.strip() if isinstance(service, str) and service.strip() else None
        act_filter = action.strip() if isinstance(action, str) and action.strip() else None
        with self._audit_lock:
            if not self._audit_path.is_file():
                return []
            try:
                raw_lines = self._audit_path.read_text(encoding='utf-8', errors='replace').splitlines()
            except OSError:
                return []
        entries = []
        for raw in reversed(raw_lines):
            if not raw.strip():
                continue
            try:
                item = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(item, dict):
                continue
            if svc_filter and item.get('service') != svc_filter:
                continue
            if act_filter and item.get('action') != act_filter:
                continue
            entries.append(item)
            if len(entries) >= bounded:
                break
        return entries

    def _load_settings(self):
        try:
            if not self._settings_path.is_file():
                return {}
            data = json.loads(self._settings_path.read_text(encoding='utf-8'))
            if not isinstance(data, dict):
                return {}
            idle = data.get('idle_seconds')
            if type(idle) is int and (idle == 0 or MIN_IDLE_SECONDS <= idle <= MAX_IDLE_SECONDS):
                return {'idle_seconds': idle}
        except (OSError, ValueError):
            pass
        return {}

    def _save_settings(self):
        try:
            self._settings_path.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix='.vault-cfg-', dir=self._settings_path.parent)
            try:
                with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                    json.dump({'idle_seconds': self.idle_seconds}, stream)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, self._settings_path)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
        except OSError:
            raise VaultError('Cannot save vault settings', code='settings_error') from None

    def _touch(self):
        if self._timer:
            self._timer.cancel()
            self._timer = None
        if self.idle_seconds <= 0:
            self._deadline = float('inf')
            return
        self._deadline = time.monotonic() + self.idle_seconds
        self._timer = threading.Timer(self.idle_seconds, self._expire)
        self._timer.daemon = True
        self._timer.start()

    def _expire(self):
        with self._mutex:
            if self._key is not None and self.idle_seconds > 0 and time.monotonic() >= self._deadline:
                self._clear_key()

    def _clear_key(self):
        if self._timer:
            self._timer.cancel()
            self._timer = None
        self._key = self._salt = self._digest = None
        self._deadline = 0.0

    def lock(self, *, forget=False):
        with self._mutex:
            was_unlocked = self._key is not None
            self._clear_key()
            self._manually_locked = True
            if forget and self._key_store is not None:
                self._key_store.delete()
            if was_unlocked or forget:
                self.record_audit('vault_lock', outcome='ok', actor='desktop',
                                  detail='forget' if forget else 'manual')

    def _require(self):
        if self._key is None or (self.idle_seconds > 0 and time.monotonic() >= self._deadline):
            self._clear_key()
            raise VaultError('Vault locked; open desktop Credentials to unlock', code='vault_locked')

    def _read(self):
        try:
            with self.path.open('rb') as stream:
                blob = stream.read(MAX_BYTES + 1)
            if len(blob) > MAX_BYTES or not blob.startswith(MAGIC) or len(blob) < len(MAGIC) + 44:
                raise ValueError
            return blob
        except (OSError, ValueError):
            raise VaultError('Vault unavailable or invalid', code='vault_unavailable') from None

    def _decode(self, blob, key):
        start = len(MAGIC)
        try:
            data = AESGCM(key).decrypt(blob[start+16:start+28], blob[start+28:], blob[:start+16])
            cards = json.loads(data)
            if not isinstance(cards, dict):
                raise ValueError
            return cards
        except Exception:
            raise VaultError('Incorrect password or damaged vault', code='invalid_password') from None

    def auto_unlock(self, *, force=False) -> bool:
        """Unlock using an opt-in local OS remembered key if one exists for this vault."""
        with self._mutex:
            if self._key is not None:
                self._touch()
                return True
            if (self._manually_locked and not force) or not self.path.exists() or self._key_store is None:
                return False
            stored = self._key_store.read()
            if stored is None:
                return False
            salt, key = stored
            try:
                blob = self._read()
                if blob[len(MAGIC):len(MAGIC)+16] != salt:
                    return False
                self._decode(blob, key)
            except VaultError:
                return False
            self._key, self._salt = key, salt
            self._digest = hashlib.sha256(blob).digest()
            self._manually_locked = False
            self._register_active()
            self._touch()
            return True

    def unlock(self, password=None, *, create=False, remember=None, idle_seconds=None, use_remembered=False):
        with self._mutex:
            try:
                if idle_seconds is not None:
                    _validate_idle_seconds(idle_seconds)
                if remember is not None and type(remember) is not bool:
                    raise VaultError('Invalid remember setting', code='invalid_settings')
                if use_remembered:
                    if create:
                        raise VaultError('Cannot create a vault from remembered unlock', code='invalid_settings')
                    if not self.auto_unlock(force=True):
                        raise VaultError('No valid remembered unlock key available; enter master password',
                                         code='vault_locked')
                    if idle_seconds is not None:
                        self.idle_seconds = idle_seconds
                        self._save_settings()
                        self._touch()
                    if remember is False and self._key_store is not None:
                        self._key_store.delete()
                    self.record_audit('vault_unlock', outcome='ok', actor='desktop', detail='remembered')
                    return self.status()
                self._clear_key()
                if create:
                    if self.path.exists():
                        raise VaultError('Vault already exists', code='vault_exists')
                    salt = os.urandom(16)
                    key = _derive(password, salt)
                    self._key, self._salt = key, salt
                    try:
                        self._write({}, create=True)
                    except Exception:
                        self._clear_key()
                        raise
                else:
                    blob = self._read()
                    salt = blob[len(MAGIC):len(MAGIC)+16]
                    key = _derive(password, salt)
                    self._decode(blob, key)
                    self._key, self._salt = key, salt
                    self._digest = hashlib.sha256(blob).digest()
                self._manually_locked = False
                self._register_active()
                if idle_seconds is not None:
                    self.idle_seconds = idle_seconds
                    self._save_settings()
                if remember is True:
                    if self._key_store is None:
                        raise VaultError('Local remembered unlock is unavailable', code='remember_unavailable')
                    self._key_store.save(self._salt, self._key)
                elif remember is False and self._key_store is not None:
                    self._key_store.delete()
                self._touch()
                self.record_audit('vault_unlock', outcome='ok', actor='desktop',
                                  detail='create' if create else 'password')
                return self.status()
            except VaultError as exc:
                self.record_audit('vault_unlock', outcome='denied', actor='desktop', detail=exc.code)
                raise

    def configure(self, *, idle_seconds=None, remember=None):
        with self._mutex:
            self._expire()
            if idle_seconds is not None:
                self.idle_seconds = _validate_idle_seconds(idle_seconds)
                self._save_settings()
                if self._key is not None:
                    self._touch()
            if remember is not None:
                if type(remember) is not bool:
                    raise VaultError('Invalid remember setting', code='invalid_settings')
                if remember:
                    self._require()
                    if self._key_store is None:
                        raise VaultError('Local remembered unlock is unavailable', code='remember_unavailable')
                    self._key_store.save(self._salt, self._key)
                elif self._key_store is not None:
                    self._key_store.delete()
            return self.status()

    def _load(self):
        self._require()
        blob = self._read()
        if hashlib.sha256(blob).digest() != self._digest:
            self._clear_key()
            raise VaultError('Vault changed externally; unlock again', code='vault_changed')
        return self._decode(blob, self._key)

    def _write(self, cards, *, create=False):
        raw = json.dumps(cards, ensure_ascii=False).encode('utf-8')
        if len(raw) > MAX_BYTES - 128:
            raise VaultError('Vault capacity exceeded', code='vault_capacity')
        nonce = os.urandom(12)
        aad = MAGIC + self._salt
        blob = aad + nonce + AESGCM(self._key).encrypt(nonce, raw, aad)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            fd, temporary = tempfile.mkstemp(prefix='.vault-', dir=self.path.parent)
            with os.fdopen(fd, 'wb') as stream:
                stream.write(blob)
                stream.flush()
                os.fsync(stream.fileno())
            if create:
                # Hard link publishes without replacing an existing vault.
                os.link(temporary, self.path)
            else:
                if hashlib.sha256(self._read()).digest() != self._digest:
                    raise VaultError('Vault changed externally; unlock again', code='vault_changed')
                os.replace(temporary, self.path)
            self._digest = hashlib.sha256(blob).digest()
        except OSError:
            raise VaultError('Cannot save encrypted vault', code='vault_write_failed') from None
        finally:
            if temporary and os.path.exists(temporary):
                os.unlink(temporary)

    @staticmethod
    def _public(card):
        return {
            **{key: card[key] for key in ('name', 'title', 'endpoint', 'method', 'enabled')},
            'website': card.get('website', card['endpoint']),
            'kind': card.get('kind', 'custom'),
            'tags': list(card.get('tags', ())),
            'notes': card.get('notes', ''),
            'fields': [{
                'label': field.get('label', ''),
                'name': field['name'],
                'header': field['header'],
                'prefix': field['prefix'],
                'env_var': field.get('env_var', ''),
                'sensitive': bool(field.get('sensitive', True)),
                'reference': f"credential://{card['name']}/{field['name']}",
                'version': int(field.get('version', 1)),
                'updated_at': field.get('updated_at', ''),
                'history': [
                    {
                        'version': int(item['version']),
                        'saved_at': item.get('saved_at', ''),
                        'replaced_at': item.get('replaced_at', ''),
                    }
                    for item in field.get('history', ())
                    if isinstance(item, dict) and type(item.get('version')) is int
                ],
            } for field in card['fields']],
        }

    def status(self, *, touch=False):
        with self._mutex:
            self._expire()
            if touch and self._key is not None:
                self._touch()
            remember_supported = bool(self._key_store is not None and self._key_store.supported())
            remembered = bool(remember_supported and self._key_store.has_entry())
            return {
                'initialized': self.path.exists(),
                'locked': self._key is None,
                'idle_seconds': self.idle_seconds,
                'remember_supported': remember_supported,
                'remembered': remembered,
                'presets': list(PRESETS),
                'cards': [] if self._key is None else [self._public(c) for c in self._load().values()],
            }

    def save(self, card):
        with self._mutex:
            cards = self._load()
            if isinstance(card, dict) and not card.get('name'):
                card = {**card, 'name': 'service_' + uuid4().hex[:16]}
            if not isinstance(card, dict) or not NAME.fullmatch(str(card.get('name', ''))):
                raise VaultError('Use a unique lowercase service name (letters, digits, underscore, hyphen)',
                                 code='invalid_card')
            name = card['name']
            title = card.get('title', '')
            if not isinstance(title, str) or not 1 <= len(title) <= 100:
                raise VaultError('Display name must contain 1–100 characters', code='invalid_card')
            old = cards.get(name, {})
            website = card.get('website', old.get('website', old.get('endpoint', '')))
            website = website_url(website) if website else ''
            kind = card.get('kind', old.get('kind', 'custom'))
            if kind not in ('login', 'api_key', 'key_pair', 'custom'):
                raise VaultError('Invalid credential type', code='invalid_card')
            raw_tags = card.get('tags', old.get('tags', []))
            if not isinstance(raw_tags, list) or len(raw_tags) > 12:
                raise VaultError('Use at most 12 tags', code='invalid_card')
            tags, seen_tags = [], set()
            for tag in raw_tags:
                if not isinstance(tag, str):
                    raise VaultError('Tags must be strings', code='invalid_card')
                cleaned = tag.strip()
                if not cleaned:
                    continue
                if len(cleaned) > 32:
                    raise VaultError('Each tag must contain at most 32 characters', code='invalid_card')
                low = cleaned.casefold()
                if low not in seen_tags:
                    seen_tags.add(low)
                    tags.append(cleaned)
            notes = card.get('notes', old.get('notes', ''))
            if not isinstance(notes, str) or len(notes) > 240:
                raise VaultError('Notes must contain at most 240 characters', code='invalid_card')
            endpoint = service_url(card['endpoint']) if card.get('endpoint') else ''
            method = card.get('method', 'GET')
            enabled = card.get('enabled', False)
            if method not in ('GET', 'POST', 'PUT', 'PATCH', 'DELETE') or type(enabled) is not bool:
                raise VaultError('Invalid request configuration', code='invalid_card')
            fields = card.get('fields')
            if not isinstance(fields, list) or not 1 <= len(fields) <= 32:
                raise VaultError('Each card needs 1–32 fields', code='invalid_card')
            previous = {f['name']: f for f in cards.get(name, {}).get('fields', [])}
            clean, names, headers, rotated = [], set(), set(), []
            now = _utc_now()
            is_new_card = name not in cards
            for field in fields:
                if not isinstance(field, dict):
                    raise VaultError('Invalid field', code='invalid_field')
                key = field.get('name', '')
                if not isinstance(key, str) or not NAME.fullmatch(key) or key in names:
                    raise VaultError('Field names must be valid and unique', code='invalid_field')
                names.add(key)
                prev = previous.get(key, {})
                value = field.get('value') or prev.get('value')
                if not isinstance(value, str) or not 1 <= len(value) <= 16384:
                    raise VaultError('New fields require a value (maximum 16384 characters)',
                                     code='invalid_field')
                header, prefix = field.get('header', ''), field.get('prefix', '')
                if not isinstance(header, str) or not isinstance(prefix, str) or prefix not in ('', 'Bearer ', 'Basic '):
                    raise VaultError('Invalid credential header or prefix', code='invalid_field')
                if header:
                    lower = header.lower()
                    if (not HEADER.fullmatch(header) or lower in headers
                            or lower in ('host', 'content-length', 'transfer-encoding', 'connection',
                                         'proxy-authorization', 'proxy-connection', 'te', 'trailer', 'upgrade')
                            or any(ord(c) < 32 or ord(c) > 126 for c in value)):
                        raise VaultError('Invalid or duplicate credential header; header values must be printable ASCII',
                                         code='invalid_field')
                    headers.add(lower)
                label = field.get('label', prev.get('label', ''))
                if not isinstance(label, str) or len(label) > 100:
                    raise VaultError('Field label must contain at most 100 characters', code='invalid_field')
                env_var = field.get('env_var', prev.get('env_var', ''))
                if not isinstance(env_var, str):
                    raise VaultError('Invalid suggested environment variable', code='invalid_env_var')
                env_var = env_var.strip()
                if env_var and not _valid_env_name(env_var):
                    raise VaultError('Invalid suggested environment variable', code='invalid_env_var')
                sensitive = field.get('sensitive', prev.get('sensitive', True))
                if type(sensitive) is not bool:
                    raise VaultError('Field sensitivity must be boolean', code='invalid_field')
                prev_history = [
                    dict(item) for item in prev.get('history', ())
                    if isinstance(item, dict) and type(item.get('version')) is int and isinstance(item.get('value'), str)
                ]
                if prev and prev.get('value') is not None:
                    prev_version = int(prev.get('version', 1))
                    prev_updated = str(prev.get('updated_at', ''))
                    if value != prev['value']:
                        prev_history.insert(0, {
                            'version': prev_version,
                            'value': prev['value'],
                            'saved_at': prev_updated,
                            'replaced_at': now,
                        })
                        prev_history = prev_history[:MAX_FIELD_HISTORY]
                        version = prev_version + 1
                        updated_at = now
                        rotated.append(key)
                    else:
                        version = prev_version
                        updated_at = prev_updated
                else:
                    version = 1
                    updated_at = now
                    prev_history = []
                entry = {
                    'name': key, 'label': label, 'value': value,
                    'header': header, 'prefix': prefix,
                    'env_var': env_var, 'sensitive': sensitive,
                    'version': version, 'updated_at': updated_at,
                }
                if prev_history:
                    entry['history'] = prev_history
                clean.append(entry)
            if enabled and (not endpoint or not headers):
                raise VaultError('Background use needs an endpoint and at least one credential header',
                                 code='invalid_card')
            cards[name] = {
                'name': name, 'title': title, 'website': website, 'kind': kind,
                'tags': tags, 'notes': notes,
                'endpoint': endpoint, 'method': method,
                'enabled': enabled, 'fields': clean,
            }
            self._write(cards)
            self._touch()
            detail = 'created' if is_new_card else (f'rotated:{",".join(rotated)}' if rotated else 'updated')
            self.record_audit(
                'card_save', outcome='ok', service=name, actor='desktop',
                references=[f'credential://{name}/{f["name"]}' for f in clean],
                detail=detail,
            )
            return self.status()

    def rollback_field(self, name: str, field_name: str, version: int):
        """Restore a field to a recorded historical version (never exposing secret values)."""
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise VaultError('Unknown service reference', code='credential_not_found')
        if not isinstance(field_name, str) or not NAME.fullmatch(field_name):
            raise VaultError('Credential field not found', code='credential_not_found')
        if type(version) is not int or version < 1:
            raise VaultError('Invalid field version', code='invalid_version')
        with self._mutex:
            cards = self._load()
            card = cards.get(name)
            if not card:
                raise VaultError('Unknown service reference', code='credential_not_found')
            field = next((f for f in card['fields'] if f['name'] == field_name), None)
            if field is None:
                raise VaultError('Credential field not found', code='credential_not_found')
            history = [
                dict(item) for item in field.get('history', ())
                if isinstance(item, dict) and type(item.get('version')) is int and isinstance(item.get('value'), str)
            ]
            target_idx = next((idx for idx, item in enumerate(history) if item['version'] == version), None)
            if target_idx is None:
                raise VaultError('Requested field version not found', code='version_not_found')
            restored = history.pop(target_idx)
            restored_value = restored['value']
            if field.get('header') and any(ord(c) < 32 or ord(c) > 126 for c in restored_value):
                raise VaultError('Historical value is incompatible with configured HTTP header',
                                 code='invalid_field')
            now = _utc_now()
            current_version = int(field.get('version', 1))
            history.insert(0, {
                'version': current_version,
                'value': field['value'],
                'saved_at': str(field.get('updated_at', '')),
                'replaced_at': now,
            })
            field['value'] = restored_value
            field['version'] = current_version + 1
            field['updated_at'] = now
            field['history'] = history[:MAX_FIELD_HISTORY]
            self._write(cards)
            self._touch()
            self.record_audit(
                'field_rollback', outcome='ok', service=name, actor='desktop',
                references=[f'credential://{name}/{field_name}'],
                detail=f'v{version}->v{field["version"]}',
            )
            return self.status()

    def export_backup(self, destination: Path | None = None, *, save_local: bool = False) -> dict:
        """Export the already-encrypted vault file (still requires master password to decrypt)."""
        with self._mutex:
            # Verify unlocked and on-disk digest matches before exporting.
            self._load()
            blob = self._read()
            self._touch()
            sha256_hex = hashlib.sha256(blob).hexdigest()
            stamp = datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%SZ')
            filename = f'credentials-{stamp}.vault'
            result = {
                'filename': filename,
                'size': len(blob),
                'sha256': sha256_hex,
                'format': 'NOVA-VAULT-1',
            }
            target_path = None
            if destination is not None:
                dest = Path(destination)
                target_path = dest / filename if dest.is_dir() else dest
            elif save_local:
                target_path = self.path.parent / 'backups' / filename
            if target_path is not None:
                temporary = None
                try:
                    target_path.parent.mkdir(parents=True, exist_ok=True)
                    fd, temporary = tempfile.mkstemp(prefix='.vault-bak-', dir=target_path.parent)
                    with os.fdopen(fd, 'wb') as stream:
                        stream.write(blob)
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.replace(temporary, target_path)
                except OSError:
                    raise VaultError('Cannot write encrypted vault backup', code='backup_failed') from None
                finally:
                    if temporary and os.path.exists(temporary):
                        os.unlink(temporary)
                result['path'] = str(target_path)
            if destination is None:
                result['content_base64'] = base64.b64encode(blob).decode('ascii')
            self.record_audit(
                'vault_backup', outcome='ok', actor='desktop',
                detail='local_and_download' if (save_local and destination is None) else ('file' if target_path else 'download'),
            )
            return result

    def delete(self, name):
        with self._mutex:
            cards = self._load()
            if name not in cards:
                raise VaultError('Unknown service reference', code='credential_not_found')
            del cards[name]
            self._write(cards)
            self._touch()
            self.record_audit('card_delete', outcome='ok', service=name, actor='desktop')
            return self.status()

    def _execution_bindings(self, bindings, *, resolve=False, expected=None, audit_context=None):
        """Trusted code_run boundary: metadata for review, secrets only at dispatch."""
        ctx_meta = audit_context if isinstance(audit_context, dict) else {}
        refs_for_audit = []
        if isinstance(bindings, dict):
            refs_for_audit = [str(ref) for _, ref in sorted(bindings.items()) if isinstance(ref, str)]

        def _audit(outcome: str, detail: str = '', service: str = ''):
            if not resolve:
                return
            self.record_audit(
                'code_run_bind', outcome=outcome, service=service,
                references=refs_for_audit, actor='code_run',
                session_id=ctx_meta.get('session_id', ''),
                run_id=ctx_meta.get('run_id', ''),
                call_id=ctx_meta.get('call_id', ''),
                detail=detail,
            )

        if not isinstance(bindings, dict) or not 1 <= len(bindings) <= 32:
            _audit('denied', 'invalid_reference')
            raise VaultError('Invalid credential bindings', code='invalid_reference')
        with self._mutex:
            try:
                data = self._load()
                metadata, values, digest_items, services = [], {}, [], []
                for variable, reference in sorted(bindings.items()):
                    if not _valid_env_name(variable) or variable.upper() in {k.upper() for k in values}:
                        raise VaultError('Invalid credential environment variable', code='invalid_env_var')
                    parsed = parse_credential_ref(str(reference))
                    if not parsed:
                        raise VaultError('Invalid credential reference', code='invalid_reference')
                    name, field_name = parsed
                    card = data.get(name)
                    field = next((f for f in card['fields'] if f['name'] == field_name), None) if card else None
                    if field is None:
                        raise VaultError('Credential field not found', code='credential_not_found')
                    if name not in services:
                        services.append(name)
                    sensitive = bool(field.get('sensitive', True))
                    metadata.append({
                        'variable': variable, 'reference': reference, 'title': card['title'],
                        'website': card.get('website', card['endpoint']),
                        'field': field.get('label') or field_name,
                        'sensitive': sensitive,
                    })
                    values[variable] = field['value']
                    digest_items.append([
                        variable, name, card['title'], card.get('website', card['endpoint']),
                        card['endpoint'], field_name, field.get('label', ''), sensitive, field['value'],
                    ])
                # Bind approvals to a keyed HMAC of only the referenced bindings so unrelated card edits stay valid.
                revision = hmac.new(
                    self._key,
                    json.dumps(digest_items, ensure_ascii=False, separators=(',', ':')).encode('utf-8'),
                    'sha256',
                ).hexdigest()
                preview = {'vault_revision': revision, 'bindings': metadata}
                if resolve and preview != expected:
                    raise VaultError('Credential approval is stale; review again', code='approval_stale')
                self._touch()
                _audit('ok', f'vars:{len(values)}', service=','.join(services))
                return (preview, values) if resolve else preview
            except VaultError as exc:
                _audit('denied', exc.code)
                raise

    def _channel_secret(self, reference: str, *, channel_id: str = '') -> str:
        """Private to model channel credential resolution. Never expose through tools or IPC."""
        parsed = parse_credential_ref(reference)
        if not parsed:
            self.record_audit('model_channel', outcome='denied', actor='model_channel',
                              detail='invalid_reference')
            raise VaultError('Invalid credential reference', code='invalid_reference')
        service, field_name = parsed
        with self._mutex:
            try:
                data = self._load()
                card = data.get(service)
                field = next((f for f in card['fields'] if f['name'] == field_name), None) if card else None
                if field is None:
                    raise VaultError('Credential field not found', code='credential_not_found')
                self._touch()
                self.record_audit(
                    'model_channel', outcome='ok', service=service,
                    references=[reference], actor='model_channel',
                    detail=f'channel:{channel_id}' if channel_id else '',
                )
                return field['value']
            except VaultError as exc:
                self.record_audit(
                    'model_channel', outcome='denied', service=service,
                    references=[reference], actor='model_channel',
                    detail=f'{exc.code}:{channel_id}' if channel_id else exc.code,
                )
                raise

    def _request_material(self, name):
        """Private to the trusted transport. Never expose this through tools or desktop IPC."""
        with self._mutex:
            card = self._load().get(name)
            if not card or not card['enabled']:
                raise VaultError('Service unavailable or background use disabled', code='service_unavailable')
            self._touch()
            return (card['endpoint'], card['method'],
                    {f['header']: f['prefix'] + f['value'] for f in card['fields'] if f['header']})


def vault_for(args):
    vault = getattr(args, 'credential_vault', None)
    if vault is None:
        vault = CredentialVault(Path(args.home) / 'credentials.vault')
        vault.auto_unlock()
    return vault

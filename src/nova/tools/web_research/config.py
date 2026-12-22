"""Configuration, cooldown tracking, secret redaction, and URL/proxy helpers for web_research."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import ipaddress
import os
from pathlib import Path
import re
import stat
import tempfile
import threading
import time
import tomllib
from urllib.parse import urlsplit, urlunsplit
import urllib.request

import tomlkit

from nova.directories import checked_directory

CONFIG_FILENAME = 'web_search.toml'
ACCOUNT_PROVIDERS = ('tavily', 'tinyfish', 'firecrawl')
SEARCH_PROVIDERS = ('tavily', 'tinyfish', 'firecrawl', 'ddg')
FETCH_PROVIDERS = ('direct_http', 'tavily', 'tinyfish', 'firecrawl')
MAP_PROVIDERS = ('firecrawl', 'tavily')
FETCH_MODES = ('auto', 'fast', 'rendered')

DEFAULT_SEARCH_ORDER = ['tavily', 'tinyfish', 'firecrawl', 'ddg']
DEFAULT_FETCH_ORDER = ['direct_http', 'tavily', 'tinyfish', 'firecrawl']
DEFAULT_MAP_ORDER = ['firecrawl', 'tavily']

DEFAULT_TAVILY_BASE = 'https://api.tavily.com'
DEFAULT_TINYFISH_SEARCH = 'https://api.search.tinyfish.ai'
DEFAULT_TINYFISH_FETCH = 'https://api.fetch.tinyfish.ai'
DEFAULT_FIRECRAWL_BASE = 'https://api.firecrawl.dev/v1'

MAX_ACCOUNTS_PER_PROVIDER = 16
MAX_CONFIG_BYTES = 256 * 1024
MAX_HTTP_BYTES = 2 * 1024 * 1024
MAX_PROVIDER_HTTP_BYTES = 8 * 1024 * 1024
MAX_REDIRECTS = 5
MIN_DIRECT_TEXT_CHARS = 200
USER_AGENT = 'NOVA-WebResearch/1.0 (+https://github.com/Luna-dash/nova)'

_CAPTCHA_MARKERS = (
    'cf-turnstile',
    'challenges.cloudflare.com',
    'just a moment...',
    'verify you are human',
    'captcha-delivery',
    'g-recaptcha',
    'hcaptcha',
    'enable cookies and reload',
    'access denied |',
)
_JS_SHELL_MARKERS = (
    'enable javascript to run this app',
    'you need to enable javascript',
    'javascript is required',
    'please enable javascript',
    '<div id="root"></div>',
    '<div id="app"></div>',
    '<div id="__next"></div>',
)

_BLOCKED_LOCAL_NETS = (
    ipaddress.ip_network('127.0.0.0/8'),
    ipaddress.ip_network('10.0.0.0/8'),
    ipaddress.ip_network('172.16.0.0/12'),
    ipaddress.ip_network('192.168.0.0/16'),
    ipaddress.ip_network('169.254.0.0/16'),
    ipaddress.ip_network('0.0.0.0/8'),
    ipaddress.ip_network('224.0.0.0/4'),
    ipaddress.ip_network('::1/128'),
    ipaddress.ip_network('::/128'),
    ipaddress.ip_network('fc00::/7'),
    ipaddress.ip_network('fe80::/10'),
    ipaddress.ip_network('ff00::/8'),
)
_NAT64_PREFIX = ipaddress.ip_network('64:ff9b::/96')
_NAT64_LOCAL_PREFIX = ipaddress.ip_network('64:ff9b:1::/48')
_SIIT_PREFIX = ipaddress.ip_network('::ffff:0:0/96')

_COOLDOWNS: dict[str, tuple[float, str]] = {}
_COOLDOWN_LOCK = threading.Lock()
_CONFIG_LOCK = threading.RLock()
_ENABLED_CACHE: dict[str, tuple[tuple[int, int] | None, bool, bool]] = {}


class SSRFBlockedError(ValueError):
    """Raised when a URL explicitly targets a blocked local/private/metadata destination."""


class WebSearchConfigConflictError(ValueError):
    """Raised when saving web_search.toml against a stale revision."""


def _config_revision_locked(config_dir: Path | str | None) -> str:
    path = _config_path(config_dir)
    if path is None or _is_link_or_reparse(path) or not path.is_file():
        raw_bytes = b'missing'
    else:
        try:
            st = path.stat()
            raw_bytes = b'file:' + (path.read_bytes() if st.st_size <= MAX_CONFIG_BYTES else b'<oversized>')
        except OSError:
            raw_bytes = b'missing'
    return hashlib.sha256(raw_bytes).hexdigest()[:16]


def web_search_config_revision(config_dir: Path | str | None) -> str:
    """Return a short deterministic revision token for the persisted web_search.toml file."""
    with _CONFIG_LOCK:
        return _config_revision_locked(config_dir)


def _config_scope_key(config_dir: Path | str | None) -> str:
    if config_dir is None:
        return 'global'
    try:
        norm = str(Path(config_dir).resolve())
    except OSError:
        norm = str(Path(config_dir))
    return hashlib.sha256(norm.encode('utf-8')).hexdigest()[:16]


def _account_identity_token(provider: str, acc: dict) -> str:
    """Non-reversible short digest binding cooldowns to an account's credentials and endpoints (never plaintext)."""
    parts = [
        provider,
        str(acc.get('id') or ''),
        str(acc.get('api_key') or ''),
        str(acc.get('api_base') or ''),
        str(acc.get('search_url') or ''),
        str(acc.get('fetch_url') or ''),
    ]
    return hashlib.sha256('\0'.join(parts).encode('utf-8')).hexdigest()[:16]


def clear_cooldowns(*, scope: str | None = None) -> None:
    with _COOLDOWN_LOCK:
        if scope is None:
            _COOLDOWNS.clear()
            return
        prefix = f'{scope}:'
        for k in [k for k in _COOLDOWNS if k.startswith(prefix)]:
            _COOLDOWNS.pop(k, None)


def _prune_scope_cooldowns(scope: str, active_keys: set[str]) -> None:
    """Drop stale cooldown entries in `scope` whose account identity changed, preserving unchanged identities."""
    prefix = f'{scope}:'
    with _COOLDOWN_LOCK:
        for k in [k for k in _COOLDOWNS if k.startswith(prefix) and k not in active_keys]:
            _COOLDOWNS.pop(k, None)


def _cooldown_key(provider: str, account_id: str | None = None, *, scope: str | None = None) -> str:
    base = f'{provider}:{account_id}' if account_id else provider
    return f'{scope}:{base}' if scope else base


def _cooldown_info(provider: str, account_id: str | None = None, *, scope: str | None = None) -> tuple[str, int] | None:
    key = _cooldown_key(provider, account_id, scope=scope)
    now = time.monotonic()
    with _COOLDOWN_LOCK:
        entry = _COOLDOWNS.get(key)
        if not entry:
            return None
        until, reason = entry
        if now >= until:
            _COOLDOWNS.pop(key, None)
            return None
        return reason, max(1, int(until - now))


def _cooldown_reason(provider: str, account_id: str | None = None, *, scope: str | None = None) -> str | None:
    info = _cooldown_info(provider, account_id, scope=scope)
    return info[0] if info else None


def _set_cooldown(
    provider: str,
    seconds: float,
    reason: str,
    account_id: str | None = None,
    *,
    scope: str | None = None,
) -> None:
    key = _cooldown_key(provider, account_id, scope=scope)
    with _COOLDOWN_LOCK:
        _COOLDOWNS[key] = (time.monotonic() + seconds, reason)


def _clear_cooldown(provider: str, account_id: str | None = None, *, scope: str | None = None) -> None:
    key = _cooldown_key(provider, account_id, scope=scope)
    with _COOLDOWN_LOCK:
        _COOLDOWNS.pop(key, None)


def _is_link_or_reparse(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    if stat.S_ISLNK(st.st_mode):
        return True
    return bool(getattr(st, 'st_file_attributes', 0) & 0x400)


def _mask_key(value: str) -> str:
    s = (value or '').strip()
    if not s:
        return ''
    if len(s) <= 12:
        return '*' * len(s)
    return f'{s[:4]}...{s[-4:]}'


def _mask_proxy_url(value: str) -> tuple[str, bool]:
    text = (value or '').strip()
    if not text or text.lower() in ('env', 'auto', 'direct'):
        return text, False
    try:
        parsed = urlsplit(text)
    except ValueError:
        return text, False
    if parsed.password is None and parsed.username is None:
        return text, False
    host = parsed.hostname or ''
    if ':' in host and not host.startswith('['):
        host = f'[{host}]'
    netloc = f'{host}:{parsed.port}' if parsed.port is not None else host
    if parsed.username is not None:
        auth = f'{parsed.username}:***' if parsed.password is not None else parsed.username
        netloc = f'{auth}@{netloc}'
    masked = urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))
    return masked, parsed.password is not None


def _redact_secrets(text: str, secrets: tuple[str, ...] | list[str] = ()) -> str:
    out = str(text or '')
    for secret in secrets:
        s = str(secret or '').strip()
        if len(s) >= 4 and s in out:
            out = out.replace(s, '[REDACTED]')
    # Also redact any embedded user:pass@ in URLs inside exception strings.
    out = re.sub(r'((?:https?|socks5h?)://[^/\s:@]+:)([^/\s@]+)(@)', r'\1***\3', out, flags=re.I)
    return out


def _collect_secrets(cfg: dict) -> list[str]:
    secrets: list[str] = []
    for provider in ACCOUNT_PROVIDERS:
        sec = cfg.get(provider) or {}
        for acc in sec.get('accounts') or ():
            k = str(acc.get('api_key') or '').strip()
            if k:
                secrets.append(k)
    proxy_val = str(cfg.get('proxy') or '').strip()
    if proxy_val and '://' in proxy_val:
        try:
            pwd = urlsplit(proxy_val).password
            if pwd:
                secrets.append(pwd)
        except ValueError:
            pass
    return secrets


def _sanitize_account_id(raw: str | None, used: set[str], fallback_idx: int) -> str:
    cleaned = re.sub(r'[^A-Za-z0-9_-]+', '-', str(raw or '').strip()).strip('-')[:40]
    candidate = cleaned or f'acc-{fallback_idx}'
    if candidate not in used:
        used.add(candidate)
        return candidate
    suffix = 2
    while f'{candidate[:34]}-{suffix}' in used:
        suffix += 1
    out = f'{candidate[:34]}-{suffix}'
    used.add(out)
    return out


def _has_control_or_space(text: str) -> bool:
    return any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in text)


def _validate_port(parsed, *, label: str) -> int | None:
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f'Invalid port in {label}') from exc
    if port is not None and not (1 <= port <= 65535):
        raise ValueError(f'Invalid port in {label}')
    return port


def _validate_https_endpoint(value: str, *, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 512:
        raise ValueError(f'Invalid {field}')
    text = value.strip().rstrip('/')
    if _has_control_or_space(text) or '\\' in text:
        raise ValueError(f'Invalid {field}')
    parsed = urlsplit(text)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.query or parsed.fragment):
        raise ValueError(f'{field} must be a clean https:// URL')
    _validate_port(parsed, label=field)
    return text


def _parse_nonstandard_ipv4(host: str) -> ipaddress.IPv4Address | None:
    """Detect octal/hex/integer/short-form IPv4 literals (e.g. 0177.0.0.1, 2130706433, 127.1)."""
    parts = host.split('.')
    if not (1 <= len(parts) <= 4):
        return None
    nums: list[int] = []
    for part in parts:
        if not part:
            return None
        try:
            if part.startswith(('0x', '0X')):
                val = int(part, 16)
            elif len(part) > 1 and part.startswith('0') and part.isdigit():
                val = int(part, 8)
            elif part.isdigit():
                val = int(part, 10)
            else:
                return None
        except ValueError:
            return None
        if val < 0:
            return None
        nums.append(val)
    if len(nums) == 1:
        if nums[0] > 0xFFFFFFFF:
            return None
        return ipaddress.IPv4Address(nums[0])
    if len(nums) == 2:
        if nums[0] > 0xFF or nums[1] > 0xFFFFFF:
            return None
        return ipaddress.IPv4Address((nums[0] << 24) | nums[1])
    if len(nums) == 3:
        if nums[0] > 0xFF or nums[1] > 0xFF or nums[2] > 0xFFFF:
            return None
        return ipaddress.IPv4Address((nums[0] << 24) | (nums[1] << 16) | nums[2])
    if any(n > 0xFF for n in nums):
        return None
    return ipaddress.IPv4Address((nums[0] << 24) | (nums[1] << 16) | (nums[2] << 8) | nums[3])


def _is_blocked_literal_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Block literal loopback/private/link-local/multicast/unspecified while allowing Fake-IP (198.18/15) and CGNAT."""
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return _is_blocked_literal_ip(ip.ipv4_mapped)
        if ip.sixtofour is not None and _is_blocked_literal_ip(ip.sixtofour):
            return True
        if ip.teredo is not None and _is_blocked_literal_ip(ip.teredo[1]):
            return True
        if ip in _NAT64_PREFIX or ip in _NAT64_LOCAL_PREFIX or ip in _SIIT_PREFIX:
            embedded = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
            return _is_blocked_literal_ip(embedded)
    return any(ip in net for net in _BLOCKED_LOCAL_NETS)


def _validate_fetch_url(value: str, *, reject_local_literal: bool = False) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 2048:
        raise ValueError('Invalid URL')
    text = value.strip()
    if _has_control_or_space(text) or '\\' in text:
        raise ValueError('Invalid URL')
    parsed = urlsplit(text)
    if (parsed.scheme not in ('http', 'https') or not parsed.hostname
            or parsed.username is not None or parsed.password is not None):
        raise ValueError('Only public http:// and https:// URLs are supported')
    _validate_port(parsed, label='URL')
    if reject_local_literal:
        host = parsed.hostname.lower().rstrip('.')
        if (host in ('localhost', 'ip6-localhost')
                or host.endswith(('.localhost', '.local', '.internal', '.home.arpa'))):
            raise SSRFBlockedError(f'non_public_address_blocked: {host}')
        raw_ip = host.split('%', 1)[0]
        ip = None
        try:
            ip = ipaddress.ip_address(raw_ip)
        except ValueError:
            ip = _parse_nonstandard_ipv4(raw_ip)
        if ip is not None and _is_blocked_literal_ip(ip):
            raise SSRFBlockedError(f'non_public_address_blocked: {host}')
    return text


def _default_account(provider: str, *, acc_id: str = 'default', label: str = '默认账号') -> dict:
    base = {'id': acc_id, 'label': label, 'enabled': True, 'api_key': '', 'key_source': 'none'}
    if provider == 'tavily':
        base['api_base'] = DEFAULT_TAVILY_BASE
    elif provider == 'tinyfish':
        base['search_url'] = DEFAULT_TINYFISH_SEARCH
        base['fetch_url'] = DEFAULT_TINYFISH_FETCH
    elif provider == 'firecrawl':
        base['api_base'] = DEFAULT_FIRECRAWL_BASE
    return base


_CURRENT_PROXY: ContextVar[str] = ContextVar('nova_web_research_proxy', default='')


@contextmanager
def _use_proxy(proxy: str | None):
    token = _CURRENT_PROXY.set((proxy or '').strip())
    try:
        yield
    finally:
        _CURRENT_PROXY.reset(token)


def _normalize_proxy(raw) -> str:
    if raw is None:
        return ''
    text = str(raw).strip()
    if not text:
        return ''
    low = text.lower()
    if low in ('env', 'auto', 'direct'):
        return low
    if _has_control_or_space(text) or '\\' in text:
        raise ValueError('proxy must be empty, "auto", "env", "direct", or an http/https/socks5 URL')
    parsed = urlsplit(text)
    if parsed.scheme not in ('http', 'https', 'socks5', 'socks5h') or not parsed.hostname:
        raise ValueError('proxy must be empty, "auto", "env", "direct", or an http/https/socks5 URL')
    _validate_port(parsed, label='proxy')
    return text


def _resolve_proxy(proxy: str | None, *, target_url: str | None = None) -> str | None:
    """Resolve effective proxy; empty/'auto'/'env' automatically follow env vars & OS system proxy."""
    text = (proxy if proxy is not None else _CURRENT_PROXY.get()).strip()
    low = text.lower()
    if low == 'direct':
        return None
    if not text or low in ('auto', 'env'):
        scheme = 'https'
        host = ''
        if target_url:
            parsed = urlsplit(target_url)
            scheme = (parsed.scheme or 'https').lower()
            host = parsed.hostname or ''
            if host:
                try:
                    if urllib.request.proxy_bypass(host):
                        return None
                except Exception:
                    pass
        env_keys = (
            ('HTTPS_PROXY', 'https_proxy', 'ALL_PROXY', 'all_proxy', 'HTTP_PROXY', 'http_proxy')
            if scheme == 'https'
            else ('HTTP_PROXY', 'http_proxy', 'ALL_PROXY', 'all_proxy', 'HTTPS_PROXY', 'https_proxy')
        )
        for key in env_keys:
            val = os.environ.get(key, '').strip()
            if val:
                try:
                    return _normalize_proxy(val)
                except ValueError:
                    continue
        try:
            sys_proxies = urllib.request.getproxies()
        except Exception:
            sys_proxies = {}
        for key in (scheme, 'https', 'http', 'all'):
            val = str(sys_proxies.get(key) or '').strip()
            if val:
                if '://' not in val:
                    val = f'http://{val}'
                try:
                    return _normalize_proxy(val)
                except ValueError:
                    continue
        return None
    return text


def _default_config() -> dict:
    return {
        'enabled': True,
        'proxy': '',
        'search_order': list(DEFAULT_SEARCH_ORDER),
        'fetch_order': list(DEFAULT_FETCH_ORDER),
        'map_order': list(DEFAULT_MAP_ORDER),
        'allow_firecrawl_fallback': True,
        'tavily': {
            'enabled': True,
            'search_depth': 'basic',
            'accounts': [_default_account('tavily')],
        },
        'tinyfish': {
            'enabled': True,
            'accounts': [_default_account('tinyfish')],
        },
        'firecrawl': {
            'enabled': True,
            'accounts': [_default_account('firecrawl')],
        },
    }


def _config_path(config_dir: Path | str | None) -> Path | None:
    if config_dir is None:
        return None
    return Path(config_dir) / CONFIG_FILENAME


def _normalize_order(raw, allowed: tuple[str, ...], fallback: list[str]) -> list[str]:
    if not isinstance(raw, list):
        return list(fallback)
    out = []
    for item in raw:
        if isinstance(item, str) and item in allowed and item not in out:
            out.append(item)
    return out or list(fallback)


def _sync_legacy_mirrors(provider: str, section: dict) -> None:
    """Populate top-level convenience fields from the primary account for backward compatibility."""
    accounts = section.get('accounts') or []
    primary = next((a for a in accounts if a.get('enabled') and a.get('api_key')), None)
    if primary is None:
        primary = accounts[0] if accounts else _default_account(provider)
    section['api_key'] = primary.get('api_key', '')
    if provider in ('tavily', 'firecrawl'):
        default_base = DEFAULT_TAVILY_BASE if provider == 'tavily' else DEFAULT_FIRECRAWL_BASE
        section['api_base'] = primary.get('api_base', default_base)
    elif provider == 'tinyfish':
        section['search_url'] = primary.get('search_url', DEFAULT_TINYFISH_SEARCH)
        section['fetch_url'] = primary.get('fetch_url', DEFAULT_TINYFISH_FETCH)


def _normalize_loaded_account(provider: str, raw: dict, used_ids: set[str], idx: int) -> dict:
    acc = _default_account(provider, acc_id=_sanitize_account_id(raw.get('id'), used_ids, idx),
                           label=str(raw.get('label') or f'账号 {idx}').strip()[:60] or f'账号 {idx}')
    if type(raw.get('enabled')) is bool:
        acc['enabled'] = raw['enabled']
    if isinstance(raw.get('api_key'), str) and raw['api_key'].strip():
        acc['api_key'] = raw['api_key'].strip()
        acc['key_source'] = 'file'
    if provider in ('tavily', 'firecrawl'):
        if isinstance(raw.get('api_base'), str) and raw['api_base'].strip():
            try:
                acc['api_base'] = _validate_https_endpoint(raw['api_base'], field=f'{provider}.api_base')
            except ValueError:
                # Never silently redirect a custom proxy key to official API.
                acc['api_base'] = ''
                acc['endpoint_invalid'] = True
    elif provider == 'tinyfish':
        if isinstance(raw.get('search_url'), str) and raw['search_url'].strip():
            try:
                acc['search_url'] = _validate_https_endpoint(raw['search_url'], field='tinyfish.search_url')
            except ValueError:
                acc['search_url'] = ''
                acc['endpoint_invalid'] = True
        if isinstance(raw.get('fetch_url'), str) and raw['fetch_url'].strip():
            try:
                acc['fetch_url'] = _validate_https_endpoint(raw['fetch_url'], field='tinyfish.fetch_url')
            except ValueError:
                acc['fetch_url'] = ''
                acc['endpoint_invalid'] = True
    return acc


def load_web_search_config(config_dir: Path | str | None, *, include_env: bool = True) -> dict:
    """Load runtime config (includes raw secrets; never serialize directly to UI/model)."""
    with _CONFIG_LOCK:
        cfg = _default_config()
        path = _config_path(config_dir)
        if path is not None and not _is_link_or_reparse(path) and path.is_file():
            try:
                st = path.stat()
                raw = tomllib.loads(path.read_text(encoding='utf-8')) if st.st_size <= MAX_CONFIG_BYTES else {}
            except (OSError, ValueError):
                raw = {}
            if isinstance(raw, dict):
                if type(raw.get('enabled')) is bool:
                    cfg['enabled'] = raw['enabled']
                if type(raw.get('allow_firecrawl_fallback')) is bool:
                    cfg['allow_firecrawl_fallback'] = raw['allow_firecrawl_fallback']
                if isinstance(raw.get('proxy'), str):
                    try:
                        cfg['proxy'] = _normalize_proxy(raw['proxy'])
                    except ValueError:
                        cfg['proxy'] = ''
                cfg['search_order'] = _normalize_order(raw.get('search_order'), SEARCH_PROVIDERS, DEFAULT_SEARCH_ORDER)
                cfg['fetch_order'] = _normalize_order(raw.get('fetch_order'), FETCH_PROVIDERS, DEFAULT_FETCH_ORDER)
                cfg['map_order'] = _normalize_order(raw.get('map_order'), MAP_PROVIDERS, DEFAULT_MAP_ORDER)

                for provider in ACCOUNT_PROVIDERS:
                    section_raw = raw.get(provider)
                    if not isinstance(section_raw, dict):
                        continue
                    if type(section_raw.get('enabled')) is bool:
                        cfg[provider]['enabled'] = section_raw['enabled']
                    if provider == 'tavily' and section_raw.get('search_depth') in ('basic', 'advanced'):
                        cfg['tavily']['search_depth'] = section_raw['search_depth']

                    raw_accounts = section_raw.get('accounts')
                    used_ids: set[str] = set()
                    if isinstance(raw_accounts, list):
                        loaded = []
                        for idx, item in enumerate(raw_accounts[:MAX_ACCOUNTS_PER_PROVIDER], start=1):
                            if isinstance(item, dict):
                                loaded.append(_normalize_loaded_account(provider, item, used_ids, idx))
                        cfg[provider]['accounts'] = loaded
                    else:
                        legacy = {'id': 'default', 'label': '默认账号', 'enabled': True}
                        for field in ('api_key', 'api_base', 'search_url', 'fetch_url'):
                            if field in section_raw:
                                legacy[field] = section_raw[field]
                        cfg[provider]['accounts'] = [_normalize_loaded_account(provider, legacy, used_ids, 1)]

        # Optional environment fallback when a provider has no configured key in any file account.
        env_map = {
            'tavily': 'NOVA_TAVILY_API_KEY',
            'tinyfish': 'NOVA_TINYFISH_API_KEY',
            'firecrawl': 'NOVA_FIRECRAWL_API_KEY',
        }
        for provider, env_name in env_map.items():
            accounts = cfg[provider]['accounts']
            if include_env and not any(a.get('api_key') for a in accounts):
                env_key = os.environ.get(env_name, '').strip()
                if env_key:
                    if accounts and not accounts[0].get('api_key'):
                        accounts[0]['api_key'] = env_key
                        accounts[0]['key_source'] = 'env'
                    else:
                        acc = _default_account(provider, acc_id='env', label='环境变量')
                        acc['api_key'] = env_key
                        acc['key_source'] = 'env'
                        accounts.append(acc)
            _sync_legacy_mirrors(provider, cfg[provider])

        scope = _config_scope_key(config_dir)
        cfg['_scope'] = scope
        for provider in ACCOUNT_PROVIDERS:
            for acc in cfg[provider]['accounts']:
                acc['_scope'] = scope
                acc['_cooldown_id'] = f"{acc['id']}:{_account_identity_token(provider, acc)}"

        return cfg


def _config_availability_flags(config_dir: Path | str | None) -> tuple[bool, bool]:
    """Return mtime-cached (web_search_enabled, map_provider_enabled) flags."""
    path = _config_path(config_dir)
    if path is None:
        return True, True
    key = str(path)
    try:
        if _is_link_or_reparse(path) or not path.is_file():
            sig = None
        else:
            st = path.stat()
            sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        sig = None
    with _CONFIG_LOCK:
        cached = _ENABLED_CACHE.get(key)
        if cached is not None and cached[0] == sig:
            return cached[1], cached[2]
        cfg = load_web_search_config(config_dir, include_env=False)
        enabled = bool(cfg['enabled'])
        map_enabled = enabled and any(
            bool(cfg[p]['enabled']) and any(bool(a.get('enabled', True)) for a in (cfg[p].get('accounts') or ()))
            for p in MAP_PROVIDERS
        )
        _ENABLED_CACHE[key] = (sig, enabled, map_enabled)
        return enabled, map_enabled


def is_web_search_enabled(config_dir: Path | str | None) -> bool:
    """Fast mtime-cached check for whether web_search.toml has enabled=True."""
    return _config_availability_flags(config_dir)[0]


def is_web_map_enabled(config_dir: Path | str | None) -> bool:
    """Fast mtime-cached check for whether web_search.toml has enabled=True and at least one enabled map provider."""
    return _config_availability_flags(config_dir)[1]


def _sanitize_account_view(provider: str, acc: dict) -> dict:
    cd = _cooldown_info(provider, acc.get('_cooldown_id') or acc['id'], scope=acc.get('_scope'))
    has_key = bool(acc.get('api_key'))
    view = {
        'id': acc['id'],
        'label': acc['label'],
        'enabled': bool(acc['enabled']),
        'has_key': has_key,
        'key_source': acc.get('key_source', 'file' if has_key else 'none'),
        'key_masked': _mask_key(acc.get('api_key', '')),
        'cooldown_reason': cd[0] if cd else None,
        'cooldown_remaining_s': cd[1] if cd else 0,
    }
    if acc.get('endpoint_invalid'):
        view['endpoint_invalid'] = True
    if provider in ('tavily', 'firecrawl'):
        view['api_base'] = acc.get('api_base', DEFAULT_TAVILY_BASE if provider == 'tavily' else DEFAULT_FIRECRAWL_BASE)
    elif provider == 'tinyfish':
        view['search_url'] = acc.get('search_url', DEFAULT_TINYFISH_SEARCH)
        view['fetch_url'] = acc.get('fetch_url', DEFAULT_TINYFISH_FETCH)
    return view


def read_web_search_config(config_dir: Path | str | None) -> dict:
    """Safe sanitized config for Desktop UI / diagnostics (never returns raw API keys or proxy passwords)."""
    with _CONFIG_LOCK:
        cfg = load_web_search_config(config_dir)
        revision = _config_revision_locked(config_dir)
    proxy_view, proxy_has_auth = _mask_proxy_url(cfg.get('proxy', ''))
    out: dict = {
        'enabled': cfg['enabled'],
        'search_order': list(cfg['search_order']),
        'fetch_order': list(cfg['fetch_order']),
        'map_order': list(cfg['map_order']),
        'allow_firecrawl_fallback': cfg['allow_firecrawl_fallback'],
        'proxy': proxy_view,
        'proxy_has_auth': proxy_has_auth,
        'revision': revision,
    }
    for provider in ACCOUNT_PROVIDERS:
        sec = cfg[provider]
        accounts_view = [_sanitize_account_view(provider, acc) for acc in sec['accounts']]
        configured = [a for a in accounts_view if a['has_key']]
        active = [a for a in configured if a['enabled'] and not a['cooldown_reason'] and not a.get('endpoint_invalid')]
        primary = next((a for a in configured if a['enabled']), None) or (accounts_view[0] if accounts_view else None)
        pview: dict = {
            'enabled': bool(sec['enabled']),
            'has_key': bool(configured),
            'key_masked': primary['key_masked'] if primary else '',
            'configured_count': len(configured),
            'active_count': len(active),
            'accounts': accounts_view,
        }
        if provider == 'tavily':
            pview['search_depth'] = sec.get('search_depth', 'basic')
            pview['api_base'] = (primary or {}).get('api_base', DEFAULT_TAVILY_BASE)
        elif provider == 'tinyfish':
            pview['search_url'] = (primary or {}).get('search_url', DEFAULT_TINYFISH_SEARCH)
            pview['fetch_url'] = (primary or {}).get('fetch_url', DEFAULT_TINYFISH_FETCH)
        elif provider == 'firecrawl':
            pview['api_base'] = (primary or {}).get('api_base', DEFAULT_FIRECRAWL_BASE)
        out[provider] = pview
    return out


def _require_bool(value, field: str, default: bool) -> bool:
    if value is None:
        return default
    if type(value) is not bool:
        raise ValueError(f'{field} must be a boolean')
    return value


def _resolve_endpoint_field(item_in: dict, key: str, prev: dict | None, default_val: str, *, field: str) -> str:
    if key in item_in:
        raw = item_in.get(key)
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            return _validate_https_endpoint(default_val, field=field)
        if not isinstance(raw, str):
            raise ValueError(f'Invalid {field}')
        return _validate_https_endpoint(raw.strip(), field=field)
    prev_val = (prev or {}).get(key)
    return _validate_https_endpoint(prev_val or default_val, field=field)


def _merge_accounts(provider: str, section_in: dict, current_accounts: list[dict]) -> list[dict]:
    existing_by_id = {acc['id']: acc for acc in current_accounts}

    def _merge_key(item_in: dict, prev_key: str) -> str:
        if item_in.get('clear_key') is True:
            return ''
        val = item_in.get('api_key')
        if isinstance(val, str) and val.strip():
            return val.strip()
        return prev_key

    def _build_one(item_in: dict, prev: dict | None, used_ids: set[str], idx: int) -> dict:
        acc_id = _sanitize_account_id(item_in.get('id') or (prev['id'] if prev else None), used_ids, idx)
        raw_label = item_in.get('label')
        label = (str(raw_label).strip()[:60] if isinstance(raw_label, str) and raw_label.strip()
                 else (prev['label'] if prev else f'账号 {idx}'))
        enabled_default = prev['enabled'] if prev else True
        enabled = _require_bool(item_in.get('enabled') if 'enabled' in item_in else None,
                                f'{provider}.accounts.enabled', enabled_default)
        out: dict = {
            'id': acc_id,
            'label': label,
            'enabled': enabled,
            'api_key': _merge_key(item_in, prev['api_key'] if prev else ''),
        }
        if provider in ('tavily', 'firecrawl'):
            default_base = DEFAULT_TAVILY_BASE if provider == 'tavily' else DEFAULT_FIRECRAWL_BASE
            out['api_base'] = _resolve_endpoint_field(item_in, 'api_base', prev, default_base,
                                                      field=f'{provider}.api_base')
        elif provider == 'tinyfish':
            out['search_url'] = _resolve_endpoint_field(item_in, 'search_url', prev, DEFAULT_TINYFISH_SEARCH,
                                                        field='tinyfish.search_url')
            out['fetch_url'] = _resolve_endpoint_field(item_in, 'fetch_url', prev, DEFAULT_TINYFISH_FETCH,
                                                       field='tinyfish.fetch_url')
        return out

    if isinstance(section_in.get('accounts'), list):
        raw_list = section_in['accounts']
        if len(raw_list) > MAX_ACCOUNTS_PER_PROVIDER:
            raise ValueError(f'{provider}.accounts exceeds limit ({MAX_ACCOUNTS_PER_PROVIDER})')
        used_ids: set[str] = set()
        merged: list[dict] = []
        for idx, item in enumerate(raw_list, start=1):
            if not isinstance(item, dict):
                raise ValueError(f'Invalid account entry in {provider}.accounts')
            prev = existing_by_id.get(str(item.get('id') or '').strip())
            # Never persist synthetic env-only placeholder accounts if user didn't supply a file key.
            if (prev is None and str(item.get('id') or '').strip() == 'env'
                    and item.get('key_source') == 'env'
                    and not (isinstance(item.get('api_key'), str) and item['api_key'].strip())):
                continue
            merged.append(_build_one(item, prev, used_ids, idx))
        return merged

    legacy_touched = any(k in section_in for k in ('api_key', 'clear_key', 'api_base', 'search_url', 'fetch_url', 'label'))
    if not legacy_touched:
        return [
            {k: v for k, v in a.items() if k not in ('key_source', 'endpoint_invalid') and not k.startswith('_')}
            for a in current_accounts
        ]
    base_list = [dict(a) for a in current_accounts] or [_default_account(provider)]
    used_ids = set()
    first = _build_one(section_in, base_list[0], used_ids, 1)
    rest = []
    for idx, acc in enumerate(base_list[1:], start=2):
        acc_copy = {k: v for k, v in acc.items() if k not in ('key_source', 'endpoint_invalid') and not k.startswith('_')}
        acc_copy['id'] = _sanitize_account_id(acc_copy.get('id'), used_ids, idx)
        rest.append(acc_copy)
    return [first, *rest]


def save_web_search_config(
    config_dir: Path | str,
    payload: dict,
    *,
    expected_revision: str | None = None,
) -> dict:
    """Validate and atomically persist web_search.toml, preserving untouched file keys and never persisting env keys."""
    if not isinstance(payload, dict):
        raise ValueError('Invalid web_search config payload')
    with _CONFIG_LOCK:
        root = checked_directory(config_dir, create=True)
        target = root / CONFIG_FILENAME
        if _is_link_or_reparse(target):
            raise ValueError('web_search.toml cannot be a symlink or reparse point')

        if expected_revision is not None:
            current_revision = _config_revision_locked(root)
            if str(expected_revision) != current_revision:
                raise WebSearchConfigConflictError(
                    '联网搜索配置已被其他操作更新，请刷新最新配置后再保存。'
                )

        current = load_web_search_config(root, include_env=False)

        enabled = _require_bool(payload.get('enabled') if 'enabled' in payload else None, 'enabled', current['enabled'])
        allow_fc = _require_bool(
            payload.get('allow_firecrawl_fallback') if 'allow_firecrawl_fallback' in payload else None,
            'allow_firecrawl_fallback', current['allow_firecrawl_fallback'],
        )
        raw_proxy_in = payload.get('proxy') if 'proxy' in payload else current.get('proxy', '')
        cur_masked, cur_has_auth = _mask_proxy_url(current.get('proxy', ''))
        if cur_has_auth and isinstance(raw_proxy_in, str) and raw_proxy_in.strip() == cur_masked:
            proxy_val = current.get('proxy', '')
        else:
            proxy_val = _normalize_proxy(raw_proxy_in)

        search_order = _normalize_order(payload.get('search_order', current['search_order']),
                                        SEARCH_PROVIDERS, DEFAULT_SEARCH_ORDER)
        fetch_order = _normalize_order(payload.get('fetch_order', current['fetch_order']),
                                       FETCH_PROVIDERS, DEFAULT_FETCH_ORDER)
        map_order = _normalize_order(payload.get('map_order', current['map_order']),
                                     MAP_PROVIDERS, DEFAULT_MAP_ORDER)

        doc = tomlkit.document()
        doc['enabled'] = enabled
        doc['proxy'] = proxy_val
        doc['search_order'] = search_order
        doc['fetch_order'] = fetch_order
        doc['map_order'] = map_order
        doc['allow_firecrawl_fallback'] = allow_fc

        for provider in ACCOUNT_PROVIDERS:
            sec_in = payload.get(provider) if isinstance(payload.get(provider), dict) else {}
            sec_cur = current[provider]
            accounts = _merge_accounts(provider, sec_in, sec_cur['accounts'])

            tbl = tomlkit.table()
            tbl['enabled'] = _require_bool(
                sec_in.get('enabled') if 'enabled' in sec_in else None,
                f'{provider}.enabled', sec_cur['enabled'],
            )
            if provider == 'tavily':
                depth = str(sec_in.get('search_depth') or sec_cur.get('search_depth') or 'basic')
                if depth not in ('basic', 'advanced'):
                    raise ValueError('tavily.search_depth must be basic or advanced')
                tbl['search_depth'] = depth
            if accounts:
                aot = tomlkit.aot()
                for acc in accounts:
                    entry = tomlkit.table()
                    for key, value in acc.items():
                        if key in ('key_source', 'endpoint_invalid') or key.startswith('_'):
                            continue
                        entry[key] = value
                    aot.append(entry)
                tbl['accounts'] = aot
            else:
                tbl['accounts'] = []
            doc[provider] = tbl

        serialized = tomlkit.dumps(doc)
        fd, tmp_name = tempfile.mkstemp(prefix='.web_search_', suffix='.tmp', dir=str(root))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as handle:
                handle.write(serialized)
                handle.flush()
                os.fsync(handle.fileno())
            if os.name != 'nt':
                os.chmod(tmp_path, 0o600)
            for attempt in range(4):
                try:
                    os.replace(tmp_path, target)
                    break
                except PermissionError:
                    if attempt == 3:
                        raise
                    time.sleep(0.03 * (attempt + 1))
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        _ENABLED_CACHE.pop(str(target), None)
        reloaded = load_web_search_config(root, include_env=True)
        scope = reloaded['_scope']
        active_keys = {_cooldown_key('ddg', scope=scope)}
        for provider in ACCOUNT_PROVIDERS:
            for acc in reloaded[provider]['accounts']:
                active_keys.add(_cooldown_key(provider, acc.get('_cooldown_id') or acc['id'], scope=scope))
        _prune_scope_cooldowns(scope, active_keys)
        return read_web_search_config(root)

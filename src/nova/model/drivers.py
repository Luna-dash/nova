"""Finite channel drivers and explicit model discovery.

Only the registered driver is used.  Discovery is an opt-in operation: this
module never reads environment variables and never performs protocol probing.
"""
from dataclasses import dataclass
import json
import socket
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from nova.model.profiles import PROTOCOL_IDS, ModelConfigError


class _RejectRedirects(HTTPRedirectHandler):
    """Never forward discovery credentials through an HTTP redirect."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_PAGES = 32
MAX_MODELS = 1000


class DiscoveryError(RuntimeError):
    """A safe, structured discovery failure (no response body or endpoint)."""

    def __init__(self, message, *, kind='request', retryable=False, retry_after=None):
        super().__init__(message)
        self.kind = kind
        self.retryable = retryable
        self.retry_after = retry_after

    def payload(self):
        result = {'kind': self.kind, 'message': str(self), 'retryable': self.retryable}
        if self.retry_after is not None:
            result['retry_after'] = self.retry_after
        return result


@dataclass(frozen=True)
class DiscoveredModel:
    model_id: str
    name: str
    provider: str | None = None
    protocol: str | None = None
    vision: bool = False
    context_window: int | None = None
    max_tokens: int | None = None

    def payload(self):
        return {
            'model_id': self.model_id,
            'name': self.name,
            'provider': self.provider,
            'protocol': self.protocol,
            'vision': self.vision,
            'context_window': self.context_window,
            'max_tokens': self.max_tokens,
            'source': 'discovery',
        }


def _text(value, field, *, allow_none=True):
    if value is None and allow_none:
        return None
    if not isinstance(value, str) or not value.strip() or any(ord(c) < 32 for c in value):
        raise DiscoveryError(f'catalog field {field} is invalid', kind='format')
    if len(value) > 512:
        raise DiscoveryError(f'catalog field {field} is too long', kind='format')
    return value


def _positive_int(value, field):
    if value is None:
        return None
    if type(value) is not int or value < 1:
        raise DiscoveryError(f'catalog field {field} is invalid', kind='format')
    return value


def _entry(item):
    if not isinstance(item, dict):
        raise DiscoveryError('catalog entries must be objects', kind='format')
    model_id = _text(item.get('id', item.get('model_id')), 'model_id', allow_none=False)
    name = item.get('name', item.get('display_name', model_id))
    name = _text(name, 'name', allow_none=False)
    provider = _text(item.get('provider', item.get('owned_by')), 'provider')
    protocol = item.get('protocol')
    if protocol is not None:
        protocol = _text(protocol, 'protocol')
        if protocol not in PROTOCOL_IDS:
            raise DiscoveryError('catalog protocol is not supported', kind='format')
    vision = item.get('vision', False)
    if type(vision) is not bool:
        raise DiscoveryError('catalog vision value is invalid', kind='format')
    return DiscoveredModel(
        model_id=model_id, name=name, provider=provider, protocol=protocol,
        vision=vision, context_window=_positive_int(item.get('context_window'), 'context_window'),
        max_tokens=_positive_int(item.get('max_tokens'), 'max_tokens'),
    )


def _retry_after(headers):
    value = headers.get('Retry-After') if headers else None
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return None


def _http_error(exc):
    status = exc.code
    if status in (401, 403):
        kind, retryable = 'auth', False
    elif status == 429:
        kind, retryable = 'rate', True
    elif status >= 500:
        kind, retryable = 'server', True
    else:
        kind, retryable = 'http', False
    return DiscoveryError(
        f'channel request failed with HTTP {status}', kind=kind,
        retryable=retryable, retry_after=_retry_after(exc.headers),
    )


def _same_origin(url, origin):
    parts = urlsplit(url)
    return (parts.scheme.lower(), parts.hostname, parts.port or (443 if parts.scheme.lower() == 'https' else 80)) == origin


def _origin(url):
    parts = urlsplit(url)
    return (parts.scheme.lower(), parts.hostname, parts.port or (443 if parts.scheme.lower() == 'https' else 80))


def _next_page(payload, current_url, origin):
    has_more = payload.get('has_more', False)
    if type(has_more) is not bool:
        raise DiscoveryError('catalog pagination flag is invalid', kind='format')
    reference = payload.get('next_url', payload.get('next'))
    cursor = payload.get('next_cursor')
    if reference is not None and cursor is not None:
        raise DiscoveryError('catalog pagination is ambiguous', kind='format')
    if reference is not None:
        reference = _text(reference, 'next_url', allow_none=False)
        if len(reference) > 2048:
            raise DiscoveryError('catalog pagination URL is too long', kind='format')
        target = urljoin(current_url, reference)
        if not _same_origin(target, origin) or urlsplit(target).username or urlsplit(target).password:
            raise DiscoveryError('catalog pagination left the channel origin', kind='format')
        return target
    if cursor is not None:
        cursor = _text(cursor, 'next_cursor', allow_none=False)
        parts = urlsplit(current_url)
        query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
                 if key not in ('after', 'starting_after')]
        query.append(('after', cursor))
        target = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ''))
        if not _same_origin(target, origin):
            raise DiscoveryError('catalog pagination left the channel origin', kind='format')
        return target
    if has_more:
        raise DiscoveryError('catalog pagination is incomplete', kind='format')
    return None


def _read_response(response):
    headers = getattr(response, 'headers', {})
    length = headers.get('Content-Length') if headers else None
    if length is not None:
        try:
            too_large = int(length) > MAX_RESPONSE_BYTES
        except (TypeError, ValueError):
            raise DiscoveryError('catalog response length is invalid', kind='format') from None
        if too_large:
            raise DiscoveryError('catalog response exceeds the size limit', kind='format')
    try:
        body = response.read(MAX_RESPONSE_BYTES + 1)
    except (TimeoutError, socket.timeout):
        raise DiscoveryError('channel response timed out', kind='timeout', retryable=True) from None
    except OSError:
        raise DiscoveryError('channel response could not be read', kind='network', retryable=True) from None
    if len(body) > MAX_RESPONSE_BYTES:
        raise DiscoveryError('catalog response exceeds the size limit', kind='format')
    try:
        return json.loads(body.decode('utf-8'), parse_constant=lambda value: (_ for _ in ()).throw(ValueError()))
    except (UnicodeDecodeError, ValueError, json.JSONDecodeError):
        raise DiscoveryError('catalog response is not valid JSON', kind='format') from None


class OAIModelsDriver:
    """OpenAI-compatible ``GET /models`` discovery, with no SDK implicit behavior."""

    driver_id = 'oai_models'

    def list_models(self, channel, api_key, *, opener=None):
        if not isinstance(api_key, str) or not api_key:
            raise DiscoveryError('channel credential is not configured', kind='auth')
        opener = build_opener(_RejectRedirects()).open if opener is None else opener
        base = channel.base_url.rstrip('/')
        url = base + '/models'
        origin = _origin(url)
        seen_urls = set()
        entries = []
        ids = set()
        for _page in range(MAX_PAGES):
            if url in seen_urls:
                raise DiscoveryError('catalog pagination contains a cycle', kind='format')
            seen_urls.add(url)
            request = Request(url, headers={
                'Accept': 'application/json', 'Authorization': f'Bearer {api_key}',
                'User-Agent': 'nova-model-catalog/1',
            }, method='GET')
            try:
                response = opener(request, timeout=channel.connect_timeout)
                with response:
                    status = getattr(response, 'status', 200)
                    if status is not None and not 200 <= status < 300:
                        raise DiscoveryError(f'channel request failed with HTTP {status}', kind='http')
                    payload = _read_response(response)
            except DiscoveryError:
                raise
            except HTTPError as exc:
                raise _http_error(exc) from None
            except (TimeoutError, socket.timeout):
                raise DiscoveryError('channel request timed out', kind='timeout', retryable=True) from None
            except URLError as exc:
                if isinstance(exc.reason, (TimeoutError, socket.timeout)):
                    raise DiscoveryError('channel request timed out', kind='timeout', retryable=True) from None
                raise DiscoveryError('channel network request failed', kind='network', retryable=True) from None
            except OSError:
                raise DiscoveryError('channel network request failed', kind='network', retryable=True) from None
            if not isinstance(payload, dict) or not isinstance(payload.get('data'), list):
                raise DiscoveryError('catalog response must contain a data array', kind='format')
            page_entries = [_entry(item) for item in payload['data']]
            if len(entries) + len(page_entries) > MAX_MODELS:
                raise DiscoveryError('catalog contains too many models', kind='format')
            for entry in page_entries:
                if entry.model_id in ids:
                    raise DiscoveryError('catalog contains duplicate model IDs', kind='format')
                ids.add(entry.model_id)
                entries.append(entry)
            url = _next_page(payload, url, origin)
            if url is None:
                return tuple(entries)
        raise DiscoveryError('catalog pagination exceeds the page limit', kind='format')


DRIVERS = {'oai_models': OAIModelsDriver()}


def get_driver(driver_id):
    """Return a statically registered driver; never import a configured name."""
    try:
        return DRIVERS[driver_id]
    except (KeyError, TypeError):
        raise ModelConfigError(f'unsupported channel driver: {driver_id}') from None


def discover(channel, api_key, *, opener=None):
    return get_driver(channel.driver).list_models(channel, api_key, opener=opener)


def _cancellable_stdlib_fetch(url: str, headers: dict[str, str], timeout: float, cancel_token: object) -> tuple[int, dict[str, str], bytes]:
    """Raw socket-first HTTP(S) GET so CancelToken.cancel() aborts TCP SYN, TLS handshake, and body reads."""
    import contextlib
    import http.client
    import ssl

    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme not in ('http', 'https') or not parts.hostname:
        raise DiscoveryError('channel URL scheme is invalid', kind='request')
    host = parts.hostname
    port = parts.port or (443 if scheme == 'https' else 80)
    target = parts.path or '/'
    if parts.query:
        target = f'{target}?{parts.query}'

    if cancel_token is not None and getattr(cancel_token, 'is_cancelled', False):
        raise DiscoveryError('channel discovery cancelled', kind='cancelled', retryable=False)

    raw_sock: socket.socket | None = None
    unsub = None
    conn: http.client.HTTPConnection | None = None
    try:
        infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
        if not infos:
            raise DiscoveryError('channel host could not be resolved', kind='network', retryable=True)
        last_err: BaseException | None = None
        connected_sock: socket.socket | None = None
        for family, socktype, proto, _canon, sockaddr in infos:
            if cancel_token is not None and getattr(cancel_token, 'is_cancelled', False):
                raise DiscoveryError('channel discovery cancelled', kind='cancelled', retryable=False)
            sock = socket.socket(family, socktype, proto)
            sock.settimeout(timeout)
            raw_sock = sock
            if cancel_token is not None and hasattr(cancel_token, 'on_cancel'):
                def _abort_sock(s=sock):
                    with contextlib.suppress(OSError):
                        s.close()
                unsub = cancel_token.on_cancel(_abort_sock)
            try:
                sock.connect(sockaddr)
                if scheme == 'https':
                    ctx = ssl.create_default_context()
                    sock = ctx.wrap_socket(sock, server_hostname=host)
                    raw_sock = sock
                    if cancel_token is not None and hasattr(cancel_token, 'on_cancel'):
                        if unsub is not None:
                            unsub()
                        def _abort_tls(s=sock):
                            with contextlib.suppress(OSError):
                                s.close()
                        unsub = cancel_token.on_cancel(_abort_tls)
                connected_sock = sock
                break
            except (TimeoutError, socket.timeout) as exc:
                last_err = exc
                if unsub is not None:
                    unsub()
                    unsub = None
                with contextlib.suppress(OSError):
                    sock.close()
            except OSError as exc:
                last_err = exc
                if unsub is not None:
                    unsub()
                    unsub = None
                with contextlib.suppress(OSError):
                    sock.close()
                if cancel_token is not None and getattr(cancel_token, 'is_cancelled', False):
                    raise DiscoveryError('channel discovery cancelled', kind='cancelled', retryable=False) from None
        if connected_sock is None:
            if isinstance(last_err, (TimeoutError, socket.timeout)):
                raise DiscoveryError('channel request timed out', kind='timeout', retryable=True) from None
            raise DiscoveryError('channel network request failed', kind='network', retryable=True) from None

        conn = http.client.HTTPSConnection(host, port, timeout=timeout) if scheme == 'https' else http.client.HTTPConnection(host, port, timeout=timeout)
        conn.sock = connected_sock
        conn.request('GET', target, headers=headers)
        resp = conn.getresponse()
        status = resp.status
        resp_headers = {k: v for k, v in resp.getheaders()}
        if 300 <= status < 400:
            raise DiscoveryError(f'channel request failed with HTTP {status}', kind='http')
        cl = resp_headers.get('Content-Length') or resp_headers.get('content-length')
        if cl is not None:
            try:
                if int(cl) > MAX_RESPONSE_BYTES:
                    raise DiscoveryError('catalog response exceeds the size limit', kind='format')
            except ValueError:
                raise DiscoveryError('catalog response length is invalid', kind='format') from None
        chunks: list[bytes] = []
        total = 0
        while True:
            if cancel_token is not None and getattr(cancel_token, 'is_cancelled', False):
                raise DiscoveryError('channel discovery cancelled', kind='cancelled', retryable=False)
            part = resp.read(32768)
            if not part:
                break
            total += len(part)
            if total > MAX_RESPONSE_BYTES:
                raise DiscoveryError('catalog response exceeds the size limit', kind='format')
            chunks.append(part)
        return status, resp_headers, b''.join(chunks)
    except DiscoveryError:
        raise
    except (TimeoutError, socket.timeout):
        if cancel_token is not None and getattr(cancel_token, 'is_cancelled', False):
            raise DiscoveryError('channel discovery cancelled', kind='cancelled', retryable=False) from None
        raise DiscoveryError('channel request timed out', kind='timeout', retryable=True) from None
    except OSError:
        if cancel_token is not None and getattr(cancel_token, 'is_cancelled', False):
            raise DiscoveryError('channel discovery cancelled', kind='cancelled', retryable=False) from None
        raise DiscoveryError('channel network request failed', kind='network', retryable=True) from None
    finally:
        if unsub is not None:
            with contextlib.suppress(Exception):
                unsub()
        if conn is not None:
            with contextlib.suppress(OSError):
                conn.close()
        elif raw_sock is not None:
            with contextlib.suppress(OSError):
                raw_sock.close()


async def discover_cancellable(channel, api_key, *, cancel_token=None, on_progress=None):
    """Async cancellable model discovery preserving no-redirect and same-origin pagination guards."""
    import asyncio
    import contextlib

    get_driver(channel.driver)
    if not isinstance(api_key, str) or not api_key:
        raise DiscoveryError('channel credential is not configured', kind='auth')

    base = channel.base_url.rstrip('/')
    url = base + '/models'
    origin = _origin(url)
    seen_urls: set[str] = set()
    entries: list[DiscoveredModel] = []
    ids: set[str] = set()
    headers = {
        'Accept': 'application/json',
        'Authorization': f'Bearer {api_key}',
        'User-Agent': 'nova-model-catalog/1',
    }
    timeout = float(getattr(channel, 'connect_timeout', 15.0) or 15.0)

    async def _emit(stage: str, page: int, count: int) -> None:
        if on_progress is not None:
            res = on_progress({'stage': stage, 'page': page, 'count': count})
            if asyncio.iscoroutine(res):
                await res

    try:
        import httpx  # type: ignore
    except ImportError:
        httpx = None

    if httpx is not None:
        httpx_timeout = httpx.Timeout(timeout, connect=timeout, read=timeout)
        async with httpx.AsyncClient(follow_redirects=False, timeout=httpx_timeout) as client:
            for page_idx in range(1, MAX_PAGES + 1):
                if cancel_token is not None and getattr(cancel_token, 'is_cancelled', False):
                    raise DiscoveryError('channel discovery cancelled', kind='cancelled', retryable=False)
                if url in seen_urls:
                    raise DiscoveryError('catalog pagination contains a cycle', kind='format')
                seen_urls.add(url)
                await _emit('connecting' if page_idx == 1 else 'fetching', page_idx, len(entries))
                req_task = asyncio.create_task(client.get(url, headers=headers))
                unsub = cancel_token.bind_task(req_task) if cancel_token is not None and hasattr(cancel_token, 'bind_task') else None
                try:
                    resp = await req_task
                except asyncio.CancelledError:
                    if cancel_token is not None and getattr(cancel_token, 'is_cancelled', False):
                        raise DiscoveryError('channel discovery cancelled', kind='cancelled', retryable=False) from None
                    raise
                except httpx.TimeoutException:
                    raise DiscoveryError('channel request timed out', kind='timeout', retryable=True) from None
                except httpx.HTTPError:
                    raise DiscoveryError('channel network request failed', kind='network', retryable=True) from None
                finally:
                    if unsub is not None:
                        with contextlib.suppress(Exception):
                            unsub()
                status = resp.status_code
                if not 200 <= status < 300:
                    if status in (401, 403):
                        raise DiscoveryError(f'channel request failed with HTTP {status}', kind='auth', retryable=False)
                    if status == 429:
                        raise DiscoveryError(
                            f'channel request failed with HTTP {status}',
                            kind='rate',
                            retryable=True,
                            retry_after=_retry_after(resp.headers),
                        )
                    if status >= 500:
                        raise DiscoveryError(f'channel request failed with HTTP {status}', kind='server', retryable=True)
                    raise DiscoveryError(f'channel request failed with HTTP {status}', kind='http', retryable=False)
                raw_body = resp.content
                if len(raw_body) > MAX_RESPONSE_BYTES:
                    raise DiscoveryError('catalog response exceeds the size limit', kind='format')
                try:
                    payload = json.loads(
                        raw_body.decode('utf-8'),
                        parse_constant=lambda value: (_ for _ in ()).throw(ValueError()),
                    )
                except (UnicodeDecodeError, ValueError, json.JSONDecodeError):
                    raise DiscoveryError('catalog response is not valid JSON', kind='format') from None
                if not isinstance(payload, dict) or not isinstance(payload.get('data'), list):
                    raise DiscoveryError('catalog response must contain a data array', kind='format')
                page_entries = [_entry(item) for item in payload['data']]
                if len(entries) + len(page_entries) > MAX_MODELS:
                    raise DiscoveryError('catalog contains too many models', kind='format')
                for entry in page_entries:
                    if entry.model_id in ids:
                        raise DiscoveryError('catalog contains duplicate model IDs', kind='format')
                    ids.add(entry.model_id)
                    entries.append(entry)
                url = _next_page(payload, url, origin)
                if url is None:
                    return tuple(entries)
        raise DiscoveryError('catalog pagination exceeds the page limit', kind='format')

    # Stdlib cancellable socket fallback when optional httpx is not installed.
    for page_idx in range(1, MAX_PAGES + 1):
        if cancel_token is not None and getattr(cancel_token, 'is_cancelled', False):
            raise DiscoveryError('channel discovery cancelled', kind='cancelled', retryable=False)
        if url in seen_urls:
            raise DiscoveryError('catalog pagination contains a cycle', kind='format')
        seen_urls.add(url)
        await _emit('connecting' if page_idx == 1 else 'fetching', page_idx, len(entries))
        status, resp_headers, raw_body = await asyncio.to_thread(
            _cancellable_stdlib_fetch, url, headers, timeout, cancel_token
        )
        if not 200 <= status < 300:
            if status in (401, 403):
                raise DiscoveryError(f'channel request failed with HTTP {status}', kind='auth', retryable=False)
            if status == 429:
                raise DiscoveryError(
                    f'channel request failed with HTTP {status}',
                    kind='rate',
                    retryable=True,
                    retry_after=_retry_after(resp_headers),
                )
            if status >= 500:
                raise DiscoveryError(f'channel request failed with HTTP {status}', kind='server', retryable=True)
            raise DiscoveryError(f'channel request failed with HTTP {status}', kind='http', retryable=False)
        try:
            payload = json.loads(
                raw_body.decode('utf-8'),
                parse_constant=lambda value: (_ for _ in ()).throw(ValueError()),
            )
        except (UnicodeDecodeError, ValueError, json.JSONDecodeError):
            raise DiscoveryError('catalog response is not valid JSON', kind='format') from None
        if not isinstance(payload, dict) or not isinstance(payload.get('data'), list):
            raise DiscoveryError('catalog response must contain a data array', kind='format')
        page_entries = [_entry(item) for item in payload['data']]
        if len(entries) + len(page_entries) > MAX_MODELS:
            raise DiscoveryError('catalog contains too many models', kind='format')
        for entry in page_entries:
            if entry.model_id in ids:
                raise DiscoveryError('catalog contains duplicate model IDs', kind='format')
            ids.add(entry.model_id)
            entries.append(entry)
        url = _next_page(payload, url, origin)
        if url is None:
            return tuple(entries)
    raise DiscoveryError('catalog pagination exceeds the page limit', kind='format')

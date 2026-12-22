"""Proxy-friendly HTTP/HTTPS transport with non-ASCII URL encoding, bounded gzip, and cancellation."""
from __future__ import annotations

import http.client
import json
import ssl
import time
from urllib.parse import quote, urljoin, urlsplit
import zlib

from nova.tools.web_research.config import (
    MAX_HTTP_BYTES,
    MAX_REDIRECTS,
    USER_AGENT,
    _redact_secrets,
    _resolve_proxy,
    _validate_fetch_url,
)

_DEFAULT_SSL_CONTEXT = ssl.create_default_context()
_CHUNK_SIZE = 65536


class RequestCancelledError(RuntimeError):
    """Raised when a web request is interrupted by cancellation or total deadline."""


def _remaining_timeout(step_timeout: float, deadline: float | None, cancel_event=None) -> float:
    if cancel_event is not None and cancel_event.is_set():
        raise RequestCancelledError('cancelled')
    if deadline is None:
        return step_timeout
    rem = deadline - time.monotonic()
    if rem <= 0:
        raise TimeoutError('web_request_deadline_exceeded')
    return min(step_timeout, max(1.0, rem))


def _encode_http_target(parsed) -> tuple[str, str, int, str]:
    """Return (ascii_host, host_header, port, encoded_path_query) safe for http.client & SNI."""
    raw_host = parsed.hostname or ''
    if ':' in raw_host:
        ascii_host = raw_host
        host_for_hdr = f'[{raw_host}]'
    else:
        try:
            ascii_host = raw_host.encode('idna').decode('ascii')
        except UnicodeError as exc:
            raise ValueError(f'Invalid hostname: {raw_host}') from exc
        host_for_hdr = ascii_host
    port = parsed.port or (443 if parsed.scheme == 'https' else 80)
    host_header = f'{host_for_hdr}:{port}' if parsed.port else host_for_hdr
    path = quote(parsed.path or '/', safe="/:@!$&'()*+,;=-._~%")
    if parsed.query:
        path += '?' + quote(parsed.query, safe="=&/:@!$'()*+,;=-._~%?")
    return ascii_host, host_header, port, path


def _decompress_bounded(raw: bytes, content_encoding: str, max_bytes: int) -> bytes:
    enc = (content_encoding or '').split(',', 1)[0].strip().lower()
    if not enc or enc == 'identity' or not raw:
        return raw[:max_bytes]
    if enc in ('gzip', 'x-gzip', 'deflate'):
        wbits = (16 + zlib.MAX_WBITS) if enc in ('gzip', 'x-gzip') else zlib.MAX_WBITS
        for mode_wbits in ((wbits,) if enc != 'deflate' else (zlib.MAX_WBITS, -zlib.MAX_WBITS)):
            try:
                decomp = zlib.decompressobj(mode_wbits)
                out = bytearray()
                pos = 0
                while pos < len(raw) and len(out) < max_bytes:
                    piece = raw[pos:pos + _CHUNK_SIZE]
                    pos += _CHUNK_SIZE
                    out.extend(decomp.decompress(piece, max_bytes - len(out)))
                    if decomp.unconsumed_tail:
                        break
                if len(out) < max_bytes:
                    out.extend(decomp.flush(max_bytes - len(out)))
                return bytes(out[:max_bytes])
            except zlib.error:
                continue
    return raw[:max_bytes]


def _http_request(
    url: str,
    *,
    method: str = 'GET',
    headers: dict[str, str] | None = None,
    json_body: dict | None = None,
    timeout: float = 20.0,
    max_bytes: int = MAX_HTTP_BYTES,
    follow_redirects: bool = True,
    proxy: str | None = None,
    reject_local_literal: bool = False,
    cancel_event=None,
    deadline: float | None = None,
) -> tuple[int, dict[str, str], bytes, str]:
    """Proxy-friendly HTTP/HTTPS client with safe redirects, CJK/IDN/IPv6 support, and bounded reads."""
    current = _validate_fetch_url(url, reject_local_literal=reject_local_literal)
    req_headers = {
        'User-Agent': USER_AGENT,
        'Accept-Encoding': 'gzip, deflate',
        **(headers or {}),
    }
    body_bytes: bytes | None = None
    if json_body is not None:
        body_bytes = json.dumps(json_body, ensure_ascii=False).encode('utf-8')
        req_headers.setdefault('Content-Type', 'application/json')
        req_headers.setdefault('Accept', 'application/json')

    active_proxy = _resolve_proxy(proxy, target_url=current)

    if active_proxy:
        try:
            import httpx
        except ImportError as exc:
            raise RuntimeError('Proxy mode requires httpx (install: pip install "nova-agent[native]")') from exc
        if active_proxy.lower().startswith(('socks5://', 'socks5h://')):
            try:
                import socksio  # noqa: F401
            except ImportError as exc:
                raise RuntimeError('SOCKS5 proxy requires socksio (install: pip install socksio)') from exc

        req_timeout = _remaining_timeout(timeout, deadline, cancel_event)
        try:
            with httpx.Client(
                proxy=active_proxy,
                timeout=httpx.Timeout(req_timeout, connect=min(10.0, req_timeout)),
                follow_redirects=False,
                trust_env=False,
            ) as client:
                for _ in range(MAX_REDIRECTS + 1):
                    _remaining_timeout(timeout, deadline, cancel_event)
                    with client.stream(method, current, content=body_bytes, headers=req_headers) as resp:
                        status = resp.status_code
                        resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                        if follow_redirects and status in (301, 302, 303, 307, 308) and 'location' in resp_headers:
                            nxt = urljoin(current, resp_headers['location'])
                            req_headers = {k: v for k, v in req_headers.items()
                                           if k.lower() not in ('authorization', 'x-api-key', 'cookie')}
                            if status in (301, 302, 303) and method != 'GET':
                                method = 'GET'
                                body_bytes = None
                            current = _validate_fetch_url(nxt, reject_local_literal=reject_local_literal)
                            continue
                        chunks: list[bytes] = []
                        total = 0
                        for chunk in resp.iter_bytes(chunk_size=_CHUNK_SIZE):
                            if cancel_event is not None and cancel_event.is_set():
                                raise RequestCancelledError('cancelled')
                            if deadline is not None and time.monotonic() > deadline:
                                raise TimeoutError('web_request_deadline_exceeded')
                            if total + len(chunk) > max_bytes:
                                chunks.append(chunk[:max_bytes - total])
                                total = max_bytes
                                break
                            chunks.append(chunk)
                            total += len(chunk)
                        return status, resp_headers, b''.join(chunks), current
        except RequestCancelledError:
            raise
        except Exception as exc:
            safe_msg = _redact_secrets(str(exc))
            if safe_msg != str(exc):
                raise RuntimeError(safe_msg) from None
            raise
        raise ValueError('too_many_redirects')

    # Direct transport (seamlessly handles OS routing / TUN Fake-IP / CJK / IDN / IPv6).
    for _ in range(MAX_REDIRECTS + 1):
        step_to = _remaining_timeout(timeout, deadline, cancel_event)
        parsed = urlsplit(current)
        ascii_host, host_header, port, path = _encode_http_target(parsed)
        conn: http.client.HTTPConnection | None = None
        try:
            if parsed.scheme == 'https':
                conn = http.client.HTTPSConnection(ascii_host, port, timeout=step_to, context=_DEFAULT_SSL_CONTEXT)
            else:
                conn = http.client.HTTPConnection(ascii_host, port, timeout=step_to)
            send_headers = dict(req_headers)
            send_headers['Host'] = host_header
            conn.request(method, path, body=body_bytes, headers=send_headers)
            resp = conn.getresponse()
            status = resp.status
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            if follow_redirects and status in (301, 302, 303, 307, 308) and 'location' in resp_headers:
                resp.read(1024)
                nxt = urljoin(current, resp_headers['location'])
                req_headers = {k: v for k, v in req_headers.items()
                               if k.lower() not in ('authorization', 'x-api-key', 'cookie')}
                if status in (301, 302, 303) and method != 'GET':
                    method = 'GET'
                    body_bytes = None
                current = _validate_fetch_url(nxt, reject_local_literal=reject_local_literal)
                continue
            buf = bytearray()
            read_cap = max_bytes + 1
            while len(buf) < read_cap:
                if cancel_event is not None and cancel_event.is_set():
                    raise RequestCancelledError('cancelled')
                if deadline is not None and time.monotonic() > deadline:
                    raise TimeoutError('web_request_deadline_exceeded')
                chunk = resp.read(min(_CHUNK_SIZE, read_cap - len(buf)))
                if not chunk:
                    break
                buf.extend(chunk)
            data = _decompress_bounded(bytes(buf), resp_headers.get('content-encoding', ''), max_bytes)
            return status, resp_headers, data, current
        finally:
            if conn is not None:
                try:
                    conn.close()
                except OSError:
                    pass
    raise ValueError('too_many_redirects')

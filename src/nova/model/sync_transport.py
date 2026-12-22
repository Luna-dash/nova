"""Direct HTTPS transport, read retries, and strict PUT readback verification for NVMS1 sync."""
from __future__ import annotations

from dataclasses import dataclass
import datetime as dt
import json
import time
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    import httpx

from nova.model.sync_diff import (
    ModelSyncError,
    derive_storage_key,
    parse_container,
    sha256_hex,
)

_TRANSIENT_HTTP = frozenset({408, 429, 500, 502, 503, 504})
_READ_DELAYS = (1.0, 2.0)


@dataclass(slots=True)
class RemoteSnapshot:
    exists: bool
    not_modified: bool = False
    etag: str | None = None
    container: bytes | None = None
    meta: dict[str, Any] | None = None
    plain: bytes | None = None
    request_id: str | None = None
    origin: str | None = None
    latency_ms: int = 0


def _require_httpx():
    try:
        import httpx as _httpx
        return _httpx
    except ModuleNotFoundError as exc:
        raise ModelSyncError(
            'sync_dependency_missing',
            '模型云同步需要 httpx 依赖，请安装 nova-agent[native] 或 httpx',
            http_status=503,
        ) from exc


def _norm_etag(value: str | None) -> str:
    if not value:
        return ''
    s = value.strip()
    if s.startswith('W/'):
        s = s[2:].strip()
    if len(s) >= 2 and s.startswith('"') and s.endswith('"'):
        s = s[1:-1]
    return s


def _response_diag(resp: httpx.Response) -> tuple[str | None, str | None]:
    req_id = resp.headers.get('X-Request-ID') or resp.headers.get('x-request-id')
    remote_code: str | None = None
    content = resp.content or b''
    if content.lstrip().startswith(b'{'):
        try:
            payload = json.loads(content.decode('utf-8'))
            if isinstance(payload, dict) and isinstance(payload.get('code'), str):
                remote_code = payload['code']
        except Exception:
            pass
    return (str(req_id) if req_id else None), remote_code


def _transport_error(exc: Exception) -> ModelSyncError:
    _httpx = _require_httpx()
    msg = str(exc)
    if 'SSL' in msg or 'CERTIFICATE' in msg.upper() or 'TLS' in msg.upper():
        return ModelSyncError('sync_tls_error', 'TLS 连接校验失败，请检查系统时间或证书', http_status=502)
    if isinstance(exc, _httpx.TimeoutException):
        return ModelSyncError('sync_timeout', '同步请求超时', http_status=504, retryable=True)
    if isinstance(exc, (_httpx.ConnectError, _httpx.ReadError, _httpx.WriteError, _httpx.RemoteProtocolError)):
        return ModelSyncError('sync_network_error', '同步连接中断或响应未接收完整', http_status=502, retryable=True)
    return ModelSyncError('sync_network_error', '同步网络请求失败', http_status=502)


class SyncHttpTransport:
    """Stateless direct HTTPS client wrapper (zero proxy interference, retry on read, strict PUT)."""

    def __init__(
        self,
        *,
        http_client_factory: Callable[[float], httpx.Client] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        self._http_client_factory = http_client_factory or (
            lambda timeout: _require_httpx().Client(trust_env=False, follow_redirects=False, timeout=timeout)
        )
        self._sleep = sleep_fn or time.sleep

    def open_client(self, timeout: float):
        return self._http_client_factory(timeout)

    def get_with_retry(
        self,
        client: httpx.Client,
        url: str,
        *,
        headers: dict[str, str],
        phase: str,
    ) -> httpx.Response:
        _httpx = _require_httpx()
        for attempt in range(1, len(_READ_DELAYS) + 2):
            try:
                resp = client.get(url, headers=headers)
                if resp.status_code in (200, 304, 404):
                    return resp
                req_id, remote_code = _response_diag(resp)
                failure = ModelSyncError(
                    'sync_http_error',
                    f'同步服务返回 HTTP {resp.status_code}',
                    http_status=502,
                    retryable=resp.status_code in _TRANSIENT_HTTP,
                    request_id=req_id,
                    remote_code=remote_code,
                )
            except _httpx.HTTPError as exc:
                failure = _transport_error(exc)
            if not failure.retryable or attempt > len(_READ_DELAYS):
                suffix = f'（共尝试 {attempt} 次）' if attempt > 1 else ''
                raise ModelSyncError(
                    failure.code,
                    f'{phase}：{failure.message}{suffix}',
                    http_status=failure.http_status,
                    retryable=failure.retryable,
                    request_id=failure.request_id,
                    remote_code=failure.remote_code,
                ) from None
            self._sleep(_READ_DELAYS[attempt - 1])
        raise AssertionError('unreachable')

    def probe_endpoint(self, base_url: str, *, timeout: float = 12.0) -> tuple[int, str | None, str | None]:
        probe_url = f"{base_url.rstrip('/')}/{'0' * 32}"
        started = time.perf_counter()
        with self._http_client_factory(timeout) as client:
            resp = self.get_with_retry(
                client,
                probe_url,
                headers={'User-Agent': 'NOVA-model-sync/1.0', 'Cache-Control': 'no-cache'},
                phase='连接测试',
            )
        latency_ms = int((time.perf_counter() - started) * 1000)
        origin = resp.headers.get('X-MyKey-Origin') or resp.headers.get('x-mykey-origin')
        req_id = resp.headers.get('X-Request-ID') or resp.headers.get('x-request-id')
        return latency_ms, origin, req_id

    def fetch_container(
        self,
        base_url: str,
        passphrase: str,
        *,
        if_none_match: str | None = None,
        timeout: float = 12.0,
    ) -> tuple[RemoteSnapshot, dict[str, Any] | None]:
        storage_key = derive_storage_key(passphrase)
        url = f"{base_url.rstrip('/')}/{storage_key}"
        headers = {
            'User-Agent': 'NOVA-model-sync/1.0',
            'Cache-Control': 'no-cache',
            'Accept': 'application/octet-stream',
        }
        if if_none_match:
            headers['If-None-Match'] = f'"{_norm_etag(if_none_match)}"'

        started = time.perf_counter()
        with self._http_client_factory(timeout) as client:
            resp = self.get_with_retry(client, url, headers=headers, phase='读取云端配置')
        latency_ms = int((time.perf_counter() - started) * 1000)

        req_id = resp.headers.get('X-Request-ID') or resp.headers.get('x-request-id')
        origin = resp.headers.get('X-MyKey-Origin') or resp.headers.get('x-mykey-origin')
        etag = _norm_etag(resp.headers.get('ETag') or resp.headers.get('etag'))

        if resp.status_code == 304:
            return (
                RemoteSnapshot(
                    exists=True,
                    not_modified=True,
                    etag=etag or _norm_etag(if_none_match),
                    request_id=req_id,
                    origin=origin,
                    latency_ms=latency_ms,
                ),
                None,
            )
        if resp.status_code == 404:
            return (
                RemoteSnapshot(
                    exists=False,
                    request_id=req_id,
                    origin=origin,
                    latency_ms=latency_ms,
                ),
                None,
            )

        container = resp.content
        if not etag:
            etag = sha256_hex(container)
        try:
            meta, plain = parse_container(passphrase, container)
        except ValueError as exc:
            raise ModelSyncError(
                'sync_decrypt_failed',
                f'未能解密云端配置：{exc}',
                http_status=400,
                request_id=req_id,
            ) from None

        remote_sha = meta.get('source_sha256')
        if not isinstance(remote_sha, str) or sha256_hex(plain) != remote_sha:
            raise ModelSyncError(
                'sync_decrypt_failed',
                '云端明文校验和与元数据不一致，已拒绝使用',
                http_status=400,
                request_id=req_id,
            )

        observation = {
            'etag': etag,
            'source_sha256': remote_sha,
            'version': int(meta.get('version', 0)),
            'size': meta.get('size'),
            'ts': meta.get('ts'),
            'device': meta.get('device'),
            'client': meta.get('client'),
            'checked_at': dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat().replace('+00:00', 'Z'),
        }
        snapshot = RemoteSnapshot(
            exists=True,
            not_modified=False,
            etag=etag,
            container=container,
            meta=meta,
            plain=plain,
            request_id=req_id,
            origin=origin,
            latency_ms=latency_ms,
        )
        return snapshot, observation

    def put_container_with_readback(
        self,
        client: httpx.Client,
        url: str,
        container: bytes,
        *,
        write_token: str,
        current_etag: str | None,
        cur_status_code: int,
        force: bool,
        get_headers: dict[str, str],
        retries: int,
    ) -> tuple[bool, str | None]:
        """Execute conditional PUT and verify remote digest via readback when unconfirmed.

        Returns ``(confirmed, observation_note)`` where ``confirmed=False`` indicates the server
        returned 2xx without an immediately matching readback ETag (pending confirmation).
        Raises ``ModelSyncError`` on auth/conflict/size/uncertain failures.
        """
        put_headers = {
            'User-Agent': 'NOVA-model-sync/1.0',
            'Content-Type': 'application/octet-stream',
            'Authorization': f'Bearer {write_token}',
        }
        if not force:
            if current_etag:
                put_headers['If-Match'] = f'"{current_etag}"'
            elif cur_status_code == 404:
                put_headers['If-None-Match'] = '*'

        want = sha256_hex(container)
        write_uncertain: str | None = None
        put_req_id: str | None = None
        put_confirmed = False

        _httpx = _require_httpx()
        try:
            put_resp = client.put(url, content=container, headers=put_headers)
        except _httpx.HTTPError as exc:
            err = _transport_error(exc)
            if err.code == 'sync_tls_error':
                raise err from None
            write_uncertain = err.message
        else:
            put_req_id, put_remote_code = _response_diag(put_resp)
            status = put_resp.status_code
            if status in (401, 403):
                raise ModelSyncError(
                    'sync_auth_failed',
                    f'上传口令认证失败（HTTP {status}），请确认「设置 → 模型同步」中的高级上传口令与服务端一致',
                    http_status=403,
                    request_id=put_req_id,
                    remote_code=put_remote_code,
                )
            if status == 412:
                raise ModelSyncError(
                    'sync_conflict',
                    '云端配置已被其他设备抢先更新（HTTP 412），请先对比差异后再决定是否覆盖',
                    http_status=409,
                    request_id=put_req_id,
                    remote_code=put_remote_code or 'conflict',
                )
            if status == 413:
                raise ModelSyncError(
                    'sync_container_too_large',
                    '服务端拒绝接收：请求体超过 1 MiB 上限',
                    http_status=413,
                    request_id=put_req_id,
                    remote_code=put_remote_code,
                )
            if status == 408 or 500 <= status < 600:
                write_uncertain = f'同步服务返回 HTTP {status}'
            elif not 200 <= status < 300:
                raise ModelSyncError(
                    'sync_upload_failed',
                    f'云端未确认接收上传：HTTP {status}',
                    http_status=502,
                    request_id=put_req_id,
                    remote_code=put_remote_code,
                )
            else:
                resp_etag = _norm_etag(put_resp.headers.get('ETag') or put_resp.headers.get('etag'))
                if not resp_etag and (put_resp.content or b'').lstrip().startswith(b'{'):
                    try:
                        body_json = json.loads(put_resp.content.decode('utf-8'))
                        if isinstance(body_json, dict) and isinstance(body_json.get('etag'), str):
                            resp_etag = _norm_etag(body_json['etag'])
                    except Exception:
                        pass
                if resp_etag == want:
                    put_confirmed = True

        if put_confirmed:
            return True, None

        verified = False
        last_observation = '尚未回读'
        delays = (0.5, 1.0, 2.0, 4.0) if not write_uncertain else (1.0, 2.0, 4.0, 8.0)
        attempts = max(1, min(int(retries), len(delays)))
        last_attempt = 0
        for attempt in range(attempts):
            last_attempt = attempt
            try:
                vresp = client.get(url, headers=get_headers)
                if vresp.status_code == 200:
                    if sha256_hex(vresp.content) == want:
                        verified = True
                        break
                    last_observation = f'HTTP 200，回读内容尚未匹配（{len(vresp.content)} B）'
                else:
                    last_observation = f'HTTP {vresp.status_code}'
                    if vresp.status_code != 404 and vresp.status_code not in _TRANSIENT_HTTP:
                        break
            except _httpx.HTTPError as exc:
                verr = _transport_error(exc)
                last_observation = verr.message
                if not verr.retryable:
                    break
            if attempt + 1 < attempts:
                self._sleep(delays[attempt])

        if verified:
            return True, None

        obs = f'回读 {last_attempt + 1} 次，最后结果：{last_observation}'
        if write_uncertain:
            raise ModelSyncError(
                'sync_write_unconfirmed',
                f'上传写入结果未知：{write_uncertain}；{obs}。请勿立即重复上传，请先点「对比云端」核对。',
                http_status=502,
                request_id=put_req_id,
            )
        return False, obs

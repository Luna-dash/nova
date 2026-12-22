"""NovaLink Protocol v3 transport adapter for NOVA Bridge v2 (HTTP RPC, direct WS stream RPC, and event bridge).

Zero modifications required in novalink-server / novalink-agent / novalink-client:
- GET  /api/bridge/query/<op>?args=<base64url>   (ETag + X-NovaLink-Cache when cache_scope declared)
- POST /api/bridge/query/<op>                    (long-args query fallback; ALWAYS X-NovaLink-Invalidate: noop)
- POST /api/bridge/call/<op>                     (mutation RPC; Idempotency-Key + X-NovaLink-Owner + scoped invalidates;
                                                  ALL uncommitted/error responses return X-NovaLink-Invalidate: noop)
- WS   /stream/bridge-rpc?share=0                (direct non-shared bidirectional stream RPC for remote read-only stream ops)
- DomainEventBus -> NovaLink /v1/events          (strict topic <= 40 chars, dict payload <= 8192 B, workload scoped)
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import hashlib
import json
import re
from typing import Any, Awaitable, Callable
from urllib.parse import parse_qs, urlsplit

from nova.bridge.cancel import CancelToken
from nova.bridge.errors import (
    BRIDGE_ACCESS_DENIED,
    BRIDGE_CANCELLED,
    BRIDGE_CONCURRENCY_LIMIT,
    BRIDGE_DUPLICATE_INFLIGHT,
    BRIDGE_IDEMPOTENCY_CONFLICT,
    BRIDGE_INTERNAL,
    BRIDGE_INVALID_ARGS,
    BRIDGE_OUTPUT_DRIFT,
    BRIDGE_TIMEOUT,
    BRIDGE_TRANSPORT_CLOSED,
    BRIDGE_UNKNOWN_OP,
    FEATURE_DISABLED,
    MODELS_NOT_FOUND,
    MODELS_PROBE_RATE_LIMITED,
    MODELS_PROBE_TIMEOUT,
    MODELS_PROBE_UNREACHABLE,
    MODELS_REFERENCED_IN_USE,
    MODELS_REVISION_CONFLICT,
    SESSION_BUSY,
    SESSION_COMPACTING,
    SESSION_DELETED,
    SESSION_GLOBAL_BUSY,
    SESSION_NOT_FOUND,
    NovaError,
    normalize_error,
)
from nova.bridge.events import DomainEvent
from nova.bridge.registry import OpSpec, Principal, TopicSpec

try:
    from novalink_agent import StreamHandle, WorkloadRequest, WorkloadResponse
except ImportError:  # pragma: no cover - allows importing adapter helpers without novalink-agent installed
    StreamHandle = Any  # type: ignore[misc,assignment]
    WorkloadRequest = Any  # type: ignore[misc,assignment]
    WorkloadResponse = Any  # type: ignore[misc,assignment]

BRIDGE_HTTP_PREFIX = '/api/bridge/'
BRIDGE_STREAM_PATH = '/stream/bridge-rpc'

_QUERY_PATH_RE = re.compile(r'^/api/bridge/query/([a-z][a-z0-9_]*\.[a-z][a-z0-9_]*)$')
_CALL_PATH_RE = re.compile(r'^/api/bridge/call/([a-z][a-z0-9_]*\.[a-z][a-z0-9_]*)$')
_SAFE_SCOPE_RE = re.compile(r'^[A-Za-z0-9._:/-]{1,128}$')
_SAFE_PLACEHOLDER_VAL_RE = re.compile(r'^[A-Za-z0-9._:-]{1,64}$')
_NL_TOPIC_RE = re.compile(r'^[a-z0-9][a-z0-9._:-]{0,39}$')
_NL_EVENT_RE = re.compile(r'^[a-z0-9][a-z0-9._:-]{0,63}$')
_PLACEHOLDER_RE = re.compile(r'\{([a-zA-Z0-9_]+)\}')

MAX_BRIDGE_BODY_BYTES = 1_500_000
MAX_QUERY_B64_CHARS = 4096
MAX_IDEMPOTENCY_KEY_LEN = 128
MIN_REMOTE_TIMEOUT_MS = 1_000
MAX_REMOTE_TIMEOUT_MS = 115_000

MAX_WS_CONCURRENT_STREAMS = 8
MAX_WS_UPSTREAM_CHARS = 65_536
MAX_WS_DOWNSTREAM_FRAME_BYTES = 256 * 1024
MAX_NL_EVENT_DATA_BYTES = 8192

_ERROR_HTTP_STATUS: dict[str, int] = {
    BRIDGE_INVALID_ARGS: 400,
    BRIDGE_ACCESS_DENIED: 403,
    FEATURE_DISABLED: 403,
    BRIDGE_UNKNOWN_OP: 404,
    SESSION_NOT_FOUND: 404,
    SESSION_DELETED: 404,
    MODELS_NOT_FOUND: 404,
    MODELS_REVISION_CONFLICT: 409,
    MODELS_REFERENCED_IN_USE: 409,
    BRIDGE_IDEMPOTENCY_CONFLICT: 409,
    BRIDGE_DUPLICATE_INFLIGHT: 409,
    BRIDGE_CANCELLED: 409,
    SESSION_BUSY: 409,
    SESSION_COMPACTING: 409,
    SESSION_GLOBAL_BUSY: 409,
    BRIDGE_CONCURRENCY_LIMIT: 429,
    MODELS_PROBE_RATE_LIMITED: 429,
    MODELS_PROBE_UNREACHABLE: 502,
    BRIDGE_TRANSPORT_CLOSED: 503,
    BRIDGE_TIMEOUT: 504,
    MODELS_PROBE_TIMEOUT: 504,
    BRIDGE_OUTPUT_DRIFT: 500,
    BRIDGE_INTERNAL: 500,
}


def http_status_for_error(err: NovaError) -> int:
    if isinstance(err.http_status, int) and 400 <= err.http_status <= 599:
        return err.http_status
    return _ERROR_HTTP_STATUS.get(err.code, 500)


def _header(headers: dict[str, str] | None, name: str) -> str | None:
    if not headers:
        return None
    target = name.lower()
    for key, val in headers.items():
        if str(key).lower() == target:
            return str(val)
    return None


def _etag_matches(if_none_match: str | None, etag: str) -> bool:
    if not if_none_match or not etag:
        return False
    norm = etag.removeprefix('W/').strip()
    for part in if_none_match.split(','):
        token = part.strip()
        if token == '*' or token == etag or token.removeprefix('W/').strip() == norm:
            return True
    return False


def _clamp_remote_timeout(raw_ms: Any, fallback_ms: int) -> int:
    if raw_ms is None:
        base = fallback_ms
    else:
        try:
            base = int(raw_ms)
        except (TypeError, ValueError):
            base = fallback_ms
    return max(MIN_REMOTE_TIMEOUT_MS, min(base, MAX_REMOTE_TIMEOUT_MS))


def _expand_scope_template(template: str, args: dict[str, Any], result: Any = None) -> str | None:
    """Expand optional {field} placeholders safely; return None if unexpanded or invalid."""
    if not template:
        return None
    if template == '*':
        return '*'

    def _lookup(key: str) -> str | None:
        val = args.get(key)
        if val is None and isinstance(result, dict):
            val = result.get(key)
            if val is None and key == 'session' and isinstance(result.get('session'), dict):
                val = result['session'].get('id')
        if isinstance(val, str) and _SAFE_PLACEHOLDER_VAL_RE.fullmatch(val):
            return val
        return None

    missing = False

    def _repl(match: re.Match[str]) -> str:
        nonlocal missing
        found = _lookup(match.group(1))
        if found is None:
            missing = True
            return ''
        return found

    expanded = _PLACEHOLDER_RE.sub(_repl, template)
    if missing or '{' in expanded or '}' in expanded:
        return None
    if not _SAFE_SCOPE_RE.fullmatch(expanded):
        return None
    return expanded


def _resolve_invalidates(spec: OpSpec, args: dict[str, Any], result: Any) -> str:
    tokens: list[str] = []
    seen: set[str] = set()
    for raw in spec.invalidates:
        expanded = _expand_scope_template(raw, args, result)
        if expanded and expanded not in seen:
            seen.add(expanded)
            tokens.append(expanded)
    return ', '.join(tokens) if tokens else 'noop'


def _decode_query_args(query_string: str) -> dict[str, Any]:
    if not query_string:
        return {}
    qs = parse_qs(query_string, keep_blank_values=True)
    raw_list = qs.get('args')
    if not raw_list:
        return {}
    raw_b64 = str(raw_list[0]).strip()
    if not raw_b64:
        return {}
    if len(raw_b64) > MAX_QUERY_B64_CHARS:
        raise NovaError(BRIDGE_INVALID_ARGS, '查询参数超出长度限制，请改用 POST 查询', retryable=False)
    padded = raw_b64 + ('=' * (-len(raw_b64) % 4))
    try:
        decoded = base64.urlsafe_b64decode(padded.encode('ascii'))
        parsed = json.loads(decoded.decode('utf-8'))
    except (UnicodeEncodeError, UnicodeDecodeError, ValueError, binascii.Error) as exc:
        raise NovaError(BRIDGE_INVALID_ARGS, f'查询参数解码失败：{exc}', retryable=False) from None
    if not isinstance(parsed, dict):
        raise NovaError(BRIDGE_INVALID_ARGS, '查询参数必须是 JSON 对象', retryable=False)
    return parsed


async def _read_json_body(req: WorkloadRequest) -> dict[str, Any]:
    if req.body_chunks is not None:
        buf = bytearray()
        async for chunk in req.body_chunks:
            if chunk:
                buf.extend(chunk)
                if len(buf) > MAX_BRIDGE_BODY_BYTES:
                    raise NovaError(BRIDGE_INVALID_ARGS, '请求体超出 1.5MB 限制', retryable=False, http_status=413)
        raw = bytes(buf)
    else:
        raw = req.body_bytes or b''
        if len(raw) > MAX_BRIDGE_BODY_BYTES:
            raise NovaError(BRIDGE_INVALID_ARGS, '请求体超出 1.5MB 限制', retryable=False, http_status=413)
    if not raw.strip():
        return {}
    try:
        parsed = json.loads(raw.decode('utf-8'))
    except (UnicodeDecodeError, ValueError) as exc:
        raise NovaError(BRIDGE_INVALID_ARGS, f'无效的 JSON 请求体：{exc}', retryable=False) from None
    if not isinstance(parsed, dict):
        raise NovaError(BRIDGE_INVALID_ARGS, '请求体必须是 JSON 对象', retryable=False)
    return parsed


def _json_response(
    payload: dict[str, Any],
    *,
    status: int = 200,
    headers: dict[str, str] | None = None,
) -> WorkloadResponse:
    body = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    hdrs: dict[str, str] = {'Content-Type': 'application/json; charset=utf-8'}
    if headers:
        hdrs.update(headers)
    return WorkloadResponse(status=status, headers=hdrs, body=body)


def _error_response(
    err: NovaError,
    *,
    preserve_cache: bool,
) -> WorkloadResponse:
    hdrs: dict[str, str] = {}
    if preserve_cache:
        hdrs['X-NovaLink-Invalidate'] = 'noop'
    return _json_response(
        {'ok': False, 'error': err.to_dict()},
        status=http_status_for_error(err),
        headers=hdrs,
    )


def _match_topic_spec(registry: Any, topic: str) -> TopicSpec | None:
    topics = getattr(registry, 'topics', None) or {}
    if topic in topics:
        return topics[topic]
    for pattern, spec in topics.items():
        if pattern.endswith('.*') and topic.startswith(pattern[:-1]):
            return spec
    return None


def _sanitize_nl_ident(raw: str, max_len: int, fallback: str) -> str:
    cleaned = re.sub(r'[^a-z0-9._:-]+', '_', raw.lower()).strip('._:-')
    if not cleaned:
        return fallback
    cleaned = cleaned[:max_len]
    if not cleaned[0].isalnum():
        cleaned = f'n{cleaned}'[:max_len]
    return cleaned


def _bound_event_data(data: dict[str, Any], *, session_id: str | None = None) -> dict[str, Any]:
    """Ensure event data dict strictly fits NovaLink's 8192-byte control event limit."""
    def _size(obj: dict[str, Any]) -> int:
        return len(json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))

    if _size(data) <= MAX_NL_EVENT_DATA_BYTES:
        return data

    # Strip bulky transient fields first (e.g. live streaming previews) while preserving identifiers.
    pruned = {k: v for k, v in data.items() if k not in ('live', 'subagent_live', 'messages', 'calls')}
    pruned['truncated'] = True
    if session_id and 'session_id' not in pruned:
        pruned['session_id'] = session_id
    if _size(pruned) <= MAX_NL_EVENT_DATA_BYTES:
        return pruned

    compact: dict[str, Any] = {'truncated': True}
    if session_id:
        compact['session_id'] = session_id
    for key in ('reason', 'revision', 'cursor', 'state', 'session'):
        val = data.get(key)
        if isinstance(val, (str, int, float, bool)):
            compact[key] = val if not isinstance(val, str) else val[:256]
    return compact


def format_novalink_event(
    registry: Any,
    ev: DomainEvent,
    *,
    workload_id: str = 'nova',
) -> dict[str, Any] | None:
    """Convert a DomainEvent into a NovaLink-valid control event envelope, or None if desktop-only."""
    spec = _match_topic_spec(registry, ev.topic)
    if spec is None or 'remote' not in spec.surfaces:
        return None

    session_id: str | None = None
    if ev.topic.startswith('session.'):
        session_id = ev.topic.split('.', 1)[1]
        nl_topic = spec.novalink_topic or 'session'
    else:
        nl_topic = spec.novalink_topic or _sanitize_nl_ident(ev.topic, 40, 'bridge')

    if not _NL_TOPIC_RE.fullmatch(nl_topic):
        nl_topic = _sanitize_nl_ident(nl_topic, 40, 'bridge')

    nl_event = _sanitize_nl_ident(f'{nl_topic}.{ev.event}', 64, 'bridge.updated')
    if not _NL_EVENT_RE.fullmatch(nl_event):
        nl_event = 'bridge.updated'

    raw_data = dict(ev.payload) if isinstance(ev.payload, dict) else {'value': ev.payload}
    if session_id and 'session_id' not in raw_data:
        raw_data['session_id'] = session_id
    if 'bridge_topic' not in raw_data:
        raw_data['bridge_topic'] = ev.topic
    bounded = _bound_event_data(raw_data, session_id=session_id)

    invalidate = [
        tok for tok in (ev.invalidate or ())
        if isinstance(tok, str) and (tok == '*' or _SAFE_SCOPE_RE.fullmatch(tok))
    ]
    out: dict[str, Any] = {
        'topic': nl_topic,
        'event': nl_event,
        'workload': workload_id,
        'data': bounded,
        'seq': int(ev.seq),
    }
    if invalidate:
        out['invalidate'] = invalidate
    return out


class NovaLinkBridgeAdapter:
    """Adapts NOVA's BridgeRuntime onto NovaLink Protocol v3 HTTP + direct WS transport."""

    def __init__(self, bridge: Any, *, workload_id: str = 'nova') -> None:
        self.bridge = bridge
        self.workload_id = workload_id

    @staticmethod
    def can_handle_http(path: str) -> bool:
        return urlsplit(path).path.startswith(BRIDGE_HTTP_PREFIX)

    @staticmethod
    def can_handle_stream(path: str) -> bool:
        return urlsplit(path).path == BRIDGE_STREAM_PATH

    async def handle_http(self, req: WorkloadRequest) -> WorkloadResponse:
        """Handle /api/bridge/* with absolute top-level error containment so cache is never wiped."""
        method = str(req.method or 'GET').upper()
        preserve_cache = method not in ('GET', 'HEAD')
        try:
            return await self._dispatch_http(req, method)
        except NovaError as exc:
            return _error_response(exc, preserve_cache=preserve_cache)
        except Exception as exc:
            return _error_response(normalize_error(exc), preserve_cache=preserve_cache)

    async def _dispatch_http(self, req: WorkloadRequest, method: str) -> WorkloadResponse:
        parsed = urlsplit(req.path)
        clean_path = parsed.path
        runtime = getattr(self.bridge, 'bridge_runtime', None)
        registry = getattr(self.bridge, 'bridge_registry', None)
        if runtime is None or registry is None:
            raise NovaError(BRIDGE_TRANSPORT_CLOSED, 'NOVA Bridge 运行时尚未就绪', retryable=True)

        owner_raw = _header(req.headers, 'X-NovaLink-Owner') or _header(req.headers, 'X-Nova-Owner') or ''
        owner = owner_raw.strip() or None
        principal = Principal(surface='remote', owner=owner, client='novalink')

        m_query = _QUERY_PATH_RE.fullmatch(clean_path)
        if m_query:
            op = m_query.group(1)
            entry = registry.get_op(op)
            if entry is None:
                raise NovaError(BRIDGE_UNKNOWN_OP, f'未知操作：{op}', retryable=False)
            _, spec, _ = entry
            if spec.kind != 'query':
                raise NovaError(
                    BRIDGE_INVALID_ARGS,
                    f'操作 {op} 不是只读查询，请通过 /api/bridge/call/{op} 调用',
                    retryable=False,
                    http_status=405,
                )
            if method == 'GET':
                args = _decode_query_args(parsed.query)
                timeout_ms = _clamp_remote_timeout(None, spec.timeout_ms)
                result = await runtime.call(op, args, principal=principal, timeout_ms=timeout_ms)
                payload = {'ok': True, 'result': result}
                body = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
                hdrs: dict[str, str] = {'Content-Type': 'application/json; charset=utf-8'}
                if spec.cache_scope:
                    scope = _expand_scope_template(spec.cache_scope, args, result)
                    if scope and scope != 'noop':
                        etag = f'"{hashlib.sha256(body).hexdigest()[:32]}"'
                        cache_hdr = f'scope={scope}; ttl={max(1, int(spec.cache_ttl))}'
                        hdrs['ETag'] = etag
                        hdrs['X-NovaLink-Cache'] = cache_hdr
                        if _etag_matches(_header(req.headers, 'If-None-Match'), etag):
                            return WorkloadResponse(
                                status=304,
                                headers={'ETag': etag, 'X-NovaLink-Cache': cache_hdr},
                                body=b'',
                            )
                return WorkloadResponse(status=200, headers=hdrs, body=body)

            if method == 'POST':
                args = await _read_json_body(req)
                timeout_ms = _clamp_remote_timeout(None, spec.timeout_ms)
                result = await runtime.call(op, args, principal=principal, timeout_ms=timeout_ms)
                # CRITICAL: POST /api/bridge/query/* MUST always emit X-NovaLink-Invalidate: noop!
                return _json_response(
                    {'ok': True, 'result': result},
                    status=200,
                    headers={'X-NovaLink-Invalidate': 'noop'},
                )

            raise NovaError(BRIDGE_INVALID_ARGS, f'不支持的查询方法：{method}', retryable=False, http_status=405)

        m_call = _CALL_PATH_RE.fullmatch(clean_path)
        if m_call:
            if method != 'POST':
                raise NovaError(BRIDGE_INVALID_ARGS, '写操作必须使用 POST 方法', retryable=False, http_status=405)
            op = m_call.group(1)
            entry = registry.get_op(op)
            if entry is None:
                raise NovaError(BRIDGE_UNKNOWN_OP, f'未知操作：{op}', retryable=False)
            _, spec, _ = entry
            if spec.kind != 'mutation':
                raise NovaError(
                    BRIDGE_INVALID_ARGS,
                    f'操作 {op} 不是写操作，请改用对应查询或流式接口',
                    retryable=False,
                    http_status=405,
                )

            # Enforce standard Idempotency-Key (NovaLink relay_http.py whitelists Idempotency-Key, not X-Idempotency-Key).
            if _header(req.headers, 'X-Idempotency-Key') and not _header(req.headers, 'Idempotency-Key'):
                raise NovaError(
                    BRIDGE_INVALID_ARGS,
                    '请使用标准 Idempotency-Key 请求头（不要使用 X-Idempotency-Key）',
                    retryable=False,
                )
            idem_raw = _header(req.headers, 'Idempotency-Key')
            idempotency_key: str | None = None
            if idem_raw is not None:
                cleaned = idem_raw.strip()
                if not cleaned or len(cleaned) > MAX_IDEMPOTENCY_KEY_LEN:
                    raise NovaError(BRIDGE_INVALID_ARGS, 'Idempotency-Key 长度无效（需 1..128 字符）', retryable=False)
                idempotency_key = cleaned

            args = await _read_json_body(req)
            timeout_ms = _clamp_remote_timeout(None, spec.timeout_ms)
            result = await runtime.call(
                op,
                args,
                principal=principal,
                idempotency_key=idempotency_key,
                timeout_ms=timeout_ms,
            )
            inv_hdr = _resolve_invalidates(spec, args, result)
            return _json_response(
                {'ok': True, 'result': result},
                status=200,
                headers={'X-NovaLink-Invalidate': inv_hdr},
            )

        raise NovaError(BRIDGE_UNKNOWN_OP, f'未知的 Bridge 路径：{clean_path}', retryable=False, http_status=404)

    async def open_stream(
        self,
        path: str,
        on_downstream_msg: Callable[[str | bytes], Awaitable[None]],
        on_downstream_close: Callable[[str | None], Awaitable[None]],
    ) -> StreamHandle:
        """Open a direct, non-shared bidirectional WebSocket for remote read-only stream RPCs."""
        parsed = urlsplit(path)
        if parsed.path != BRIDGE_STREAM_PATH:
            raise ValueError(f'Unsupported bridge stream path: {path}')
        qs = parse_qs(parsed.query, keep_blank_values=True)
        if 'mode' in qs or 'after' in qs:
            raise ValueError('Bridge RPC stream forbids multiplexed mode/after query parameters')
        share_vals = [str(v).strip().lower() for v in (qs.get('share') or ())]
        if not share_vals or share_vals[0] not in ('0', 'false', 'no'):
            raise ValueError('Bridge RPC stream requires explicit share=0')

        runtime = getattr(self.bridge, 'bridge_runtime', None)
        registry = getattr(self.bridge, 'bridge_registry', None)
        if runtime is None or registry is None:
            raise RuntimeError('NOVA Bridge runtime unavailable')

        active_tasks: dict[str, asyncio.Task[Any]] = {}
        active_tokens: dict[str, CancelToken] = {}
        send_lock = asyncio.Lock()
        closed = False

        async def _send_frame(frame: dict[str, Any]) -> bool:
            if closed:
                return False
            encoded = json.dumps(frame, ensure_ascii=False, separators=(',', ':'))
            if len(encoded.encode('utf-8')) > MAX_WS_DOWNSTREAM_FRAME_BYTES:
                return False
            async with send_lock:
                if closed:
                    return False
                await on_downstream_msg(encoded)
            return True

        async def _send_stream_error(req_id: str, err: NovaError) -> None:
            with contextlib.suppress(Exception):
                await _send_frame({
                    'v': 2,
                    'kind': 'stream_end',
                    'id': req_id,
                    'ok': False,
                    'error': err.to_dict(),
                })

        async def _run_stream(
            req_id: str,
            op: str,
            args: dict[str, Any],
            timeout_ms: int,
            token: CancelToken,
        ) -> None:
            chunk_seq = 0
            try:
                principal = Principal(surface='remote', owner=None, client='novalink')
                async for chunk in runtime.stream(
                    op,
                    args,
                    principal=principal,
                    cancel_token=token,
                    timeout_ms=timeout_ms,
                ):
                    if closed or token.is_cancelled:
                        break
                    chunk_seq += 1
                    frame = {
                        'v': 2,
                        'kind': 'stream_chunk',
                        'id': req_id,
                        'chunk_seq': chunk_seq,
                        'data': chunk,
                    }
                    ok = await _send_frame(frame)
                    if not ok:
                        if not closed:
                            await _send_stream_error(
                                req_id,
                                NovaError(BRIDGE_OUTPUT_DRIFT, '流式帧超过 256 KiB 上限', retryable=False),
                            )
                        return
                    # Yield cooperatively so downstream drains cleanly without tripping 128-slot 1013 limit.
                    if chunk_seq % 4 == 0:
                        await asyncio.sleep(0)

                if not closed:
                    await _send_frame({
                        'v': 2,
                        'kind': 'stream_end',
                        'id': req_id,
                        'ok': True,
                        'result': None,
                    })
            except asyncio.CancelledError:
                if not closed:
                    await _send_stream_error(
                        req_id,
                        NovaError(BRIDGE_CANCELLED, '流式操作已取消', retryable=False),
                    )
            except NovaError as exc:
                if not closed:
                    await _send_stream_error(req_id, exc)
            except Exception as exc:
                if not closed:
                    await _send_stream_error(req_id, normalize_error(exc))
            finally:
                active_tasks.pop(req_id, None)
                active_tokens.pop(req_id, None)
                token.dispose()

        async def send_upstream(raw_text: str) -> None:
            if closed or not isinstance(raw_text, str):
                return
            if len(raw_text) > MAX_WS_UPSTREAM_CHARS:
                return
            try:
                frame = json.loads(raw_text)
            except ValueError:
                return
            if not isinstance(frame, dict) or frame.get('v') != 2:
                return
            kind = frame.get('kind')
            req_id = frame.get('id')
            if not isinstance(req_id, str) or not req_id or len(req_id) > 128:
                return

            if kind == 'stream_cancel':
                tok = active_tokens.get(req_id)
                if tok is not None:
                    tok.cancel(str(frame.get('reason') or 'client_cancelled'))
                task = active_tasks.get(req_id)
                if task is not None and not task.done():
                    task.cancel()
                return

            if kind != 'stream_open':
                return

            op = frame.get('op')
            if not isinstance(op, str) or not op:
                await _send_stream_error(req_id, NovaError(BRIDGE_INVALID_ARGS, '缺少流式操作名 op', retryable=False))
                return
            raw_args = frame.get('args', {})
            if not isinstance(raw_args, dict):
                await _send_stream_error(req_id, NovaError(BRIDGE_INVALID_ARGS, 'args 必须是对象', retryable=False))
                return
            if req_id in active_tasks:
                await _send_stream_error(
                    req_id,
                    NovaError(BRIDGE_DUPLICATE_INFLIGHT, f'重复流编号：{req_id}', retryable=False),
                )
                return
            if len(active_tasks) >= MAX_WS_CONCURRENT_STREAMS:
                await _send_stream_error(
                    req_id,
                    NovaError(BRIDGE_CONCURRENCY_LIMIT, '单连接并发流已达上限（8 路）', retryable=True),
                )
                return

            entry = registry.get_op(op)
            if entry is None:
                await _send_stream_error(req_id, NovaError(BRIDGE_UNKNOWN_OP, f'未知操作：{op}', retryable=False))
                return
            _, spec, _ = entry
            if spec.kind != 'stream':
                await _send_stream_error(
                    req_id,
                    NovaError(BRIDGE_INVALID_ARGS, f'操作 {op} 不是流式操作', retryable=False),
                )
                return
            if 'remote' not in spec.access.surfaces or spec.effective_require_owner_on_remote:
                await _send_stream_error(
                    req_id,
                    NovaError(BRIDGE_ACCESS_DENIED, f'远程流式通道不允许调用 {op}', retryable=False),
                )
                return

            timeout_ms = _clamp_remote_timeout(frame.get('timeout_ms'), spec.timeout_ms)
            token = CancelToken()
            active_tokens[req_id] = token
            task = asyncio.create_task(_run_stream(req_id, op, raw_args, timeout_ms, token))
            active_tasks[req_id] = task

        async def close_stream() -> None:
            nonlocal closed
            if closed:
                return
            closed = True
            for tok in list(active_tokens.values()):
                tok.cancel('stream_closed')
            tasks = list(active_tasks.values())
            for task in tasks:
                if not task.done():
                    task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            active_tasks.clear()
            active_tokens.clear()
            with contextlib.suppress(Exception):
                await on_downstream_close('closed')

        return StreamHandle(
            send_upstream=send_upstream,
            close=close_stream,
            delivery_mode=None,
            shareable=False,
        )

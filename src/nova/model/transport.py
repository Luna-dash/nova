"""Shared transport primitives, HTTP error classification and client construction for all 3 protocols."""
from __future__ import annotations

from hashlib import sha256
import json
import math
import re
from urllib.parse import urlsplit

from nova.core.errors import ModelError
from nova.model.retry import retry_after

RETRYABLE_STATUS_CODES = frozenset({
    408, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524, 529,
})

DEFAULT_POOL_MAX_CONNECTIONS = 32
DEFAULT_POOL_MAX_KEEPALIVE = 16
DEFAULT_POOL_KEEPALIVE_EXPIRY = 30.0


def validate_transport_config(model, timeout, read_timeout, max_tokens, *, require_max_tokens: bool = False):
    """Validate common adapter configuration invariants without network/credential access."""
    bad_timeout = (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
                   or not math.isfinite(timeout) or timeout <= 0)
    bad_read = (isinstance(read_timeout, bool) or not isinstance(read_timeout, (int, float))
                or not math.isfinite(read_timeout) or read_timeout <= 0)
    bad_model = not isinstance(model, str) or not model.strip()
    if require_max_tokens:
        if bad_model or bad_timeout or bad_read or type(max_tokens) is not int or max_tokens <= 0:
            raise ValueError('Anthropic requires a positive max_tokens limit')
        return
    if (bad_model or bad_timeout or bad_read
            or (max_tokens is not None and (type(max_tokens) is not int or max_tokens <= 0))):
        raise ValueError('Invalid model configuration')


_LONE_SURROGATE_RE = re.compile(r'[\ud800-\udfff]')
_ANTHROPIC_TOOL_ID_RE = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
_NON_ANTHROPIC_TOOL_ID_CHAR = re.compile(r'[^A-Za-z0-9_-]')


def sanitize_surrogates(value: str) -> str:
    """Replace unpaired UTF-16 surrogates so strict upstream JSON parsers never 400."""
    return _LONE_SURROGATE_RE.sub('\ufffd', value) if isinstance(value, str) else value


def sanitize_tool_call_id(call_id: str, *, protocol: str,
                          mapping: dict[str, str], used: set[str]) -> str:
    """Deterministically map foreign tool_call_ids to target protocol constraints.

    Already-valid IDs pass through untouched (preserving prompt caches). Invalid or
    oversized IDs (e.g. from cross-protocol fallback) are mapped consistently across
    assistant tool calls and their paired tool results.
    """
    if not isinstance(call_id, str):
        call_id = str(call_id or '')
    cached = mapping.get(call_id)
    if cached is not None:
        return cached

    candidate = call_id
    if protocol == 'anthropic_messages':
        if not _ANTHROPIC_TOOL_ID_RE.fullmatch(candidate):
            cleaned = _NON_ANTHROPIC_TOOL_ID_CHAR.sub('_', candidate) or 'call'
            if len(cleaned) > 64:
                digest = sha256(call_id.encode('utf-8', 'surrogatepass')).hexdigest()[:8]
                cleaned = f'{cleaned[:55]}_{digest}'
            candidate = cleaned
    elif protocol == 'oai_chat':
        if '|' in candidate:
            head = candidate.split('|', 1)[0]
            if head:
                candidate = head
        if not candidate:
            candidate = 'call'
        if len(candidate) > 40:
            digest = sha256(call_id.encode('utf-8', 'surrogatepass')).hexdigest()[:8]
            candidate = f'{candidate[:31]}_{digest}'
    elif protocol == 'oai_responses':
        if '|' in candidate:
            head = candidate.split('|', 1)[0]
            if head:
                candidate = head
        if not candidate:
            candidate = 'call'
        if len(candidate) > 64:
            digest = sha256(call_id.encode('utf-8', 'surrogatepass')).hexdigest()[:8]
            candidate = f'{candidate[:55]}_{digest}'

    if candidate in used and candidate != call_id:
        max_len = 40 if protocol == 'oai_chat' else 64
        counter = 2
        base = candidate
        while True:
            suffix = f'_{counter}'
            trial = f'{base[:max_len - len(suffix)]}{suffix}'
            if trial not in used:
                candidate = trial
                break
            counter += 1
    used.add(candidate)
    mapping[call_id] = candidate
    return candidate


def encode(value) -> str:
    """Serialize JSON strictly without NaN/Infinity."""
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def parse_arguments(raw):
    """Parse tool-call JSON arguments strictly (object only, no duplicate keys or non-finite numbers)."""
    def pairs(items):
        obj = {}
        for key, value in items:
            if key in obj:
                raise ValueError('Duplicate JSON key')
            obj[key] = value
        return obj

    def constant(value):
        raise ValueError('Non-finite JSON number')

    try:
        args = json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)
        if not isinstance(args, dict):
            raise ValueError('Tool arguments must be a JSON object')
        # Overflowing exponents are also non-finite, including nested numbers.
        encode(args)
        return args, None
    except (ValueError, TypeError, RecursionError) as exc:
        return {}, f'Invalid tool arguments: {exc}'[:2000]


def resolve_result_view(value):
    """Keep the default wire format dependency-free; extensions are opt-in."""
    if value is None or value == 'off':
        return 'off'
    from nova.model.tool_result_view import resolve_tool_result_view
    return resolve_tool_result_view(value)


def result_view_mode(value):
    if value == 'off':
        return 'off'
    from nova.model.tool_result_view import tool_result_view_mode
    return tool_result_view_mode(value)


def prompt_cache_key(session_id: str) -> str:
    """Derive a stable, opaque prompt_cache_key from durable session_id."""
    return 'nova-' + sha256(session_id.encode('utf-8')).hexdigest()[:48]


def endpoint_origin(url: str | None, *, default_host: str = '') -> str:
    """Return scheme://host:port without userinfo, query, path or credentials."""
    raw = str(url or '')
    if raw.endswith('$') and len(raw) > 1:
        raw = raw[:-1]
    endpoint = urlsplit(raw)
    scheme = endpoint.scheme or 'https'
    host = endpoint.hostname or default_host
    port = endpoint.port or (443 if scheme == 'https' else 80)
    return f'{scheme}://{host}:{port}'


def resolve_endpoint_url(base_url: str, path: str) -> str:
    """Resolve an endpoint URL; trailing '$' sends to the exact URL verbatim."""
    if base_url.endswith('$') and len(base_url) > 1:
        return base_url[:-1]
    return base_url.rstrip('/') + '/' + path.lstrip('/')


def auth_header_for_key(key: str, *, mode: str = 'x-api-key',
                        default_header: str = 'x-api-key') -> tuple[str, str]:
    """Select x-api-key vs Bearer auth header for native Anthropic and compatible relays."""
    if mode == 'bearer':
        return 'Authorization', f'Bearer {key}'
    if mode == 'auto':
        if key.startswith('sk-ant-') and not key.startswith('sk-ant-oat'):
            return default_header, key
        return 'Authorization', f'Bearer {key}'
    return default_header, key


def make_httpx_client(*, timeout=None, follow_redirects: bool = False):
    """Build a bounded httpx.AsyncClient enforcing NOVA's no-redirect credential boundary."""
    import httpx
    limits = httpx.Limits(
        max_connections=DEFAULT_POOL_MAX_CONNECTIONS,
        max_keepalive_connections=DEFAULT_POOL_MAX_KEEPALIVE,
        keepalive_expiry=DEFAULT_POOL_KEEPALIVE_EXPIRY,
    )
    kwargs = {'follow_redirects': follow_redirects, 'limits': limits}
    if timeout is not None:
        kwargs['timeout'] = timeout
    try:
        return httpx.AsyncClient(**kwargs)
    except (ImportError, ValueError) as exc:
        raise ModelError(
            f'Model HTTP client initialization failed ({type(exc).__name__})',
            category='connection',
            retryable=False,
        ) from None


def make_openai_client(config):
    """Build an owned AsyncOpenAI client with follow_redirects=False and uniform pool limits."""
    import httpx
    from openai import AsyncOpenAI
    from nova.model.credentials import read_credential
    key = read_credential(config)
    timeout = httpx.Timeout(config.read_timeout, connect=config.timeout)
    http_client = make_httpx_client(timeout=timeout, follow_redirects=False)
    try:
        return AsyncOpenAI(
            api_key=key,
            base_url=config.base_url,
            timeout=timeout,
            max_retries=0,
            http_client=http_client,
        )
    except Exception:
        # Release the local client reference before unwinding so traceback frames do not pin its SSL handle.
        del http_client
        raise


_EFFORT_FIELD_MARKERS = ('reasoning_effort', 'output_config', 'effort', 'enable_thinking', 'thinking')
_EFFORT_REJECT_MARKERS = (
    'unsupported', 'not supported', 'does not support', 'invalid', 'unknown',
    'unrecognized', 'unexpected', 'not allowed', '始终思考',
)
_OUTPUT_LIMIT_FIELD_MARKERS = ('max_tokens', 'max_completion_tokens', 'max_output_tokens')
_OUTPUT_LIMIT_REJECT_MARKERS = (
    'exceed', 'at most', 'maximum', 'less than', '<=', 'too large', 'invalid', 'range', 'must be',
)
_OUTPUT_LIMIT_CAP_RE = re.compile(
    r'(?:at most|maximum(?: of| is|:)?|<=|less than or equal to|max(?:_output|_completion)?_tokens[^\d]{1,20}(?:is|of|to|<=)?)\s*(\d{4,6})',
    re.IGNORECASE,
)


def is_effort_rejection(status: int | None, *error_parts) -> bool:
    """Detect HTTP 400/422 errors rejecting a sent reasoning/effort parameter."""
    if status not in (400, 422):
        return False
    from nova.context.metering import flatten_error_details
    haystack = flatten_error_details(*error_parts)
    return (any(field in haystack for field in _EFFORT_FIELD_MARKERS)
            and any(marker in haystack for marker in _EFFORT_REJECT_MARKERS))


def is_output_limit_rejection(status: int | None, *error_parts) -> bool:
    """Detect HTTP 400/422 errors rejecting an oversized max_tokens / max_output_tokens value."""
    if status not in (400, 422):
        return False
    from nova.context.metering import flatten_error_details
    haystack = flatten_error_details(*error_parts)
    return (any(field in haystack for field in _OUTPUT_LIMIT_FIELD_MARKERS)
            and any(marker in haystack for marker in _OUTPUT_LIMIT_REJECT_MARKERS))


def extract_output_limit_cap(*error_parts) -> int | None:
    """Extract a provider-reported max_tokens ceiling from an error message when available."""
    from nova.context.metering import flatten_error_details
    haystack = flatten_error_details(*error_parts)
    match = _OUTPUT_LIMIT_CAP_RE.search(haystack)
    if not match:
        return None
    try:
        cap = int(match.group(1))
    except ValueError:
        return None
    return cap if 1024 <= cap <= 65536 else None


def classify_http_status(status: int, *error_parts, effort_sent: bool = False) -> tuple[str, bool]:
    """Uniform HTTP status -> (category, retryable) classification across all 3 protocols.

    Precedence prevents billing/quota 429s from retrying as transient rate limits and
    prevents effort/max_tokens 400s from being misclassified as context_limit.
    """
    from nova.context.metering import is_context_limit_error, is_quota_error
    if status == 401:
        return 'authentication', False
    if is_quota_error(status, *error_parts):
        return 'quota', False
    if status == 403:
        return 'authentication', False
    if status == 408:
        return 'timeout', True
    if status == 429:
        return 'rate_limit', True
    if effort_sent and is_effort_rejection(status, *error_parts):
        return 'request', False
    if is_output_limit_rejection(status, *error_parts):
        return 'request', False
    if is_context_limit_error(status, *error_parts):
        return 'context_limit', False
    if status >= 500:
        return 'server', status in RETRYABLE_STATUS_CODES
    if 400 <= status < 500:
        return 'request', False
    return 'transport', False


_INBAND_OVERLOAD_MARKERS = (
    'overloaded', 'concurrency', 'rate_limit', 'rate limit', 'retry later', 'too many requests',
    'service_unavailable', 'server_error', 'internal_error', 'api_error',
)


def classify_inband_error(err, *, adapter_label: str = 'Model') -> ModelError:
    """Classify an HTTP 200 in-band SSE {"error": ...} payload into a structured ModelError."""
    from nova.context.metering import flatten_error_details, is_context_limit_error, is_quota_error
    err_dict = err if isinstance(err, dict) else {}
    code = str(err_dict.get('type') or err_dict.get('code') or '')[:80] or None
    detail_msg = str(err_dict.get('message') or ('' if isinstance(err, dict) else err))[:240]
    haystack = flatten_error_details(code, detail_msg)
    if is_quota_error(429, code, detail_msg):
        category, retryable = 'quota', False
    elif code in ('authentication_error', 'permission_error'):
        category, retryable = 'authentication', False
    elif code == 'rate_limit_error' or 'rate_limit' in haystack or 'rate limit' in haystack or 'too many requests' in haystack:
        category, retryable = 'rate_limit', True
    elif any(marker in haystack for marker in _INBAND_OVERLOAD_MARKERS):
        category, retryable = 'server', True
    elif is_context_limit_error(400, code, detail_msg):
        category, retryable = 'context_limit', False
    else:
        category, retryable = 'protocol', False
    diagnostics = {}
    if code:
        diagnostics['error_type'] = code
    if detail_msg:
        diagnostics['detail'] = detail_msg
    return ModelError(
        f'{adapter_label} stream failed',
        category=category,
        retryable=retryable,
        diagnostics=diagnostics or None,
    )


def classify_sdk_exception(exc: Exception, *, adapter_label: str, effort_sent: bool = False) -> ModelError:
    """Map OpenAI SDK / HTTPX exceptions into a redacted, retry-classified ModelError."""
    import httpx
    from openai import APIConnectionError, APIError, APIStatusError, APITimeoutError

    diagnostics = None
    if isinstance(exc, (TimeoutError, APITimeoutError, httpx.TimeoutException)):
        category, retryable = 'timeout', True
    elif isinstance(exc, APIStatusError):
        code = exc.status_code
        category, retryable = classify_http_status(
            code,
            getattr(exc, 'code', None),
            getattr(exc, 'message', None),
            getattr(exc, 'body', None),
            effort_sent=effort_sent,
        )
        diagnostics = {'status_code': code}
    elif isinstance(exc, (APIConnectionError, httpx.NetworkError, httpx.RemoteProtocolError)):
        category, retryable = 'connection', True
    elif isinstance(exc, APIError):
        # OpenAI SDK raises base APIError (not APIStatusError) for HTTP 200 in-band SSE {"error": ...} frames.
        err_payload = exc.body if isinstance(exc.body, dict) else {
            'type': getattr(exc, 'type', None) or getattr(exc, 'code', None),
            'message': getattr(exc, 'message', None) or str(exc),
        }
        return classify_inband_error(err_payload, adapter_label=adapter_label)
    elif isinstance(exc, httpx.HTTPError):
        category, retryable = 'transport', True
    else:
        category, retryable = 'protocol', False
    headers = getattr(getattr(exc, 'response', None), 'headers', None)
    return ModelError(
        f'{adapter_label} request failed: {category}',
        category=category,
        retryable=retryable,
        retry_after=retry_after(headers),
        diagnostics=diagnostics,
    )

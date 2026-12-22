"""Structured NOVA Bridge v2 errors and safe exception normalization."""
from __future__ import annotations

import asyncio
from typing import Any

# Base / transport error codes
BRIDGE_INVALID_ARGS = 'bridge/invalid_args'
BRIDGE_UNKNOWN_OP = 'bridge/unknown_op'
BRIDGE_CANCELLED = 'bridge/cancelled'
BRIDGE_TIMEOUT = 'bridge/timeout'
BRIDGE_CONCURRENCY_LIMIT = 'bridge/concurrency_limit'
BRIDGE_DUPLICATE_INFLIGHT = 'bridge/duplicate_inflight'
BRIDGE_IDEMPOTENCY_CONFLICT = 'bridge/idempotency_conflict'
BRIDGE_ACCESS_DENIED = 'bridge/access_denied'
BRIDGE_TRANSPORT_CLOSED = 'bridge/transport_closed'
BRIDGE_OUTPUT_DRIFT = 'bridge/output_drift'
BRIDGE_INTERNAL = 'bridge/internal'

# Feature & session error codes
FEATURE_DISABLED = 'feature/disabled'
SESSION_DELETED = 'session/deleted'
SESSION_NOT_FOUND = 'session/not_found'
SESSION_BUSY = 'session/busy'
SESSION_COMPACTING = 'session/compacting'
SESSION_GLOBAL_BUSY = 'session/global_busy'

# Models & credentials error codes
MODELS_REVISION_CONFLICT = 'models/revision_conflict'
MODELS_REFERENCED_IN_USE = 'models/referenced_in_use'
MODELS_NOT_FOUND = 'models/not_found'
MODELS_PROBE_AUTH_FAILED = 'models/probe_auth_failed'
MODELS_PROBE_TIMEOUT = 'models/probe_timeout'
MODELS_PROBE_RATE_LIMITED = 'models/probe_rate_limited'
MODELS_PROBE_UNREACHABLE = 'models/probe_unreachable'
MODELS_PROBE_FORMAT_ERROR = 'models/probe_format_error'

CREDENTIALS_VAULT_LOCKED = 'credentials/vault_locked'
CREDENTIALS_INVALID_REF = 'credentials/invalid_ref'
CREDENTIALS_MIGRATE_FAILED = 'credentials/migrate_failed'
CREDENTIALS_ERROR = 'credentials/error'
WEB_SEARCH_REVISION_CONFLICT = 'web_search/revision_conflict'


class NovaError(Exception):
    """Canonical structured error crossing the NOVA Bridge boundary."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
        field_errors: dict[str, str] | None = None,
        http_status: int | None = None,
        cause_exc: BaseException | None = None,
    ) -> None:
        super().__init__(message)
        self.code = str(code or BRIDGE_INTERNAL)
        self.message = str(message or '操作失败')
        self.retryable = bool(retryable)
        self.details = dict(details) if details else None
        self.field_errors = dict(field_errors) if field_errors else None
        self.http_status = http_status
        self._cause_exc = cause_exc

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            'code': self.code,
            'message': self.message,
            'retryable': self.retryable,
        }
        if self.details:
            payload['details'] = self.details
        if self.field_errors:
            payload['field_errors'] = self.field_errors
        return payload

    def resolved_http_status(self) -> int:
        if self.http_status is not None:
            return self.http_status
        code = self.code
        if code in (BRIDGE_INVALID_ARGS, CREDENTIALS_INVALID_REF):
            return 400
        if code in (BRIDGE_ACCESS_DENIED, FEATURE_DISABLED, CREDENTIALS_VAULT_LOCKED, MODELS_PROBE_AUTH_FAILED):
            return 403
        if code in (BRIDGE_UNKNOWN_OP, SESSION_NOT_FOUND, SESSION_DELETED, MODELS_NOT_FOUND):
            return 404
        if code in (
            BRIDGE_DUPLICATE_INFLIGHT,
            BRIDGE_IDEMPOTENCY_CONFLICT,
            SESSION_BUSY,
            SESSION_COMPACTING,
            SESSION_GLOBAL_BUSY,
            MODELS_REVISION_CONFLICT,
            MODELS_REFERENCED_IN_USE,
            WEB_SEARCH_REVISION_CONFLICT,
        ):
            return 409
        if code in (BRIDGE_CONCURRENCY_LIMIT, MODELS_PROBE_RATE_LIMITED):
            return 429
        if code in (BRIDGE_TIMEOUT, MODELS_PROBE_TIMEOUT):
            return 504
        if code in (BRIDGE_TRANSPORT_CLOSED, MODELS_PROBE_UNREACHABLE):
            return 502
        if code == BRIDGE_CANCELLED:
            return 499
        return 500


def normalize_error(exc: BaseException) -> NovaError:
    """Map domain or runtime exceptions to a safe, structured NovaError."""
    if isinstance(exc, NovaError):
        return exc
    if isinstance(exc, asyncio.CancelledError):
        return NovaError(BRIDGE_CANCELLED, '操作已取消', retryable=False)
    if isinstance(exc, TimeoutError):
        return NovaError(BRIDGE_TIMEOUT, '请求超时，请检查状态后重试', retryable=True)

    cls_name = type(exc).__name__
    raw = str(exc) or cls_name

    # VaultError (avoid eager import of cryptography)
    if cls_name == 'VaultError':
        vcode = getattr(exc, 'code', 'vault_error')
        if vcode == 'vault_locked':
            return NovaError(CREDENTIALS_VAULT_LOCKED, raw, retryable=False, details={'vault_code': vcode})
        if vcode == 'channel_migrate_failed':
            return NovaError(CREDENTIALS_MIGRATE_FAILED, raw, retryable=False, details={'vault_code': vcode})
        return NovaError(CREDENTIALS_ERROR, raw, retryable=False, details={'vault_code': vcode})

    # ModelSyncError
    if cls_name == 'ModelSyncError':
        scode = str(getattr(exc, 'code', 'sync_error') or 'sync_error')
        retryable = bool(getattr(exc, 'retryable', False))
        http_status = getattr(exc, 'http_status', 500)
        to_details = getattr(exc, 'to_details', None)
        details = to_details() if callable(to_details) else {'sync_error': scode}
        return NovaError(f'model_sync/{scode}', raw, retryable=retryable, details=details, http_status=http_status)

    # DiscoveryError
    if cls_name == 'DiscoveryError':
        kind = getattr(exc, 'kind', 'request')
        retryable = bool(getattr(exc, 'retryable', False))
        retry_after = getattr(exc, 'retry_after', None)
        details: dict[str, Any] = {'discovery_kind': kind}
        if retry_after is not None:
            details['retry_after'] = retry_after
        if kind == 'cancelled':
            return NovaError(BRIDGE_CANCELLED, '探测已取消', retryable=False, details=details)
        if kind == 'auth':
            return NovaError(MODELS_PROBE_AUTH_FAILED, raw, retryable=False, details=details)
        if kind == 'timeout':
            return NovaError(MODELS_PROBE_TIMEOUT, raw, retryable=True, details=details)
        if kind == 'rate':
            return NovaError(MODELS_PROBE_RATE_LIMITED, raw, retryable=True, details=details)
        if kind == 'format':
            return NovaError(MODELS_PROBE_FORMAT_ERROR, raw, retryable=False, details=details)
        return NovaError(MODELS_PROBE_UNREACHABLE, raw, retryable=retryable, details=details)

    # AdminError
    if cls_name == 'AdminError':
        return NovaError(MODELS_PROBE_UNREACHABLE, raw, retryable=False)

    # ModelConfigError
    if cls_name == 'ModelConfigError':
        lowered = raw.lower()
        if (
            'changed on disk' in lowered
            or 'revision' in lowered
            or 'reload before saving' in lowered
            or '配置已被其他操作修改' in raw
        ):
            return NovaError(MODELS_REVISION_CONFLICT, '模型配置在磁盘上已变更，请刷新后重试', retryable=True)
        if 'still referenced' in lowered or '仍被引用' in raw or '正被引用' in raw:
            return NovaError(MODELS_REFERENCED_IN_USE, raw, retryable=False)
        if 'no longer exists' in lowered or 'unknown channel' in lowered or 'unknown model' in lowered:
            return NovaError(MODELS_NOT_FOUND, raw, retryable=False)
        return NovaError(BRIDGE_INVALID_ARGS, raw, retryable=False)

    # WebSearchConfigConflictError
    if cls_name == 'WebSearchConfigConflictError':
        return NovaError(
            WEB_SEARCH_REVISION_CONFLICT,
            raw or '联网搜索配置已被其他操作更新，请刷新最新配置后再保存。',
            retryable=True,
        )

    # AttachmentError / PortalError
    if cls_name == 'AttachmentError':
        return NovaError(BRIDGE_INVALID_ARGS, raw, retryable=False, details={'attachment_error': True})
    if cls_name == 'PortalError':
        status = getattr(exc, 'status', 400)
        return NovaError(BRIDGE_INVALID_ARGS if status < 500 else BRIDGE_INTERNAL, raw, retryable=status >= 500, http_status=status)

    if isinstance(exc, ValueError):
        if raw.startswith('session_deleted:') or '会话已删除' in raw:
            return NovaError(SESSION_DELETED, raw, retryable=False)
        if any(raw.startswith(p) for p in ('automation_disabled:', 'workbench_disabled:', 'projects_disabled:')):
            return NovaError(FEATURE_DISABLED, raw, retryable=False)
        if '整理上下文' in raw:
            return NovaError(SESSION_COMPACTING, raw, retryable=True)
        if '另一会话正在执行' in raw:
            return NovaError(SESSION_GLOBAL_BUSY, raw, retryable=True)
        if '正在执行任务' in raw or '正在运行' in raw or 'Stop the session' in raw or 'already running' in raw:
            return NovaError(SESSION_BUSY, raw, retryable=True)
        if raw.startswith('Submission id reused') or raw == 'invalid_submission_id':
            return NovaError(BRIDGE_IDEMPOTENCY_CONFLICT, raw, retryable=False)
        return NovaError(BRIDGE_INVALID_ARGS, raw, retryable=False)

    return NovaError(BRIDGE_INTERNAL, f'内部错误 ({cls_name}): {raw}', retryable=False, cause_exc=exc)

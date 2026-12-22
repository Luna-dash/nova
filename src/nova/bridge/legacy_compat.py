"""Transitional legacy flat-op -> v2 OpSpec adapter for DesktopBridge.handle() callers."""
from __future__ import annotations

import hashlib
import inspect
import json
from typing import Any, Awaitable, Callable

from nova.bridge.errors import BRIDGE_INTERNAL, FEATURE_DISABLED, NovaError, SESSION_DELETED

LegacyAdapterFn = Callable[..., Awaitable[tuple[bool, Any]]]

_LEGACY_RECEIPT_OPS = frozenset({
    'receipt', 'create', 'attach', 'send', 'answer', 'subagent_answer', 'project_continue', 'memory_tidy',
})


def validate_legacy_submission_id(op: str, ident: Any) -> str:
    if (
        not isinstance(ident, str)
        or not 1 <= len(ident) <= 128
        or not all(c.isascii() and (c.isalnum() or c in '-_') for c in ident)
    ):
        raise ValueError('invalid_submission_id')
    if op not in _LEGACY_RECEIPT_OPS:
        raise ValueError('unsupported_receipt_operation')
    return ident


def legacy_receipt_fingerprint(request: dict[str, Any], receipt_scope: Any = None) -> str:
    """Compute exact legacy SHA-256 fingerprint expected by DesktopPortal (remote_desktop.py)."""
    body = {k: v for k, v in request.items() if k != 'submission_id'}
    if receipt_scope is not None:
        body['_receipt_scope'] = receipt_scope
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class LegacyCompatTable:
    """Maps legacy flat op names to their canonical v2 BridgeRuntime ops.

    Preserves exact legacy return shapes, receipt fingerprints, and exception message invariants
    for DesktopPortal (until Phase 4) and existing Python integration tests.
    """

    def __init__(self) -> None:
        self._adapters: dict[str, LegacyAdapterFn] = {}

    def register(self, legacy_op: str, fn: LegacyAdapterFn) -> None:
        self._adapters[legacy_op] = fn

    def has(self, legacy_op: str) -> bool:
        return legacy_op in self._adapters

    async def dispatch(
        self,
        runtime: Any,
        op: str,
        request: dict[str, Any],
        *,
        staged_uploads: Any = None,
        require_globally_idle: bool = False,
        receipt_scope: Any = None,
    ) -> tuple[bool, Any]:
        fn = self._adapters.get(op)
        if fn is None:
            return False, None
        ident = request.get('submission_id')
        if op == 'receipt' or ident is not None:
            validate_legacy_submission_id(op, ident)
        try:
            sig = inspect.signature(fn)
            if len(sig.parameters) > 2 or any(
                p.kind in (inspect.Parameter.VAR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
                for p in sig.parameters.values()
            ):
                return await fn(
                    runtime,
                    request,
                    staged_uploads=staged_uploads,
                    require_globally_idle=require_globally_idle,
                    receipt_scope=receipt_scope,
                )
            return await fn(runtime, request)
        except NovaError as exc:
            raise nova_error_to_legacy_exception(exc) from None


def nova_error_to_legacy_exception(exc: NovaError) -> Exception:
    """Translate structured NovaError back to legacy exception types/messages for v1 callers."""
    if exc.code == BRIDGE_INTERNAL and isinstance(getattr(exc, '_cause_exc', None), Exception):
        return exc._cause_exc  # type: ignore[return-value]
    if exc.code == SESSION_DELETED:
        msg = exc.message if exc.message.startswith('session_deleted:') else f'session_deleted: {exc.message}'
        return ValueError(msg)
    if exc.code == FEATURE_DISABLED:
        flag = (exc.details or {}).get('feature_flag')
        if flag == 'enable_automation':
            return ValueError('automation_disabled: 自动化功能默认关闭，请在设置中开启')
        if flag == 'enable_workbench':
            return ValueError('workbench_disabled: 协作工作台默认关闭，请在设置中开启')
        if flag == 'enable_projects':
            return ValueError('projects_disabled: 项目账本默认关闭，请在设置中开启')
        return ValueError(exc.message)
    if (exc.details or {}).get('attachment_error'):
        from nova.attachments import AttachmentError

        return AttachmentError(exc.message)
    if exc.code.startswith('credentials/'):
        from nova.credential_vault import VaultError

        vcode = (exc.details or {}).get('vault_code') or exc.code.split('/', 1)[-1]
        return VaultError(exc.message, code=str(vcode))
    if exc.code.startswith('models/probe_'):
        from nova.model.drivers import DiscoveryError

        dkind = (exc.details or {}).get('discovery_kind') or 'request'
        return DiscoveryError(exc.message, kind=str(dkind), retryable=exc.retryable)
    if exc.code.startswith('models/'):
        from nova.model.schema import ModelConfigError

        return ModelConfigError(exc.message)
    return ValueError(exc.message)

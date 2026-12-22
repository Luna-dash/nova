"""Shared CDP transport, cancellation, error types, and document-state probes."""
from __future__ import annotations

import inspect
import json
import logging
import time

from nova.tools._web.cdp_scripts import _PROBE_DOC_AND_SENSITIVE_JS

_LOG = logging.getLogger(__name__)


def parse_action_command(script) -> dict | None:
    """Return parsed dict if script is a semantic CDP action JSON command."""
    if not isinstance(script, str):
        return None
    text = script.lstrip()
    if not text.startswith('{'):
        return None
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    if (
        isinstance(parsed, dict)
        and isinstance(parsed.get('action'), str)
        and parsed['action'].strip()
        and 'cmd' not in parsed
    ):
        return parsed
    return None


class _CancelledAction(RuntimeError):
    pass


def _wait_cancel(cancel_event, seconds: float) -> bool:
    """Sleep up to `seconds` in a worker thread, safely supporting both threading.Event and asyncio.Event."""
    if cancel_event is None:
        time.sleep(seconds)
        return False
    if cancel_event.is_set():
        return True
    wait_fn = getattr(cancel_event, 'wait', None)
    if callable(wait_fn) and not inspect.iscoroutinefunction(wait_fn):
        return bool(wait_fn(seconds))
    deadline = time.monotonic() + max(0.0, float(seconds))
    while True:
        if cancel_event.is_set():
            return True
        rem = deadline - time.monotonic()
        if rem <= 0:
            return False
        time.sleep(min(0.05, rem))


class _PreDispatchError(ValueError):
    """Raised when an action fails validation, ref/document verification, or hit-test before dispatching input."""


class _PostDispatchActionError(RuntimeError):
    """Raised when an action aborts AFTER at least one mouse/key event was dispatched (e.g., focus drift)."""

    def __init__(self, message: str, *, details: dict | None = None):
        super().__init__(message)
        self.details = dict(details or {})


def _unwrap_exec(resp):
    if isinstance(resp, dict):
        if resp.get('status') == 'cancelled':
            raise _CancelledAction('Browser command cancelled')
        if resp.get('status') == 'unknown':
            raise RuntimeError(resp.get('msg') or 'Browser command timed out; execution state is uncertain')
        if 'data' in resp:
            return resp['data']
        if 'result' in resp:
            return resp['result']
    return resp


def _cdp_call(driver, method: str, params: dict | None = None, *, timeout: float = 15):
    payload = {'cmd': 'cdp', 'method': method}
    if params:
        payload['params'] = params
    return _unwrap_exec(driver.execute_js(json.dumps(payload, ensure_ascii=False), timeout=timeout))


def _cdp_batch(driver, commands: list[dict], *, timeout: float = 15):
    payload = {'cmd': 'batch', 'commands': commands}
    return _unwrap_exec(driver.execute_js(json.dumps(payload, ensure_ascii=False), timeout=timeout))


def _probe_document_state(driver, *, create_token: bool = False, timeout: float = 10) -> dict | None:
    """Read current document token, URL, and sensitive control count without mutating visible DOM."""
    flag = 'true' if create_token else 'false'
    try:
        raw = _unwrap_exec(driver.execute_js(f'({_PROBE_DOC_AND_SENSITIVE_JS})({flag})', timeout=timeout))
    except _CancelledAction:
        raise
    except Exception as exc:
        _LOG.debug('Document state probe failed: %s', exc)
        return None
    if not isinstance(raw, dict):
        return None
    return raw

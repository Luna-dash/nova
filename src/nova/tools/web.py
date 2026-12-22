"""GA's two browser tools, hosted by NOVA (no import of the GA application).

GA's DOM simplifier and change monitor, with strict targeting, per-session tab isolation,
and honest outcomes. Browser JS uses the user's existing login state and is NOT workspace-sandboxed.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import os
from pathlib import Path
import threading
import time
from urllib.parse import urlsplit
import webbrowser

from nova.core.output_boundary import ENVELOPE_CHARS, encoded as encode_json
from nova.core.types import ToolResult
from nova.tools._web import cdp as web_cdp
from nova.tools.files import edit
from nova.tools.registry import Tool
from nova.tools.workspace import ReadError, Workspace


def _wait_cancel_event(cancel_event, seconds: float) -> bool:
    """Block up to `seconds` in a worker thread, waking early if `cancel_event` is set."""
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


class _BoundDriver:
    """Pin every helper/monitor command, not just the user script, to one tab."""

    def __init__(self, driver, tab_id, *, cancel_event=None):
        self.driver = driver
        self.default_session_id = tab_id
        self._cancel_event = cancel_event

    def execute_js(self, code, timeout=15):
        if self._cancel_event is not None:
            try:
                return self.driver.execute_js(code, timeout=timeout, session_id=self.default_session_id,
                                              cancel_event=self._cancel_event)
            except TypeError:
                pass
        return self.driver.execute_js(code, timeout=timeout, session_id=self.default_session_id)

    def __getattr__(self, name):
        return getattr(self.driver, name)


def _parse_protocol_command(script) -> dict | None:
    if not isinstance(script, str):
        return None
    text = script.lstrip()
    if not text.startswith('{'):
        return None
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    if isinstance(parsed, dict) and isinstance(parsed.get('cmd'), str) and parsed['cmd']:
        return parsed
    return None


def _is_protocol_command(script) -> bool:
    return _parse_protocol_command(script) is not None


def _is_tab_independent_command(script) -> bool:
    parsed = _parse_protocol_command(script)
    if parsed is None:
        return False
    return parsed.get('cmd') in ('tabs', 'management', 'contentSettings', 'status')


class BrowserBridge:
    _MAX_MONITOR_BUFFER = 200

    def __init__(self):
        self.driver = None
        self.lock = threading.Lock()
        self._lease_lock = threading.Lock()
        self._session_tabs: dict[str, str] = {}
        self._active_run_tabs: dict[str, set[str]] = {}
        self._tab_refs: dict[tuple[str | None, str], dict[str, dict]] = {}
        self._monitors: dict[str, dict[str, dict]] = {}
        self._monitor_logs: dict[str, dict] = {}

    def connect(self, *, cancel_event=None):
        if self.driver is not None and getattr(self.driver, '_remote_dead', False):
            self.driver = None
        if self.driver is None:
            try:
                from nova.tools._web import page  # noqa: F401  (dependency probe)
                from nova.tools._web.driver import TMWebDriver
            except ImportError as exc:
                raise RuntimeError('Install browser dependencies: pip install "nova-agent[web]"') from exc
            self.driver = TMWebDriver()
            # Same lazy bootstrap as GA, but interruptible by cancellation.
            deadline = time.monotonic() + 14.0
            opened = False
            while time.monotonic() < deadline:
                if cancel_event is not None and cancel_event.is_set():
                    break
                if self.driver.get_all_sessions():
                    break
                elapsed = 14.0 - (deadline - time.monotonic())
                if not opened and elapsed >= 8.0:
                    opened = True
                    try:
                        webbrowser.open('https://example.com')
                    except Exception:
                        pass
                _wait_cancel_event(cancel_event, 0.25)
        return self.driver

    def close(self):
        with self.lock:
            driver = self.driver
            self.driver = None
            self._session_tabs.clear()
            self._tab_refs.clear()
            self._monitors.clear()
            self._monitor_logs.clear()
        with self._lease_lock:
            self._active_run_tabs.clear()
        if driver is not None:
            try:
                driver.close()
            except Exception:
                pass

    def _note_run_tab(self, session_key: str | None, tab_id: str | None) -> None:
        if not tab_id:
            return
        owner = str(session_key) if session_key else '__default__'
        with self._lease_lock:
            self._active_run_tabs.setdefault(str(tab_id), set()).add(owner)

    def release_session_debuggers(self, session_key: str | None) -> int:
        """Detach extension debuggers for tabs no longer used by any active run."""
        owner = str(session_key) if session_key else '__default__'
        with self._lease_lock:
            candidate_tabs: list[str] = []
            for tab_id, owners in list(self._active_run_tabs.items()):
                if owner in owners:
                    owners.discard(owner)
                    if not owners:
                        self._active_run_tabs.pop(tab_id, None)
                        candidate_tabs.append(tab_id)
        if not candidate_tabs:
            return 0
        driver = self.driver
        if driver is None or getattr(driver, '_remote_dead', False):
            return 0
        try:
            sessions = driver.get_all_sessions()
        except Exception:
            return 0
        live_ids = {str(s['id']) for s in (sessions or ()) if isinstance(s, dict) and 'id' in s}
        detached = 0
        acquired = self.lock.acquire(timeout=1.5)
        try:
            for tab_id in candidate_tabs:
                if tab_id not in live_ids:
                    continue
                with self._lease_lock:
                    if tab_id in self._active_run_tabs:
                        continue
                try:
                    driver.execute_js(json.dumps({'cmd': 'cdp_detach'}), timeout=2.0, session_id=tab_id)
                    detached += 1
                except Exception:
                    pass
        finally:
            if acquired:
                self.lock.release()
        return detached

    def _store_tab_refs(self, session_key: str | None, tab_id: str, ref_map: dict[str, dict]) -> None:
        key = (session_key, str(tab_id))
        if key in self._tab_refs:
            self._tab_refs.pop(key, None)
        elif len(self._tab_refs) >= 32:
            oldest = next(iter(self._tab_refs))
            self._tab_refs.pop(oldest, None)
        self._tab_refs[key] = dict(ref_map)

    def _get_tab_refs(self, session_key: str | None, tab_id: str) -> dict[str, dict]:
        return self._tab_refs.get((session_key, str(tab_id)), {})

    @staticmethod
    def _format_tabs(sessions) -> list[dict]:
        tabs = []
        for session in sessions:
            tab = dict(session)
            tab.pop('connected_at', None)
            tab.pop('type', None)
            url = str(tab.get('url') or '')
            tab['url'] = url[:200] + ('...' if len(url) > 200 else '')
            tabs.append(tab)
        return tabs

    def _select_tab(
        self,
        sessions,
        args,
        *,
        session_key: str | None = None,
        for_execute: bool = False,
        allow_unbound_multi: bool = False,
    ) -> tuple[str | None, str | None, bool]:
        """Pure, side-effect-free target tab selection shared by preview, scan, and execute.

        Returns (tab_id, error_msg, should_bind_session).
        Never reads or writes the shared driver.default_session_id so sessions never leak tab selection.
        """
        ids = {str(s['id']) for s in sessions}
        explicit = args.get('switch_tab_id')
        if explicit is not None:
            eid = str(explicit)
            if eid not in ids:
                return None, f'Browser tab {explicit} is not connected; no command dispatched.', False
            return eid, None, True

        prev_session_tab = self._session_tabs.get(session_key) if session_key else None
        if prev_session_tab is not None:
            if prev_session_tab in ids:
                return prev_session_tab, None, True
            if allow_unbound_multi:
                return (str(sessions[0]['id']) if for_execute else None), None, False
            if for_execute:
                return (
                    None,
                    f'Previously bound browser tab {prev_session_tab} is no longer connected; '
                    'call web_scan or pass switch_tab_id to pick an active tab.',
                    False,
                )
            if len(sessions) == 1:
                return str(sessions[0]['id']), None, True
            return (
                None,
                f'Previously bound browser tab {prev_session_tab} is no longer connected and {len(sessions)} tabs are open; '
                'pass switch_tab_id to select a target tab.',
                False,
            )

        if len(sessions) == 1:
            return str(sessions[0]['id']), None, not allow_unbound_multi
        if allow_unbound_multi:
            return (str(sessions[0]['id']) if for_execute else None), None, False
        return (
            None,
            f'Multiple browser tabs ({len(sessions)}) are connected and this session has no bound tab; '
            'pass switch_tab_id to select a target tab.',
            False,
        )

    def peek_target_tab(self, args, *, session_key: str | None = None) -> dict | None:
        """Best-effort non-blocking target tab lookup for approval previews (zero side effects)."""
        driver = self.driver
        if driver is None or getattr(driver, '_remote_dead', False):
            return None
        try:
            sessions = driver.get_all_sessions()
        except Exception:
            return None
        if not sessions:
            return None
        by_id = {str(s['id']): s for s in sessions}
        tab_independent = _is_tab_independent_command(args.get('script'))
        tab_id, err, _ = self._select_tab(
            sessions,
            args,
            session_key=session_key,
            for_execute=True,
            allow_unbound_multi=tab_independent,
        )
        if err or tab_id is None:
            return None
        target = by_id.get(tab_id)
        if not target:
            return None
        url = str(target.get('url') or '')
        parsed = urlsplit(url)
        origin = f'{parsed.scheme}://{parsed.netloc}' if parsed.scheme and parsed.netloc else ''
        return {
            'id': str(target.get('id', '')),
            'title': str(target.get('title') or '')[:120],
            'url': url[:240],
            'origin': origin,
        }

    @staticmethod
    def _default_bridge_meta() -> tuple[int, str, bool, str]:
        try:
            from nova.tools._web.driver import default_bridge_port, expected_extension_version, ws_secret_path_for
            port = default_bridge_port()
            sec_path = ws_secret_path_for(port)
            expected_ver = expected_extension_version()
        except Exception:
            from nova.directories import default_data_directory
            port = 18765
            sec_path = default_data_directory() / 'state' / f'web-bridge-{port}.ws-secret'
            expected_ver = '2.2'
        sec_exists = bool(os.environ.get('NOVA_WEB_BRIDGE_WS_TOKEN', '').strip()) or sec_path.is_file()
        return port, str(sec_path), sec_exists, expected_ver

    @staticmethod
    def _disconnected_message(driver) -> str:
        port = getattr(driver, 'port', 18765)
        diag = {}
        diag_fn = getattr(driver, 'bridge_diagnostics', None)
        if callable(diag_fn):
            try:
                diag = diag_fn() or {}
            except Exception:
                diag = {}
        last_err = diag.get('last_auth_error') or getattr(driver, 'last_auth_error', None)
        sec_path = getattr(driver, '_ws_secret_path', None)
        sec_hint = str(sec_path) if sec_path else f'state/web-bridge-{port}.ws-secret'
        if last_err == 'invalid_pairing_token':
            return (
                f'Browser extension pairing token mismatch on port {port}. '
                f'Copy the token from {sec_hint} (or NOVA Desktop Settings) into the NOVA WebLink popup.'
            )
        if last_err == 'unauthenticated_client':
            return (
                f'Rejected an unauthenticated browser extension on port {port} '
                '(legacy GA TMWD is incompatible with NOVA nova-web-2). '
                f'Load src/nova/tools/_web/extension (NOVA WebLink) and pair it with {sec_hint}.'
            )
        return (
            f'No browser tabs connected on port {port}. '
            f'Load/reload the NOVA WebLink extension in chrome://extensions and pair it with {sec_hint}.'
        )

    def status_snapshot(self) -> dict:
        """Read-only diagnostics for Desktop Settings UI (never launches driver, opens tabs, or writes files)."""
        deps_ok = True
        missing: list[str] = []
        for mod in ('bs4', 'bottle', 'simple_websocket_server', 'requests'):
            try:
                __import__(mod)
            except ImportError:
                deps_ok = False
                missing.append(mod)
        ext_dir = str((Path(__file__).resolve().parent / '_web' / 'extension').resolve())
        port, sec_path, sec_exists, expected_ver = self._default_bridge_meta()
        driver = self.driver
        connected = False
        tabs_count = 0
        ext_ver: str | None = None
        last_auth_err: str | None = None
        if driver is not None and not getattr(driver, '_remote_dead', False):
            port = int(getattr(driver, 'port', port))
            drv_sec = getattr(driver, '_ws_secret_path', None)
            if drv_sec is not None:
                sec_path = str(drv_sec)
                sec_exists = bool(getattr(driver, 'ws_auth_token', '')) or Path(drv_sec).is_file()
            try:
                sessions = driver.get_all_sessions()
                connected = bool(sessions)
                tabs_count = len(sessions)
            except Exception:
                connected = False
            diag_fn = getattr(driver, 'bridge_diagnostics', None)
            if callable(diag_fn):
                try:
                    diag = diag_fn() or {}
                    port = int(diag.get('port') or port)
                    ext_ver = diag.get('extension_version')
                    expected_ver = str(diag.get('expected_extension_version') or expected_ver)
                    last_auth_err = diag.get('last_auth_error')
                except Exception:
                    pass
        update_required = False
        if connected:
            try:
                from nova.tools._web.driver import version_tuple
                update_required = (not ext_ver) or (version_tuple(ext_ver) < version_tuple(expected_ver))
            except Exception:
                update_required = not bool(ext_ver)
        return {
            'dependencies_ok': deps_ok,
            'missing_dependencies': missing,
            'driver_started': driver is not None,
            'connected': connected,
            'tabs_count': tabs_count,
            'extension_dir': ext_dir,
            'port': port,
            'ws_secret_path': sec_path,
            'ws_secret_exists': sec_exists,
            'extension_version': ext_ver,
            'expected_extension_version': expected_ver,
            'extension_update_required': update_required,
            'last_auth_error': last_auth_err,
        }

    def pairing_token_info(self) -> dict:
        """Explicit desktop-only helper to read or initialize the local WS pairing token."""
        from nova.tools._web.driver import default_bridge_port, ensure_ws_pairing_token

        driver = self.driver
        if driver is not None and not getattr(driver, 'is_remote', False):
            tok = str(getattr(driver, 'ws_auth_token', '') or '').strip()
            sec_path = getattr(driver, '_ws_secret_path', None)
            port = int(getattr(driver, 'port', default_bridge_port()))
            if tok:
                return {
                    'port': port,
                    'token': tok,
                    'ws_secret_path': str(sec_path) if sec_path is not None else '',
                }
        port = int(getattr(driver, 'port', default_bridge_port())) if driver is not None else default_bridge_port()
        token, path = ensure_ws_pairing_token(port)
        return {
            'port': port,
            'token': token,
            'ws_secret_path': str(path),
        }

    def _target(self, driver, sessions, args, *, session_key: str | None = None,
                for_execute: bool = False, cancel_event=None):
        allow_unbound_multi = (
            _is_tab_independent_command(args.get('script'))
            if for_execute
            else bool(args.get('tabs_only', False))
        )
        tab_id, err, should_bind = self._select_tab(
            sessions,
            args,
            session_key=session_key,
            for_execute=for_execute,
            allow_unbound_multi=allow_unbound_multi,
        )
        if err:
            raise ValueError(err)
        if tab_id is None:
            return None
        if session_key and should_bind:
            self._session_tabs[session_key] = tab_id
        return _BoundDriver(driver, tab_id, cancel_event=cancel_event)

    def _drain_monitor_backend(self, bound_driver, tab_id: str, *, timeout: float = 15) -> bool:
        """Pull incremental events from the extension buffer into bridge-managed per-tab ring logs."""
        log = self._monitor_logs.setdefault(tab_id, {
            'mode': 'cdp', 'console': [], 'network': [], 'console_seq': 0, 'network_seq': 0,
        })
        raw = web_cdp._run_monitor_action(
            bound_driver, 'monitor_read', {'limit': self._MAX_MONITOR_BUFFER, 'clear': True, 'kind': 'all'},
            timeout=timeout,
        )
        if isinstance(raw, dict):
            if raw.get('mode'):
                log['mode'] = str(raw['mode'])
            if raw.get('active') is False:
                self._monitors.pop(tab_id, None)
                self._monitor_logs.pop(tab_id, None)
                return False
            for item in raw.get('console') or ():
                log['console_seq'] += 1
                log['console'].append((log['console_seq'], item))
                if len(log['console']) > self._MAX_MONITOR_BUFFER:
                    log['console'].pop(0)
            for item in raw.get('network') or ():
                log['network_seq'] += 1
                log['network'].append((log['network_seq'], item))
                if len(log['network']) > self._MAX_MONITOR_BUFFER:
                    log['network'].pop(0)
        return True

    def _handle_monitor_action(
        self,
        bound_driver,
        action: str,
        cmd: dict,
        *,
        session_key: str | None,
        timeout: float = 15,
    ) -> dict:
        """Session-scoped monitor ownership & shared subscription refcounting over per-tab CDP monitoring."""
        tab_id = str(bound_driver.default_session_id)
        owner = session_key or '__default__'
        subs = self._monitors.get(tab_id)
        log = self._monitor_logs.get(tab_id)

        if action == 'monitor_start':
            if subs is None:
                subs = {}
                self._monitors[tab_id] = subs
            if log is None:
                log = {'mode': 'cdp', 'console': [], 'network': [], 'console_seq': 0, 'network_seq': 0}
                self._monitor_logs[tab_id] = log
            req_all = bool(cmd.get('all_requests', False))
            already_sub = owner in subs
            prev_any_all = any(s.get('all_requests') for s in subs.values())
            need_backend = (len(subs) == 0) or (req_all and not prev_any_all)
            backend_res: dict = {}
            if need_backend:
                backend_res = web_cdp._run_monitor_action(
                    bound_driver,
                    'monitor_start',
                    {'all_requests': req_all or prev_any_all},
                    timeout=timeout,
                )
                if isinstance(backend_res, dict) and backend_res.get('mode'):
                    log['mode'] = str(backend_res['mode'])
            if already_sub:
                subs[owner]['all_requests'] = req_all
            else:
                subs[owner] = {
                    'all_requests': req_all,
                    'console_cursor': log['console_seq'],
                    'network_cursor': log['network_seq'],
                }
            out = {
                'active': True,
                'mode': log['mode'],
                'tabId': tab_id,
                'allRequests': req_all,
                'already_active': already_sub,
                'subscribers': len(subs),
            }
            if isinstance(backend_res, dict) and backend_res.get('note'):
                out['note'] = backend_res['note']
            return out

        if action == 'monitor_read':
            if not subs or owner not in subs:
                out = {
                    'mode': log['mode'] if log else 'cdp',
                    'active': False,
                    'tabId': tab_id,
                    'console': [],
                    'network': [],
                }
                if subs:
                    out['owned_by_other_session'] = True
                    out['note'] = 'Monitor on this tab is owned by another session; call monitor_start to subscribe.'
                return out
            still_active = self._drain_monitor_backend(bound_driver, tab_id, timeout=timeout)
            if not still_active:
                return {'mode': 'cdp', 'active': False, 'tabId': tab_id, 'console': [], 'network': []}
            sub = subs[owner]
            log = self._monitor_logs[tab_id]
            limit = max(1, min(self._MAX_MONITOR_BUFFER, int(cmd.get('limit', 50) or 50)))
            kind = str(cmd.get('kind') or 'all')
            if kind not in ('all', 'console', 'network'):
                kind = 'all'
            out = {'mode': log['mode'], 'active': True, 'tabId': tab_id}
            if kind != 'network':
                unseen_c = [item for seq, item in log['console'] if seq > sub['console_cursor']]
                out['console'] = unseen_c[-limit:]
            if kind != 'console':
                unseen_n = [item for seq, item in log['network'] if seq > sub['network_cursor']]
                out['network'] = unseen_n[-limit:]
            if cmd.get('clear'):
                if kind != 'network':
                    sub['console_cursor'] = log['console_seq']
                if kind != 'console':
                    sub['network_cursor'] = log['network_seq']
            return out

        # monitor_stop
        if not subs or owner not in subs:
            out = {
                'mode': log['mode'] if log else 'cdp',
                'stopped': False,
                'was_active': False,
                'tabId': tab_id,
            }
            if subs:
                out['owned_by_other_session'] = True
                out['note'] = 'Cannot stop a monitor owned by another session.'
            return out

        subs.pop(owner, None)
        if subs:
            # Preserve pending events for remaining subscribers before returning.
            try:
                self._drain_monitor_backend(bound_driver, tab_id, timeout=timeout)
            except Exception:
                pass
            return {
                'mode': log['mode'] if log else 'cdp',
                'stopped': True,
                'was_active': True,
                'tabId': tab_id,
                'remaining_subscribers': len(subs),
            }

        self._monitors.pop(tab_id, None)
        self._monitor_logs.pop(tab_id, None)
        backend_res = web_cdp._run_monitor_action(bound_driver, 'monitor_stop', {}, timeout=timeout)
        mode = backend_res.get('mode', log['mode'] if log else 'cdp') if isinstance(backend_res, dict) else 'cdp'
        return {
            'mode': mode,
            'stopped': True,
            'was_active': True,
            'tabId': tab_id,
            'remaining_subscribers': 0,
        }

    def scan(self, args, *, session_key: str | None = None, cancel_event=None):
        from nova.tools._web import page
        driver = self.connect(cancel_event=cancel_event)
        try:
            sessions = driver.get_all_sessions()
        except ConnectionError:
            self.driver = None
            raise
        if not sessions:
            return {'status': 'error', 'msg': self._disconnected_message(driver)}
        tabs = self._format_tabs(sessions)
        try:
            bound_driver = self._target(driver, sessions, args, session_key=session_key,
                                        for_execute=False, cancel_event=cancel_event)
        except ValueError as exc:
            return {
                'status': 'error',
                'code': 'tab_selection_required' if 'Multiple browser tabs' in str(exc) or 'tabs are open' in str(exc) else 'tab_not_connected',
                'msg': str(exc),
                'metadata': {'tabs_count': len(tabs), 'tabs': tabs, 'active_tab': None},
            }
        result = {
            'status': 'success',
            'untrusted_web_content': True,
            'metadata': {
                'tabs_count': len(tabs),
                'tabs': tabs,
                'active_tab': bound_driver.default_session_id if bound_driver is not None else None,
            },
        }
        raw_view = str(args.get('view') or '').strip().lower()
        if raw_view in ('html', 'ax', 'text'):
            view = raw_view
        elif args.get('text_only', False):
            view = 'text'
        else:
            view = 'html'
        if not args.get('tabs_only', False) and bound_driver is not None:
            self._note_run_tab(session_key, bound_driver.default_session_id)
            result['metadata']['view'] = view
            if view == 'ax':
                ax_text, ref_map, stats = web_cdp.capture_ax_snapshot(bound_driver, maxchars=24000)
                self._store_tab_refs(session_key, bound_driver.default_session_id, ref_map)
                result['content'] = ax_text
                result['metadata']['refs_count'] = stats.get('refs_count', len(ref_map))
                result['metadata']['ax_source'] = stats.get('ax_source', 'cdp')
            else:
                text_mode = view == 'text'
                result['content'] = page.get_html(bound_driver, cutlist=True, maxchars=35000,
                                                  text_only=text_mode)
                if text_mode and len(result['content']) > 35000 // 3:
                    result['content'] = result['content'][:35000 // 3] + '\n[omitted long content]'
        if args.get('screenshot', False):
            if bound_driver is None:
                result['screenshot_error'] = 'Pass switch_tab_id to capture a screenshot when multiple tabs are open.'
            else:
                self._note_run_tab(session_key, bound_driver.default_session_id)
                try:
                    result['__screenshot_png'] = web_cdp.capture_screenshot(
                        bound_driver, full_page=bool(args.get('full_page', False)),
                    )
                except Exception as exc:
                    result['screenshot_error'] = str(exc)
        return result

    def execute(self, args, *, session_key: str | None = None, cancel_event=None):
        from nova.tools._web import page
        driver = self.connect(cancel_event=cancel_event)
        try:
            sessions = driver.get_all_sessions()
        except ConnectionError:
            self.driver = None
            raise
        if not sessions:
            return {'status': 'error', 'msg': self._disconnected_message(driver)}
        tabs = self._format_tabs(sessions)
        try:
            bound_driver = self._target(driver, sessions, args, session_key=session_key,
                                        for_execute=True, cancel_event=cancel_event)
        except ValueError as exc:
            return {
                'status': 'error',
                'code': 'tab_selection_required' if 'Multiple browser tabs' in str(exc) else 'tab_not_connected',
                'msg': str(exc),
                'candidate_tabs': tabs,
            }
        if bound_driver is not None and not _is_tab_independent_command(args.get('script')):
            self._note_run_tab(session_key, bound_driver.default_session_id)
        action_cmd = web_cdp.parse_action_command(args.get('script'))
        if action_cmd is not None:
            ref_map = self._get_tab_refs(session_key, bound_driver.default_session_id)
            no_monitor_opt = args.get('no_monitor') if 'no_monitor' in args else None
            timeout_opt = args.get('timeout') if 'timeout' in args else None
            res = web_cdp.execute_action_rich(
                action_cmd,
                bound_driver,
                ref_map=ref_map,
                no_monitor=no_monitor_opt,
                timeout=timeout_opt,
                cancel_event=cancel_event,
                monitor_handler=lambda drv, act, cmd, timeout=15: self._handle_monitor_action(
                    drv, act, cmd, session_key=session_key, timeout=timeout,
                ),
            )
            if isinstance(res, dict) and res.get('status') == 'success':
                res.setdefault('untrusted_web_content', True)
            return res
        no_monitor = bool(args.get('no_monitor', False) or _is_protocol_command(args['script']))
        kwargs = {'no_monitor': no_monitor}
        if 'timeout' in args and args['timeout'] is not None:
            kwargs['timeout'] = args['timeout']
        res = page.execute_js_rich(args['script'], bound_driver, **kwargs)
        if isinstance(res, dict) and res.get('status') == 'success':
            res.setdefault('untrusted_web_content', True)
        return res


# GA's default target and monitor are stateful. Serialize whole operations, including
# late workers after an asyncio cancellation, rather than racing a second command.
_bridge = BrowserBridge()


def close_browser_bridge() -> None:
    _bridge.close()


def browser_bridge_status() -> dict:
    return _bridge.status_snapshot()


def browser_bridge_pairing_token() -> dict:
    return _bridge.pairing_token_info()


def _call_bridge_method(bridge, method_name: str, args: dict, *, session_key: str | None, cancel_event):
    fn = getattr(bridge, method_name)
    try:
        return fn(args, session_key=session_key, cancel_event=cancel_event)
    except TypeError:
        return fn(args)


def _call_bridge_connect(bridge, *, cancel_event):
    try:
        return bridge.connect(cancel_event=cancel_event)
    except TypeError:
        return bridge.connect()


def web_tools(*, denied_paths=(), capture_factory=None, bridge=None, attachments=None, session=None):
    bridge = bridge if bridge is not None else _bridge
    denied_paths = tuple(denied_paths)

    def _session_key(ctx) -> str | None:
        key = (
            session
            or getattr(ctx, 'session', None)
            or getattr(ctx, 'runtime_dir', None)
            or getattr(ctx, 'files_dir', None)
            or getattr(ctx, 'workspace', None)
        )
        return str(key) if key else None

    def preview(args, ctx):
        result = {key: args[key] for key in ('script', 'switch_tab_id', 'no_monitor', 'timeout') if key in args}
        proto_cmd = _parse_protocol_command(args.get('script'))
        if proto_cmd is not None:
            result['kind'] = 'protocol'
            result['cmd'] = proto_cmd['cmd']
            result['no_monitor'] = True
        else:
            action_cmd = web_cdp.parse_action_command(args.get('script'))
            if action_cmd is not None:
                result['kind'] = 'action'
                result['action'] = action_cmd['action']
            else:
                result['kind'] = 'js'
        peek = getattr(bridge, 'peek_target_tab', None)
        if callable(peek):
            tab = peek(args, session_key=_session_key(ctx))
            if tab:
                result['target_tab'] = tab
        result['warning'] = 'Runs JavaScript in your logged-in browser; not a workspace sandbox. Saving may overwrite a file.'
        if args.get('save_to_file'):
            ws = Workspace(ctx, denied_paths, threading.Event())
            path = ws.target(args['save_to_file'], allow_missing=True, write=True)
            if not path.parent.is_dir():
                raise ReadError('parent_not_found')
            if path.exists():
                ws.text_file(path)
                if path.stat().st_nlink != 1:
                    raise ReadError('hardlink_denied')
                result['save_to_file_sha256'] = ws.last_sha256
            else:
                result['save_to_file_sha256'] = None
            result['save_to_file'] = ws.relative(path)
        return result

    def bound(result, ctx):
        text = json.dumps(result, ensure_ascii=False, default=str)
        limit = 40000 if ctx.output_limit is None else max(0, ctx.output_limit)
        if len(text) <= limit:
            return result, len(text)
        archive = {}
        if capture_factory is not None:
            try:
                capture = capture_factory(ctx.call_id)
                capture.feed('stdout', text)
                try:
                    archive = capture.finish(preview_truncated=True)
                except TypeError:
                    archive = capture.finish()
            except Exception:
                # Archiving cannot turn a completed browser effect into a retry.
                archive = {'archive_error': 'Could not save full browser result'}
        base = {
            key: result[key]
            for key in (
                'status', 'code', 'tab_id', 'action', 'dispatched', 'saved_to_file', 'save_error',
                'execution_status', 'note', 'untrusted_web_content', 'candidate_tabs',
                'attachments', 'artifact_id', 'screenshot', 'screenshot_error',
            )
            if key in result
        }
        if 'metadata' in result and isinstance(result['metadata'], dict):
            meta = result['metadata']
            if len(encode_json(meta)) <= 600:
                base['metadata'] = meta
            else:
                base['metadata'] = {
                    'tabs_count': meta.get('tabs_count'),
                    'active_tab': meta.get('active_tab'),
                }
        base.update(truncated=True, total_chars=len(text), **archive)
        # Binary search preview length on JSON-escaped size so output_boundary never double-wraps it.
        max_preview = min(limit, 32000)
        lo, hi = 0, min(len(text), max_preview)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            candidate = {**base, 'preview': text[:mid]}
            esc_preview = len(encode_json(text[:mid])) - 2
            if esc_preview <= limit and len(encode_json(candidate)) <= limit + ENVELOPE_CHARS:
                lo = mid
            else:
                hi = mid - 1
        base['preview'] = text[:lo]
        return base, limit

    def _save_result_file(args, ctx, value, stopped, *, save_baseline: tuple[str, str | None] | None = None):
        ws = Workspace(ctx, denied_paths, stopped)
        target = ws.target(args['save_to_file'], allow_missing=True, write=True)
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        write_args = {'path': args['save_to_file'], 'content': text}
        if save_baseline is not None:
            base_kind, base_sha = save_baseline
            if base_kind == 'exists' and base_sha:
                write_args.update(mode='overwrite', expected_hash=base_sha)
            else:
                write_args['mode'] = 'create'
        elif target.exists():
            ws.text_file(target)
            write_args.update(mode='overwrite', expected_hash=ws.last_sha256)
        saved = edit(write_args, ctx, denied_paths)
        if saved.success:
            return ws.relative(target), text[:170], None
        return None, None, saved.content

    async def run(args, ctx, *, execute):
        stopped = threading.Event()
        if ctx.cancelled.is_set():
            stopped.set()
        cancel_watcher = None
        if isinstance(ctx.cancelled, asyncio.Event) and not stopped.is_set():
            async def _watch_cancel():
                await ctx.cancelled.wait()
                stopped.set()

            cancel_watcher = asyncio.create_task(_watch_cancel())

        class _ThreadCancel:
            def is_set(self) -> bool:
                return stopped.is_set() or ctx.cancelled.is_set()

            def wait(self, timeout: float | None = None) -> bool:
                if self.is_set():
                    return True
                if isinstance(ctx.cancelled, asyncio.Event):
                    return bool(stopped.wait(timeout))
                if timeout is None:
                    while not self.is_set():
                        stopped.wait(0.05)
                    return True
                deadline = time.monotonic() + max(0.0, float(timeout))
                while not self.is_set():
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        return False
                    stopped.wait(min(0.05, rem))
                return True

        thread_cancel = _ThreadCancel()
        dispatched = False
        session_key = _session_key(ctx)
        save_baseline: tuple[str, str | None] | None = None

        def work():
            nonlocal dispatched, save_baseline
            with bridge.lock:
                if thread_cancel.is_set():
                    return ToolResult({'status': 'cancelled'}, success=False, effect='none')
                try:
                    if execute:
                        # Validate output destination & capture pre-execution baseline before browser action.
                        prev_info = preview(args, ctx)
                        if args.get('save_to_file'):
                            base_sha = prev_info.get('save_to_file_sha256')
                            save_baseline = ('exists', str(base_sha)) if base_sha else ('missing', None)
                    _call_bridge_connect(bridge, cancel_event=thread_cancel)
                    if thread_cancel.is_set():
                        return ToolResult({'status': 'cancelled'}, success=False, effect='none')
                    dispatched = execute
                    result = _call_bridge_method(
                        bridge,
                        'execute' if execute else 'scan',
                        args,
                        session_key=session_key,
                        cancel_event=thread_cancel,
                    )
                except Exception as exc:
                    return ToolResult({'status': 'error', 'msg': str(exc)}, success=False,
                                      effect='unknown' if dispatched else 'none')
                status = result.get('status')
                dispatched_flag = result.get('dispatched')
                if not execute:
                    effect = 'none'
                elif status in ('error', 'cancelled'):
                    effect = 'none'
                elif status == 'unknown':
                    effect = 'unknown'
                elif status == 'failed':
                    effect = 'none' if dispatched_flag is False else 'unknown'
                elif status == 'success':
                    effect = 'confirmed'
                else:
                    effect = 'unknown'
                return ToolResult(result, success=status == 'success', effect=effect)
        try:
            outcome = await asyncio.to_thread(work)
            result = dict(outcome.content)
            png_bytes = result.pop('__screenshot_png', None)
            if isinstance(png_bytes, (bytes, bytearray)) and png_bytes:
                # SQLite Store connection belongs to the event-loop thread; register screenshot attachment here.
                if attachments is not None and session is not None:
                    try:
                        meta = result.get('metadata') if isinstance(result.get('metadata'), dict) else {}
                        tab_tag = str(meta.get('active_tab') or result.get('tab_id') or 'active')
                        record = attachments.import_bytes(
                            session,
                            bytes(png_bytes),
                            name=f'web-tab-{tab_tag}.png',
                            call_id=ctx.call_id or None,
                        )
                        ident = record['id']
                        result['artifact_id'] = ident
                        result['attachments'] = [{'artifact_id': ident}]
                        result['screenshot'] = f'[image:{ident}] ({len(png_bytes)} bytes)'
                    except Exception as exc:
                        result['screenshot_error'] = str(exc)
                else:
                    result['screenshot_error'] = 'Attachment service unavailable; cannot register screenshot.'
            # Save only on the live event-loop path (offloaded to thread). A cancelled worker cannot write later.
            if execute and outcome.success and args.get('save_to_file') and 'js_return' in result:
                try:
                    rel_path, snippet, save_err = await asyncio.to_thread(
                        _save_result_file, args, ctx, result['js_return'], stopped,
                        save_baseline=save_baseline,
                    )
                    if save_err is None:
                        result['saved_to_file'] = rel_path
                        result['js_return'] = snippet
                    else:
                        result['save_error'] = save_err
                except (OSError, ValueError, ReadError) as exc:
                    result['save_error'] = str(exc)
            if 'save_error' in result:
                result.update(
                    status='partial_failure',
                    execution_status=outcome.content.get('status'),
                    note='Browser execution already succeeded; only save_to_file failed. Do not replay the browser script.',
                )
            bounded, output_chars = bound(result, ctx)
            return ToolResult(bounded, success=outcome.success and 'save_error' not in result,
                              effect=outcome.effect, output_chars=output_chars)
        finally:
            stopped.set()
            if cancel_watcher is not None:
                cancel_watcher.cancel()
                await asyncio.gather(cancel_watcher, return_exceptions=True)

    async def scan(args, ctx):
        return await run(args, ctx, execute=False)

    async def execute(args, ctx):
        return await run(args, ctx, execute=True)

    from nova.tools.trust import bind_approval
    return [bind_approval(Tool('web_scan', scan, may_have_effect=False, output_limit=12000,
                 description='Read logged-in browser tabs, simplified HTML/text (view="html"|"ax"|"text"), compact accessibility tree with [eN] refs, and optional visual screenshot attachment (screenshot=true).',
                 schema={'type': 'object', 'properties': {
                     'switch_tab_id': {'type': 'string'}, 'tabs_only': {'type': 'boolean'},
                     'text_only': {'type': 'boolean'},
                     'view': {'type': 'string', 'enum': ['html', 'ax', 'text']},
                     'screenshot': {'type': 'boolean'}, 'full_page': {'type': 'boolean'}},
                     'additionalProperties': False},
                 guidance=('多标签未绑定时先 tabs_only=true 列页再传 switch_tab_id；导航后重新 web_scan；复杂交互优先 view="ax" 获取 [eN] 编号，纯文本用 view="text"，视觉问题可加 screenshot=true（full_page 仅在 screenshot=true 时有效）。',)), 'workspace_read'),
            bind_approval(Tool('web_execute_js', execute, requires_approval=True, preview=preview, output_limit=8000,
                 description='Run JS, JSON bridge cmd (tabs/cookies/cdp/batch/contentSettings), or semantic CDP action ({"action":"click|dblclick|right_click|hover|type|fill|press|scroll|wait_for|dialog|monitor_start|monitor_read|monitor_stop",...}) in the logged-in browser. Use no_monitor=true for reads; save_to_file writes js_return.',
                 schema={'type': 'object', 'properties': {
                     'script': {'type': 'string', 'minLength': 1, 'maxLength': 60000},
                     'summary': {'type': 'string', 'maxLength': 60},
                     'switch_tab_id': {'type': 'string'}, 'no_monitor': {'type': 'boolean'},
                     'timeout': {'type': 'number', 'minimum': 1, 'maximum': 120},
                     'save_to_file': {'type': 'string', 'minLength': 1, 'maxLength': 512}},
                     'required': ['script'], 'additionalProperties': False},
                 guidance=('交互优先用 semantic action（如 {"action":"click","ref":"e5"} / {"action":"fill","ref":"e2","text":"..."} / {"action":"wait_for","selector":"..."} / {"action":"monitor_start|read|stop"}），需底层脚本时再写 JS 或 JSON bridge cmd；导航与读取分步，超时/unknown 先核查再重试。',)), 'browser_execute')]


def web_browser_plugin(*, denied_paths=(), capture_factory=None, bridge=None, attachments=None, session=None):
    """Opt-in logged-in browser bridge plugin (`web_scan` / `web_execute_js`)."""
    from nova.core.plugins import Lifecycle, PluginSpec, ToolGroupSpec

    active_bridge = bridge if bridge is not None else _bridge
    bound_session = {'key': str(session) if session else None}

    def _bind(controller):
        if not bound_session['key']:
            sid = getattr(controller, 'session', None)
            if sid:
                bound_session['key'] = str(sid)

    async def _finish_run():
        release = getattr(active_bridge, 'release_session_debuggers', None)
        if callable(release):
            await asyncio.to_thread(release, bound_session['key'])

    return PluginSpec(
        'web.browser',
        tools=tuple(web_tools(
            denied_paths=denied_paths,
            capture_factory=capture_factory,
            bridge=bridge,
            attachments=attachments,
            session=session,
        )),
        tool_groups=(
            ToolGroupSpec('browser', '操控用户已登录浏览器标签页与执行JS', ('web_scan', 'web_execute_js')),
        ),
        bind=_bind,
        lifecycle=Lifecycle(finish_run=_finish_run, close=_finish_run),
    )

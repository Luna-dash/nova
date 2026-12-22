"""Local WebSocket + authenticated HTTP bridge for NOVA's Chromium extension (nova-web-2)."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import secrets
import socket
import tempfile
import threading
import time
from typing import Any
import uuid

import bottle
from bottle import request
import requests
from simple_websocket_server import WebSocket, WebSocketServer

_LOG = logging.getLogger(__name__)

_ALLOWED_WS_ORIGIN_PREFIXES = (
    'chrome-extension://',
    'moz-extension://',
    'safari-web-extension://',
    'extension://',
)
DEFAULT_BRIDGE_PORT = 18765


def default_bridge_port() -> int:
    """Resolve the default local browser bridge port (override via NOVA_WEB_BRIDGE_PORT)."""
    raw = os.environ.get('NOVA_WEB_BRIDGE_PORT', '').strip()
    if raw:
        try:
            port = int(raw)
            if 1024 <= port <= 65534:
                return port
        except ValueError:
            pass
    return DEFAULT_BRIDGE_PORT


def expected_extension_version() -> str:
    """Return the version of the bundled NOVA WebLink extension."""
    manifest = Path(__file__).resolve().parent / 'extension' / 'manifest.json'
    try:
        data = json.loads(manifest.read_text(encoding='utf-8'))
        ver = str(data.get('version') or '').strip()
        if ver:
            return ver
    except Exception:
        pass
    return '2.2'


def version_tuple(raw: str | None) -> tuple[int, ...]:
    if not raw:
        return ()
    parts: list[int] = []
    for chunk in str(raw).strip().split('.'):
        digits = ''.join(ch for ch in chunk if ch.isdigit())
        if not digits:
            break
        parts.append(int(digits))
    return tuple(parts)


def is_allowed_ws_origin(origin) -> bool:
    """Allow local extension origins or non-browser local clients (no Origin header); reject web origins (CSWSH)."""
    if origin is None:
        return True
    if not isinstance(origin, str):
        return False
    low = origin.strip().lower()
    return any(low.startswith(prefix) for prefix in _ALLOWED_WS_ORIGIN_PREFIXES)


def _default_token_path(port: int) -> Path:
    from nova.directories import default_data_directory
    return default_data_directory() / 'state' / f'web-bridge-{port}.token'


def _default_ws_secret_path(port: int) -> Path:
    from nova.directories import default_data_directory
    return default_data_directory() / 'state' / f'web-bridge-{port}.ws-secret'


def ws_secret_path_for(port: int | None = None) -> Path:
    resolved_port = default_bridge_port() if port is None else int(port)
    return _default_ws_secret_path(resolved_port)


def ensure_ws_pairing_token(port: int | None = None) -> tuple[str, Path]:
    """Return (pairing_token, secret_path), initializing the persistent secret file if missing."""
    path = ws_secret_path_for(port)
    return _load_or_create_ws_secret(path), path


def _ws_hmac(secret: str, message: str) -> str:
    return hmac.new(secret.encode('utf-8'), message.encode('utf-8'), hashlib.sha256).hexdigest()


def _load_or_create_ws_secret(path: Path) -> str:
    env_tok = os.environ.get('NOVA_WEB_BRIDGE_WS_TOKEN', '').strip()
    if env_tok:
        return env_tok
    existing = _read_token_file(path)
    if existing:
        return existing
    token = secrets.token_urlsafe(32)
    try:
        _write_token_file(path, token)
    except OSError as exc:
        _LOG.debug('Could not write persistent web bridge WS secret %s: %s', path, exc)
    return token


def _write_token_file(path: Path, token: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix='.web_bridge_', suffix='.tmp', dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as handle:
            handle.write(token + '\n')
            handle.flush()
        if os.name != 'nt':
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _read_token_file(path: Path) -> str:
    try:
        return path.read_text(encoding='utf-8').strip()
    except OSError:
        return ''


class _ExclusiveWebSocketServer(WebSocketServer):
    """WebSocketServer that prevents Windows port hijacking via SO_EXCLUSIVEADDRUSE."""

    def __init__(self, host, port, websocketclass, select_interval=0.1):
        self.websocketclass = websocketclass
        if not host:
            host = '127.0.0.1'
        host_info = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM, socket.IPPROTO_TCP, socket.AI_PASSIVE)
        self.serversocket = socket.socket(host_info[0][0], host_info[0][1], host_info[0][2])
        if os.name == 'nt' and hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            self.serversocket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            self.serversocket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.serversocket.bind(host_info[0][4])
        self.serversocket.listen(self.request_queue_size)
        self.select_interval = select_interval
        self.connections = {}
        self.listeners = [self.serversocket]
        self._using_ssl = False
        self.context = None


class Session:
    def __init__(self, session_id, info, client=None):
        self.id = session_id
        self.info = info
        self.connect_at = time.time()
        self.disconnect_at = None
        self.type = info.get('type', 'ws')
        self.ws_client = client if self.type in ('ws', 'ext_ws') else None
        self.http_queue = client if self.type == 'http' else None

    @property
    def url(self):
        return self.info.get('url', '')

    def is_active(self):
        return self.disconnect_at is None

    def reconnect(self, client, info):
        self.info = info
        self.type = info.get('type', 'ws')
        if self.type in ('ws', 'ext_ws'):
            self.ws_client = client
            self.http_queue = None
        self.connect_at = time.time()
        self.disconnect_at = None

    def mark_disconnected(self):
        if self.disconnect_at is None:
            _LOG.debug('Tab disconnected: %s (Session: %s)', self.url, self.id)
        self.disconnect_at = time.time()


class TMWebDriver:
    def __init__(
        self,
        host: str = '127.0.0.1',
        port: int | None = None,
        *,
        token_path: Path | None = None,
        ws_secret_path: Path | None = None,
    ):
        resolved_port = default_bridge_port() if port is None else int(port)
        self.host, self.port = host, resolved_port
        self.sessions: dict[str, Session] = {}
        self.results: dict[str, dict] = {}
        self.acks: dict[str, bool] = {}
        self.pending: set[str] = set()
        self._exec_events: dict[str, threading.Event] = {}
        self.result_lock = threading.RLock()
        self._exec_lock = threading.Lock()
        self._stop_event = threading.Event()
        self.default_session_id = None
        self.latest_session_id = None
        self.server = None
        self._ws_thread = None
        self._http_server = None
        self._token_path = Path(token_path) if token_path is not None else _default_token_path(resolved_port)
        self._ws_secret_path = Path(ws_secret_path) if ws_secret_path is not None else _default_ws_secret_path(resolved_port)
        self._link_token = ''
        self._ws_token = ''
        self.extension_version: str | None = None
        self.last_auth_error: str | None = None
        self.last_auth_error_at: float | None = None
        self._remote_dead = False
        self.is_remote = False
        self.remote = f'http://{self.host}:{self.port + 1}/link'

        try:
            self._link_token = secrets.token_urlsafe(32)
            self._ws_token = _load_or_create_ws_secret(self._ws_secret_path)
            self.start_ws_server()
            self.start_http_server()
            try:
                _write_token_file(self._token_path, self._link_token)
            except OSError as exc:
                _LOG.debug('Could not write web bridge token file %s: %s', self._token_path, exc)
        except OSError:
            # Port already bound by an existing master bridge; attach in remote mode.
            self._link_token = ''
            self.close()
            self._stop_event = threading.Event()
            self.is_remote = True

    @property
    def ws_auth_token(self) -> str:
        return self._ws_token

    def _wake_all_waiters(self) -> None:
        events = getattr(self, '_exec_events', None)
        if not events:
            return
        with self.result_lock:
            for evt in list(events.values()):
                evt.set()

    def start_http_server(self):
        self.app = app = bottle.Bottle()

        @app.hook('before_request')
        def reject_web_origin_and_require_token():
            def _deny():
                # Drain small request body before returning 403 so Windows wsgiref doesn't send TCP RST.
                try:
                    clen = min(65536, max(0, int(request.environ.get('CONTENT_LENGTH') or 0)))
                    if clen:
                        request.environ['wsgi.input'].read(clen)
                except Exception:
                    pass
                bottle.abort(403)
            if request.headers.get('Origin') is not None:
                _deny()
            auth = request.headers.get('Authorization') or ''
            expected = f'Bearer {self._link_token}'
            if not self._link_token or not hmac.compare_digest(auth, expected):
                _deny()

        @app.route('/link', method=['POST'])
        def link():
            data = request.json
            if not isinstance(data, dict):
                bottle.abort(400)
            cmd = data.get('cmd')
            if cmd == 'capabilities':
                return {
                    'protocol': 'nova-web-2',
                    'port': self.port,
                    'extension_version': self.extension_version,
                    'expected_extension_version': expected_extension_version(),
                    'last_auth_error': self.last_auth_error,
                }
            if cmd == 'get_all_sessions':
                return json.dumps({'r': self.get_all_sessions()}, ensure_ascii=False)
            if cmd == 'execute_js':
                session_id = data.get('sessionId')
                code = data.get('code')
                timeout = float(data.get('timeout', 10.0))
                with self._exec_lock:
                    try:
                        result = self.execute_js(code, timeout=timeout, session_id=session_id)
                    except Exception as exc:
                        err = exc.args[0] if exc.args else str(exc)
                        if isinstance(err, dict) and 'partial_results' in err:
                            return json.dumps(
                                {'r': {'error': err.get('message', str(exc)), 'partial_results': err['partial_results']}},
                                ensure_ascii=False,
                            )
                        return json.dumps({'r': {'error': str(exc)}}, ensure_ascii=False)
                return json.dumps({'r': result}, ensure_ascii=False)
            return 'ok'

        from socketserver import ThreadingMixIn
        from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

        class _T(ThreadingMixIn, WSGIServer):
            allow_reuse_address = False
            daemon_threads = True

            def server_bind(self):
                if os.name == 'nt' and hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
                    self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                super().server_bind()

        class _H(WSGIRequestHandler):
            def log_request(self, *a):
                pass

        # Bind synchronously so port conflicts are detected immediately and server is ready on return.
        self._http_server = make_server(self.host, self.port + 1, app, server_class=_T, handler_class=_H)
        http_thread = threading.Thread(target=self._http_server.serve_forever, daemon=True, name='nova-web-http')
        http_thread.start()

    def clean_sessions(self):
        now = time.time()
        with self.result_lock:
            stale = [
                sid for sid, session in self.sessions.items()
                if not session.is_active() and session.disconnect_at is not None and now - session.disconnect_at > 600
            ]
            for sid in stale:
                self.sessions.pop(sid, None)

    def start_ws_server(self) -> None:
        driver = self

        class JSExecutor(WebSocket):
            def handle(self) -> None:
                try:
                    data = json.loads(self.data)
                    if not isinstance(data, dict):
                        return
                    msg_type = data.get('type')
                    if not getattr(self, '_authenticated', False):
                        if msg_type != 'auth_hello':
                            driver.last_auth_error = 'unauthenticated_client'
                            driver.last_auth_error_at = time.time()
                            self.send_message(json.dumps({'type': 'auth_error', 'error': 'Authentication required'}))
                            self.close()
                            return
                        client_nonce = str(data.get('client_nonce') or '')
                        proof = str(data.get('proof') or '')
                        server_nonce = getattr(self, '_server_nonce', '')
                        secret = driver._ws_token
                        expected = _ws_hmac(secret, f'client:{server_nonce}:{client_nonce}') if (secret and len(client_nonce) >= 16) else ''
                        if not expected or not hmac.compare_digest(proof, expected):
                            _LOG.debug('Rejected unauthenticated WS client from %s', self.address)
                            driver.last_auth_error = 'invalid_pairing_token'
                            driver.last_auth_error_at = time.time()
                            self.send_message(json.dumps({'type': 'auth_error', 'error': 'Invalid pairing token'}))
                            self.close()
                            return
                        self._authenticated = True
                        driver.last_auth_error = None
                        driver.last_auth_error_at = None
                        server_proof = _ws_hmac(secret, f'server:{server_nonce}:{client_nonce}')
                        self.send_message(json.dumps({'type': 'auth_ok', 'server_proof': server_proof}))
                        return
                    if msg_type == 'ping':
                        return
                    if msg_type == 'ready':
                        session_id = str(data.get('sessionId') or '')
                        if session_id:
                            session_info = {
                                'url': data.get('url'), 'title': data.get('title', ''),
                                'connected_at': time.time(), 'type': 'ws',
                            }
                            driver._register_client(session_id, self, session_info)
                    elif msg_type in ('ext_ready', 'tabs_update'):
                        ext_ver = str(data.get('extension_version') or '').strip()
                        if ext_ver:
                            driver.extension_version = ext_ver
                        tabs = data.get('tabs') or []
                        current_tab_ids = {str(tab['id']) for tab in tabs if isinstance(tab, dict) and 'id' in tab}
                        _LOG.debug('Received %s: %d tabs', msg_type, len(current_tab_ids))
                        with driver.result_lock:
                            for sid, sess in list(driver.sessions.items()):
                                if sess.type == 'ext_ws' and sess.ws_client == self and sid not in current_tab_ids:
                                    sess.mark_disconnected()
                            for tab in tabs:
                                if not isinstance(tab, dict) or 'id' not in tab:
                                    continue
                                session_id = str(tab['id'])
                                session_info = {
                                    'url': tab.get('url'), 'title': tab.get('title', ''),
                                    'connected_at': time.time(), 'type': 'ext_ws',
                                }
                                sess = driver.sessions.get(session_id)
                                if sess and sess.is_active() and sess.ws_client == self:
                                    sess.info = session_info
                                else:
                                    driver._register_client(session_id, self, session_info)
                        driver._wake_all_waiters()
                    elif msg_type == 'ack':
                        driver._accept_ack(data.get('id', ''))
                    elif msg_type == 'result':
                        driver._accept_result(
                            data.get('id'),
                            {'success': True, 'data': data.get('result'), 'newTabs': data.get('newTabs', [])},
                        )
                    elif msg_type == 'error':
                        payload = {'success': False, 'data': data.get('error'), 'newTabs': data.get('newTabs', [])}
                        if 'results' in data:
                            payload['partial_results'] = data.get('results')
                        driver._accept_result(data.get('id'), payload)
                except Exception as exc:
                    _LOG.debug('Error handling WS message: %s', exc)

            def connected(self):
                headers = getattr(getattr(self, 'request', None), 'headers', None)
                origin = headers.get('Origin') if headers is not None else None
                peer_ip = self.address[0] if isinstance(self.address, tuple) and self.address else ''
                if peer_ip not in ('127.0.0.1', '::1', '') or not is_allowed_ws_origin(origin):
                    _LOG.debug('Rejected WS connection from %s origin=%r', self.address, origin)
                    raise ValueError('Forbidden WebSocket origin')
                self._authenticated = False
                self._server_nonce = secrets.token_hex(16)
                self.send_message(json.dumps({'type': 'auth_challenge', 'nonce': self._server_nonce}))
                _LOG.debug('New WS connection from %s (challenge sent)', self.address)

            def handle_close(self):
                _LOG.debug('WS connection closed: %s', self.address)
                driver._unregister_client(self)

        self.server = _ExclusiveWebSocketServer(self.host, self.port, JSExecutor, select_interval=0.1)

        def serve():
            while not self._stop_event.is_set():
                try:
                    self.server.handle_request()
                except OSError:
                    if self._stop_event.is_set():
                        break
                    _LOG.debug('WS server socket error', exc_info=True)
                    break
                except Exception:
                    if self._stop_event.is_set():
                        break
                    _LOG.debug('WS server loop error', exc_info=True)

        self._ws_thread = threading.Thread(target=serve, daemon=True, name='nova-web-ws')
        self._ws_thread.start()
        _LOG.debug('WebSocket server running on ws://%s:%s', self.host, self.port)

    def close(self) -> None:
        stop_ev = getattr(self, '_stop_event', None)
        if stop_ev is not None:
            stop_ev.set()
        self._wake_all_waiters()
        if getattr(self, '_http_server', None) is not None:
            try:
                self._http_server.shutdown()
                self._http_server.server_close()
            except Exception:
                pass
            self._http_server = None
        ws_thread = getattr(self, '_ws_thread', None)
        if ws_thread is not None and ws_thread.is_alive():
            ws_thread.join(timeout=1.0)
            self._ws_thread = None
        if getattr(self, 'server', None) is not None:
            try:
                self.server.close()
            except Exception:
                pass
            self.server = None
        if getattr(self, '_link_token', '') and getattr(self, '_token_path', None) is not None:
            try:
                if _read_token_file(self._token_path) == self._link_token:
                    self._token_path.unlink(missing_ok=True)
            except OSError:
                pass
            self._link_token = ''

    def _register_client(self, session_id: str, client: WebSocket, session_info) -> None:
        with self.result_lock:
            is_new_session = session_id not in self.sessions
            if is_new_session:
                session = Session(session_id, session_info, client)
                self.sessions[session_id] = session
                _LOG.debug('New tab connected: %s (Session: %s)', session.url, session_id)
            else:
                session = self.sessions[session_id]
                session.reconnect(client, session_info)
                _LOG.debug('Tab reconnected: %s (Session: %s)', session.url, session_id)
            self.latest_session_id = session_id
            if self.default_session_id is None:
                self.default_session_id = session_id

    def _unregister_client(self, client: WebSocket) -> None:
        with self.result_lock:
            for session in self.sessions.values():
                if session.ws_client == client:
                    session.mark_disconnected()
            if not any(s.is_active() and s.type == 'ext_ws' for s in self.sessions.values()):
                self.extension_version = None
        self._wake_all_waiters()

    def bridge_diagnostics(self) -> dict[str, Any]:
        """Return non-secret bridge diagnostics (works for both local master and remote client)."""
        expected_ver = expected_extension_version()
        if self.is_remote:
            try:
                caps = self._remote_cmd({'cmd': 'capabilities'}, timeout=3.0)
                if isinstance(caps, dict):
                    return {
                        'port': int(caps.get('port') or self.port),
                        'extension_version': caps.get('extension_version'),
                        'expected_extension_version': str(caps.get('expected_extension_version') or expected_ver),
                        'last_auth_error': caps.get('last_auth_error'),
                    }
            except Exception:
                pass
        return {
            'port': self.port,
            'extension_version': self.extension_version,
            'expected_extension_version': expected_ver,
            'last_auth_error': self.last_auth_error,
        }

    def _accept_result(self, exec_id, result):
        with self.result_lock:
            if exec_id in self.pending:
                self.results[exec_id] = result
                evt = getattr(self, '_exec_events', {}).get(exec_id)
                if evt is not None:
                    evt.set()

    def _accept_ack(self, exec_id):
        with self.result_lock:
            if exec_id in self.pending:
                self.acks[exec_id] = True

    def execute_js(self, code, timeout=15, session_id=None, *, cancel_event=None) -> Any:
        explicit = session_id is not None
        if session_id is None:
            session_id = str(self.default_session_id)
        if self.is_remote:
            if self._remote_cmd({'cmd': 'capabilities'}).get('protocol') != 'nova-web-2':
                raise RuntimeError('Incompatible browser master; use a NOVA nova-web-2 bridge, not the legacy GA master.')
            response = self._remote_cmd(
                {'cmd': 'execute_js', 'sessionId': session_id, 'code': code, 'timeout': str(timeout)},
                timeout=max(30.0, float(timeout) + 10.0),
            ).get('r', {})
            if response.get('error') and response.get('status') != 'unknown':
                if 'partial_results' in response:
                    raise Exception({'message': response['error'], 'partial_results': response['partial_results']})
                raise Exception(response['error'])
            return response

        with self.result_lock:
            session = self.sessions.get(session_id)
        if explicit and (not session or not session.is_active()):
            raise ValueError(f'Browser tab {session_id} is not connected; no command dispatched.')
        if not session or not session.is_active():
            raise ValueError(f'Browser tab {session_id} is not connected; call web_scan or pass switch_tab_id.')

        tp = session.type
        if tp not in ('ws', 'ext_ws'):
            raise ValueError(f'Unsupported session type: {tp}')
        exec_id = str(uuid.uuid4())
        payload_dict = {'id': exec_id, 'code': code}
        if tp == 'ext_ws':
            payload_dict['tabId'] = int(session.id)
        payload = json.dumps(payload_dict)
        evt = threading.Event()
        events = getattr(self, '_exec_events', None)

        with self.result_lock:
            self.pending.add(exec_id)
            if events is not None:
                events[exec_id] = evt
        try:
            session.ws_client.send_message(payload)
            deadline = time.monotonic() + float(timeout)
            self.clean_sessions()

            while True:
                with self.result_lock:
                    if exec_id in self.results:
                        result = self.results.pop(exec_id)
                        self.acks.pop(exec_id, None)
                        break
                    acked = exec_id in self.acks
                if cancel_event is not None and cancel_event.is_set():
                    return {
                        'status': 'unknown' if acked else 'cancelled',
                        'error': 'Cancelled while waiting for browser execution result.' if acked else 'Cancelled.',
                        'execution_id': exec_id,
                        'acknowledged': acked,
                    }
                if not session.is_active():
                    if acked:
                        return {
                            'status': 'unknown',
                            'error': 'Browser tab disconnected after acknowledgment; action outcome is uncertain.',
                            'execution_id': exec_id,
                            'acknowledged': True,
                        }
                    raise ConnectionError('Browser tab disconnected before acknowledgment.')
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return {
                        'status': 'unknown',
                        'error': f'No execution result in {timeout}s; browser actions may still occur.',
                        'execution_id': exec_id,
                        'acknowledged': acked,
                    }
                evt.wait(timeout=min(0.2, rem))
                evt.clear()

            if not result['success']:
                if result.get('partial_results') is not None:
                    raise Exception({'message': result['data'], 'partial_results': result['partial_results']})
                raise Exception(result['data'])
            rr = {'data': result['data']}
            newtabs = result.get('newTabs', [])
            for item in newtabs:
                if isinstance(item, dict):
                    item.pop('ts', None)
            if newtabs:
                rr['newTabs'] = newtabs
            return rr
        finally:
            with self.result_lock:
                self.pending.discard(exec_id)
                self.results.pop(exec_id, None)
                self.acks.pop(exec_id, None)
                if events is not None:
                    events.pop(exec_id, None)

    def _remote_cmd(self, cmd, *, timeout: float = 30.0):
        token = _read_token_file(self._token_path) if getattr(self, '_token_path', None) else ''
        headers = {'Content-Type': 'application/json'}
        if token:
            headers['Authorization'] = f'Bearer {token}'
        try:
            resp = requests.post(self.remote, headers=headers, json=cmd, timeout=timeout)
            if resp.status_code == 403:
                raise PermissionError('NOVA 浏览器桥接鉴权失败（本地令牌不匹配或版本不兼容）')
            resp.raise_for_status()
            return resp.json()
        except requests.exceptions.ConnectionError as exc:
            self._remote_dead = True
            raise ConnectionError('NOVA 浏览器桥接服务未运行，请确认浏览器扩展已连接或已启动 NOVA 桥接服务') from exc
        except requests.exceptions.RequestException as exc:
            raise ConnectionError(f'NOVA 浏览器桥接请求失败: {exc}') from exc

    def get_all_sessions(self):
        if self.is_remote:
            if self._remote_cmd({'cmd': 'capabilities'}).get('protocol') != 'nova-web-2':
                raise RuntimeError('Incompatible browser master; use a NOVA nova-web-2 bridge, not the legacy GA master.')
            return self._remote_cmd({'cmd': 'get_all_sessions'}).get('r', [])
        with self.result_lock:
            return [
                {'id': session.id, **session.info}
                for session in self.sessions.values()
                if session.is_active()
            ]

    def get_session_dict(self):
        return {session['id']: session['url'] for session in self.get_all_sessions()}

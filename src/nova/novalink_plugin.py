"""NovaLink Protocol v3 host connector plugin built on novalink-agent & DesktopPortal.

Provides isolated remote access via the NovaLink relay platform without
reimplementing tunnel/framing/flow-control primitives.
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import socket
import time
from typing import Any, Awaitable, Callable
from urllib.parse import parse_qs, urlsplit
import webbrowser

from nova.bridge.novalink_adapter import NovaLinkBridgeAdapter, format_novalink_event
from nova.bridge_policy import DelegationParentCache
from nova.novalink_agy import (
    NovaAgyEventSync,
    NovaAgyWorkload,
    attach_nova_agy,
)
from nova.remote_desktop import DesktopPortal, PortalError
from novalink_agent import (
    FileTokenBackend,
    KeyringTokenBackend,
    NovaLinkHost,
    StreamHandle,
    TokenBackend,
    WorkloadAdapter,
    WorkloadRequest,
    WorkloadResponse,
    pair_finish,
    pair_poll,
    pair_start,
)
from novalink_protocol.manifest import WorkloadSpec

CONNECTOR_VERSION = '3.0.0'
WORKLOAD_UI_ENTRY = '/workloads/nova-workload.js'


def chat_workload_asset_path() -> Path:
    """Return the canonical path to the packaged NOVA Chat remote web workload module."""
    return Path(__file__).resolve().parent / 'novalink_web' / 'nova-workload.js'
_PAIR_CODE_RE = re.compile(r'^[A-F0-9]{10}$')
_STREAM_SESSION_RE = re.compile(r'^/(?:stream|api)/sessions/([A-Za-z0-9_-]{1,128})(?:/live)?$')
_SESSION_PATH_RE = re.compile(r'^/api/sessions/([A-Za-z0-9_-]{1,128})(?:/([a-z-]+))?$')


def _build_pair_confirm_url(base_origin: str, raw_confirm_url: Any, code: str) -> str:
    """Return a validated confirmation URL pre-filled with the one-time pairing code."""
    base = base_origin.rstrip('/')
    confirm_base = f'{base}/devices'
    if isinstance(raw_confirm_url, str) and raw_confirm_url.strip():
        candidate = raw_confirm_url.strip().split('?', 1)[0].rstrip('/')
        parsed_cand = urlsplit(candidate)
        parsed_base = urlsplit(base)
        if parsed_cand.scheme == parsed_base.scheme and parsed_cand.netloc == parsed_base.netloc and parsed_cand.path == '/devices':
            confirm_base = f'{parsed_cand.scheme}://{parsed_cand.netloc}/devices'
    return f'{confirm_base}?code={code}'


def _validate_external_pair_url(url: str, expected_origin: str) -> bool:
    if not isinstance(url, str) or not url:
        return False
    parsed = urlsplit(url)
    base = urlsplit(expected_origin)
    return parsed.scheme == base.scheme and parsed.netloc == base.netloc and parsed.path == '/devices'
def validate_novalink_origin(raw: str) -> str:
    """Validate and normalize a NovaLink server base URL (HTTPS or loopback HTTP)."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError('服务器地址不能为空')
    text = raw.strip()
    if re.search(r'[\s\x00-\x1f\x7f\\?#]', text):
        raise ValueError('服务器地址不能包含空白、反斜线、查询参数或片段')
    try:
        parsed = urlsplit(text)
        port = parsed.port
    except ValueError as exc:
        raise ValueError('服务器地址或端口无效') from exc
    host = (parsed.hostname or '').lower()
    if parsed.scheme not in ('https', 'http') or not host or port == 0 or parsed.netloc.endswith(':'):
        raise ValueError('服务器地址必须为有效 URL（仅支持 https:// 或本地 loopback http://）')
    if parsed.username is not None or parsed.path not in ('', '/') or '%' in host:
        raise ValueError('服务器地址不能包含路径、转义字符或凭据')
    if parsed.scheme == 'http' and host not in ('127.0.0.1', 'localhost', '::1'):
        raise ValueError('非本机地址必须使用 https:// 加密连接')
    authority = f'[{host}]' if ':' in host else host
    if port is not None and port != (443 if parsed.scheme == 'https' else 80):
        authority += f':{port}'
    return f'{parsed.scheme}://{authority}'


def _meta_path(home: Path | None) -> Path | None:
    return Path(home) / 'novalink_identity.json' if home is not None else None


def _read_meta(home: Path | None) -> dict[str, Any]:
    path = _meta_path(home)
    if path is None or not path.is_file():
        return {}
    with contextlib.suppress(OSError, ValueError, TypeError):
        raw = json.loads(path.read_text(encoding='utf-8'))
        if isinstance(raw, dict):
            return raw
    # A damaged preferences file is not permission to use an environment fallback.
    return {'origin': None}


def _write_meta(home: Path, patch: dict[str, Any]) -> dict[str, Any]:
    path = _meta_path(home)
    assert path is not None
    path.parent.mkdir(parents=True, exist_ok=True)
    data = _read_meta(home)
    data.update(patch)
    tmp = path.with_name(f'.novalink_identity.{secrets.token_hex(6)}.tmp')
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(OSError):
            if tmp.exists():
                tmp.unlink()
    return data


def _default_token_backend(home: Path | None, state_dir: Path) -> TokenBackend:
    if os.name == 'nt' and home is not None:
        key = hashlib.sha256(str(state_dir.resolve()).casefold().encode('utf-8')).hexdigest()[:24]
        return KeyringTokenBackend(service_prefix=f'Nova Desktop NovaLink/{key}', fallback_path=None)
    return FileTokenBackend(state_dir / 'tokens.json')


class NovaDesktopWorkload(WorkloadAdapter):
    """Exposes NOVA's DesktopPortal HTTP API and live progress streams to NovaLinkHost."""

    def __init__(
        self,
        bridge: Any,
        portal: DesktopPortal | None = None,
        *,
        workload_id: str = 'nova',
        title: str = 'NOVA',
        ui_entry: str = WORKLOAD_UI_ENTRY,
    ):
        spec = WorkloadSpec(
            id=workload_id,
            title=title,
            kind='react-package',
            ui_package='@nova/workload',
            ui_entry=ui_entry,
            capabilities=(
                'control_events',
                'generic_stream',
                'bridge_v2',
                'resumable_upload',
                'chunked_upload',
                'extended_transfers',
                'approval_modes',
                'projects',
                'session_management',
                'artifacts',
                'ask_user',
            ),
            blob_prefixes=(
                '/api/upload',
                '/api/upload/chunked/',
                '/api/sessions/*/artifacts/',
            ),
            default=True,
        )
        super().__init__(spec)
        self.bridge = bridge
        self.portal = portal or DesktopPortal(bridge)
        self.bridge_adapter = NovaLinkBridgeAdapter(bridge, workload_id=workload_id)
        self._stream_epoch = secrets.token_hex(6)
        self._live_wakeups: dict[str, set[asyncio.Event]] = {}

    def wake_session(self, sid: str) -> None:
        for ev in list(self._live_wakeups.get(sid) or ()):
            ev.set()

    def evict_session(self, sid: str) -> None:
        if hasattr(self.portal, 'evict_session'):
            self.portal.evict_session(sid)
        self.wake_session(sid)

    def close(self) -> None:
        for waiters in self._live_wakeups.values():
            for ev in waiters:
                ev.set()
        self.portal.close()

    async def is_ready(self) -> bool:
        return not bool(getattr(self.bridge, 'closed', False))

    async def handle_http(self, req: WorkloadRequest) -> WorkloadResponse:
        if self.bridge_adapter.can_handle_http(req.path):
            return await self.bridge_adapter.handle_http(req)
        owner = str(req.headers.get('X-NovaLink-Owner') or req.headers.get('X-Nova-Owner') or '')
        clean_path = urlsplit(req.path).path

        try:
            resp = await self.portal.dispatch(
                req.method,
                req.path,
                headers=req.headers,
                body=req.body_bytes or b'',
                body_stream=req.body_chunks,
                owner=owner,
            )
        except PortalError as exc:
            body = json.dumps(
                exc.payload if exc.payload is not None else {'error': str(exc)},
                ensure_ascii=False,
            ).encode('utf-8')
            return WorkloadResponse(status=exc.status, headers={'Content-Type': 'application/json'}, body=body)

        headers = {str(k): str(v) for k, v in (resp.headers or {}).items()}
        self._apply_declarative_cache_headers(req.method, clean_path, resp.status, headers)

        if resp.stream is not None:
            async def iter_stream():
                try:
                    async for chunk in resp.stream:
                        if chunk:
                            yield chunk
                finally:
                    aclose = getattr(resp.stream, 'aclose', None)
                    if callable(aclose):
                        with contextlib.suppress(Exception):
                            await aclose()

            return WorkloadResponse(status=resp.status, headers=headers, chunks=iter_stream())

        body = resp.body or b''
        if resp.status == 200 and body:
            m = _SESSION_PATH_RE.fullmatch(clean_path)
            if m and m[2] in ('progress', 'runtime', 'approve', 'runs', 'abort'):
                with contextlib.suppress(ValueError, TypeError):
                    parsed_payload = json.loads(body)
                    rt_obj = (
                        parsed_payload.get('runtime')
                        if isinstance(parsed_payload, dict) and 'runtime' in parsed_payload
                        else parsed_payload
                    )
                    self._attach_runtime_details(m[1], rt_obj)
                    body = json.dumps(parsed_payload, ensure_ascii=False).encode('utf-8')
            elif clean_path == '/api/session-runtimes':
                with contextlib.suppress(ValueError, TypeError):
                    parsed_payload = json.loads(body)
                    if isinstance(parsed_payload, dict):
                        for rt_sid, rt_obj in parsed_payload.items():
                            self._attach_runtime_details(rt_sid, rt_obj)
                        body = json.dumps(parsed_payload, ensure_ascii=False).encode('utf-8')

        return WorkloadResponse(status=resp.status, headers=headers, body=body)

    @staticmethod
    def _apply_declarative_cache_headers(method: str, clean_path: str, status: int, headers: dict[str, str]) -> None:
        if method == 'GET' and status in (200, 304):
            m = _SESSION_PATH_RE.fullmatch(clean_path)
            if m and m[2] == 'messages' and any(k.lower() == 'etag' for k in headers):
                headers.setdefault('X-NovaLink-Cache', f'scope=session:{m[1]}; ttl=3600')
            elif clean_path == '/api/sessions':
                headers.setdefault('X-NovaLink-Cache', 'scope=sessions; ttl=3600')
            elif clean_path in ('/api/llms', '/api/projects') and status == 200:
                headers.setdefault('X-NovaLink-Cache', 'scope=catalog; ttl=300')
        elif method not in ('GET', 'HEAD'):
            m = _SESSION_PATH_RE.fullmatch(clean_path)
            tokens: list[str] = []
            if m:
                tokens.append(f'session:{m[1]}')
                tokens.append('sessions')
            elif clean_path == '/api/sessions':
                tokens.append('sessions')
            if tokens:
                headers.setdefault('X-NovaLink-Invalidate', ', '.join(tokens))

    async def open_stream(
        self,
        path: str,
        on_downstream_msg: Callable[[str | bytes], Awaitable[None]],
        on_downstream_close: Callable[[str | None], Awaitable[None]],
    ) -> StreamHandle:
        if self.bridge_adapter.can_handle_stream(path):
            return await self.bridge_adapter.open_stream(path, on_downstream_msg, on_downstream_close)
        parsed = urlsplit(path)
        m = _STREAM_SESSION_RE.fullmatch(parsed.path)
        if not m:
            raise ValueError(f'Unsupported stream path: {path}')
        sid = m[1]
        query = parse_qs(parsed.query)
        after = 0
        with contextlib.suppress(ValueError, IndexError):
            after = max(0, int((query.get('after') or ['0'])[0]))
        client_epoch = str((query.get('epoch') or query.get('after_epoch') or [''])[0]).strip()
        stream_epoch = self._stream_epoch

        self.portal.session(sid)
        wakeup = asyncio.Event()
        self._live_wakeups.setdefault(sid, set()).add(wakeup)

        store = getattr(self.bridge, 'store', None)
        unsubscribe = None
        if store is not None and callable(getattr(store, 'subscribe_events', None)):
            parent_cache = DelegationParentCache(store)

            def _on_evt(evt_sid, _seq):
                target = parent_cache.parent_for(evt_sid) or evt_sid
                if target == sid:
                    wakeup.set()

            unsubscribe = store.subscribe_events(_on_evt)

        async def pump():
            last_sig = None
            last_rev = None
            reason = None
            try:
                while True:
                    self.portal.session(sid)
                    snap = self.portal.progress(sid)
                    snap['seq'] = snap['revision']
                    snap['epoch'] = stream_epoch
                    snap['mode'] = 'snapshot'
                    self._attach_runtime_details(sid, snap.get('runtime'))
                    sig = json.dumps(
                        {k: v for k, v in snap.items() if k not in ('revision', 'seq', 'epoch', 'mode')},
                        sort_keys=True,
                        ensure_ascii=False,
                    )
                    if last_sig is None:
                        last_sig = sig
                        # Snapshot semantics: always emit initial state unless client already holds this exact (epoch, seq).
                        if client_epoch != stream_epoch or after == 0 or snap['seq'] != after:
                            await on_downstream_msg(json.dumps(snap, ensure_ascii=False))
                    elif sig != last_sig:
                        last_sig = sig
                        await on_downstream_msg(json.dumps(snap, ensure_ascii=False))

                    busy = bool(self.bridge.busy(sid))
                    timeout = 0.08 if busy else 25.0
                    woken = True
                    try:
                        await asyncio.wait_for(wakeup.wait(), timeout)
                    except TimeoutError:
                        woken = False
                    if woken:
                        wakeup.clear()
                    if busy:
                        await asyncio.sleep(0.05)
                    ctrl = self.bridge.controllers.get(sid)
                    cur_rev = getattr(ctrl, 'live_revision', 0) if ctrl else 0
                    if woken or cur_rev != last_rev or busy:
                        last_rev = cur_rev
                        continue
            except (PortalError, asyncio.CancelledError) as exc:
                reason = str(exc)
            except Exception as exc:
                reason = str(exc)
            finally:
                if unsubscribe is not None:
                    with contextlib.suppress(Exception):
                        unsubscribe()
                waiters = self._live_wakeups.get(sid)
                if waiters is not None:
                    waiters.discard(wakeup)
                    if not waiters:
                        self._live_wakeups.pop(sid, None)
                await on_downstream_close(reason)

        task = asyncio.create_task(pump())

        async def send_upstream(_text: str) -> None:
            wakeup.set()

        async def close_stream() -> None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

        return StreamHandle(
            send_upstream=send_upstream,
            close=close_stream,
            delivery_mode='snapshot',
            shareable=True,
            stream_epoch=stream_epoch,
        )

    def _attach_runtime_details(self, sid: str, runtime: dict | None) -> None:
        self._attach_approval_display(sid, runtime)
        if not isinstance(runtime, dict):
            return
        if runtime.get('phase') == 'question' and 'question' not in runtime:
            ctrl = getattr(self.bridge, 'controllers', {}).get(sid)
            q_delegation_id, pending_q = self.portal._pending_question(ctrl)
            if isinstance(pending_q, dict):
                q_text = str(pending_q.get('text') or pending_q.get('question') or '').strip()
                cands = [
                    str(opt.get('label')).strip()
                    for opt in (pending_q.get('options') or ())
                    if isinstance(opt, dict) and isinstance(opt.get('label'), str) and opt['label'].strip()
                ]
                if not cands:
                    cands = [str(c).strip() for c in (pending_q.get('candidates') or ()) if isinstance(c, str) and c.strip()]
                if q_text:
                    runtime['question'] = {
                        'question': q_text[:16000],
                        'candidates': cands,
                        'subagent': q_delegation_id is not None,
                    }

    def _attach_approval_display(self, sid: str, runtime: dict | None) -> None:
        if not isinstance(runtime, dict):
            return
        pending = runtime.get('pending_approvals')
        if not isinstance(pending, list) or not pending:
            return
        entries = self.portal._pending_approval_entries(sid)
        by_id = {e['approval'].get('id'): e['approval'] for e in entries if isinstance(e.get('approval'), dict)}
        for item in pending:
            ap = by_id.get(item.get('id'))
            if ap and isinstance(ap.get('display'), dict):
                item['display'] = ap['display']


class NovaBridgeEventSync:
    """Forwards committed NOVA store changes to NovaLink control events and push notifications."""

    _SESSION_CHANGE_KINDS = frozenset({
        'session_created', 'session_renamed', 'session_deleted',
        'approval_mode_selected', 'main_model_selected', 'model_selected',
        'workspace_retained', 'session_branched',
    })
    _RUNTIME_KINDS = frozenset({
        'run_started', 'run_ended', 'recovered_for_review',
        'approval_requested', 'approval_closed', 'approval_resolved',
        'question_opened', 'question_closed', 'review_resolved',
        'message', 'step_completed', 'context_published', 'context_trimmed',
    })
    _MAX_PUSHED_ATTENTION = 512

    def __init__(self, host: NovaLinkHost, workload: NovaDesktopWorkload):
        self.host = host
        self.workload = workload
        self._dirty: dict[str, set[str]] = {}
        self._bridge_events: deque[dict[str, Any]] = deque(maxlen=128)
        self._changed = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._unsub = None
        self._bus_unsub = None
        self._pushed_attention: OrderedDict[str, None] = OrderedDict()

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        store = getattr(self.workload.bridge, 'store', None)
        event_bus = getattr(self.workload.bridge, 'event_bus', None)
        registry = getattr(self.workload.bridge, 'bridge_registry', None)
        has_store_sub = store is not None and callable(getattr(store, 'subscribe_events', None))
        has_bus_sub = event_bus is not None and callable(getattr(event_bus, 'subscribe', None))
        if not has_store_sub and not has_bus_sub:
            return
        loop = asyncio.get_running_loop()

        if has_store_sub:
            parent_cache = DelegationParentCache(store)

            def on_committed(sid: str, seq: int):
                target = parent_cache.parent_for(sid) or sid
                self.workload.wake_session(target)
                is_deleted = False
                if hasattr(store, 'db'):
                    srow = store.db.execute('SELECT deleted_at FROM sessions WHERE id=?', (sid,)).fetchone()
                    is_deleted = bool(srow and srow['deleted_at'] is not None)
                if is_deleted:
                    kind = 'session_deleted'
                else:
                    row = store.one('SELECT kind FROM events WHERE session_id=? AND seq=?', (sid, seq)) if hasattr(store, 'one') else None
                    if row is None and hasattr(store, 'db'):
                        row = store.db.execute('SELECT kind FROM events WHERE session_id=? AND seq=?', (sid, seq)).fetchone()
                    kind = row['kind'] if row else 'step_completed'
                self._dirty.setdefault(target, set()).add(kind)
                loop.call_soon_threadsafe(self._changed.set)

            self._unsub = store.subscribe_events(on_committed)

        if has_bus_sub and registry is not None:
            def on_domain_event(ev: Any) -> None:
                # Session store commits already drive session.changed / session.runtime without duplication.
                if ev.topic == 'sessions.list' or ev.topic.startswith('session.'):
                    return
                formatted = format_novalink_event(registry, ev, workload_id=self.workload.spec.id)
                if formatted is not None:
                    self._bridge_events.append(formatted)
                    loop.call_soon_threadsafe(self._changed.set)

            self._bus_unsub = event_bus.subscribe(on_domain_event)

        self._task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        while True:
            await self._changed.wait()
            self._changed.clear()
            batch = dict(self._dirty)
            self._dirty.clear()
            for sid, kinds in batch.items():
                if kinds & self._SESSION_CHANGE_KINDS or not kinds:
                    with contextlib.suppress(Exception):
                        await self.host.emit_event(
                            'session.changed',
                            {'session_id': sid},
                            workload=self.workload.spec.id,
                            topic='sessions',
                            invalidate=('sessions', f'session:{sid}'),
                        )
                if 'session_deleted' in kinds:
                    continue
                if kinds & self._RUNTIME_KINDS:
                    try:
                        rt = self.workload.portal.runtime(sid)
                    except PortalError:
                        continue
                    self.workload._attach_runtime_details(sid, rt)
                    with contextlib.suppress(Exception):
                        await self.host.emit_event(
                            'session.runtime',
                            {'session_id': sid, **rt},
                            workload=self.workload.spec.id,
                            topic='session',
                            invalidate=(f'session:{sid}', 'sessions'),
                        )
                    if rt.get('phase') == 'approval' and rt.get('pending_approvals'):
                        ap0 = rt['pending_approvals'][0]
                        ap_key = f"ap:{ap0.get('id')}"
                        if ap_key not in self._pushed_attention and self.host.server_supports('web_push'):
                            self._pushed_attention[ap_key] = None
                            while len(self._pushed_attention) > self._MAX_PUSHED_ATTENTION:
                                self._pushed_attention.popitem(last=False)
                            title = (ap0.get('display') or {}).get('title') or ap0.get('title') or 'NOVA 请求确认审批'
                            with contextlib.suppress(Exception):
                                await self.host.notify(title, '请打开 NovaLink 确认或拒绝操作', workload=self.workload.spec.id, tag=ap_key)
                    elif rt.get('phase') == 'question' and rt.get('run_id'):
                        q_key = f"q:{rt['run_id']}"
                        if q_key not in self._pushed_attention and self.host.server_supports('web_push'):
                            self._pushed_attention[q_key] = None
                            while len(self._pushed_attention) > self._MAX_PUSHED_ATTENTION:
                                self._pushed_attention.popitem(last=False)
                            with contextlib.suppress(Exception):
                                await self.host.notify('NOVA 等待你的回复', '任务提出了问题，等待继续指示', workload=self.workload.spec.id, tag=q_key)
            while self._bridge_events:
                item = self._bridge_events.popleft()
                with contextlib.suppress(Exception):
                    await self.host.emit_event(
                        item['event'],
                        item['data'],
                        workload=item.get('workload', self.workload.spec.id),
                        topic=item.get('topic', 'runtime'),
                        seq=item.get('seq'),
                        invalidate=item.get('invalidate'),
                    )

    async def stop(self) -> None:
        if self._unsub is not None:
            with contextlib.suppress(Exception):
                self._unsub()
            self._unsub = None
        if self._bus_unsub is not None:
            with contextlib.suppress(Exception):
                self._bus_unsub()
            self._bus_unsub = None
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None


def attach_nova_bridge(
    host: NovaLinkHost,
    bridge: Any,
    *,
    portal: DesktopPortal | None = None,
    workload_id: str = 'nova',
    title: str = 'NOVA',
    ui_entry: str = WORKLOAD_UI_ENTRY,
) -> tuple[NovaDesktopWorkload, NovaBridgeEventSync]:
    """Attach a NOVA DesktopBridge/DesktopPortal instance to a NovaLinkHost using NOVA's canonical adapter."""
    workload = NovaDesktopWorkload(
        bridge,
        portal=portal,
        workload_id=workload_id,
        title=title,
        ui_entry=ui_entry,
    )
    host.register_workload(workload)
    events = NovaBridgeEventSync(host, workload)
    return workload, events


class NovaLinkPlugin:
    """Desktop lifecycle coordinator managing clean NovaLink v3 host connectivity."""

    def __init__(
        self,
        bridge: Any,
        *,
        origin: str | None = None,
        token_backend: TokenBackend | None = None,
    ):
        self.bridge = bridge
        home = getattr(getattr(bridge, 'args', None), 'home', None)
        self._home = Path(home) if home is not None else None
        self.state_dir = (self._home / 'novalink_state') if self._home is not None else Path('.') / '.novalink_state'
        meta = _read_meta(self._home)
        configured = origin if origin is not None else meta.get('origin', os.environ.get('NOVA_NOVALINK_ORIGIN', ''))
        self._error: str | None = None
        self.origin = ''
        if configured != '' or 'origin' in meta or origin is not None:
            try:
                self.origin = validate_novalink_origin(configured)
            except ValueError as exc:
                self._error = f'NovaLink 服务地址无效：{exc}'
        self._token_backend = token_backend
        self._lock = asyncio.Lock()
        self._host: NovaLinkHost | None = None
        self._workload: NovaDesktopWorkload | None = None
        self._event_sync: NovaBridgeEventSync | None = None
        self._agy_workload: NovaAgyWorkload | None = None
        self._agy_event_sync: NovaAgyEventSync | None = None
        self._pair: dict[str, Any] | None = None
        self._pair_watch_task: asyncio.Task | None = None
        self._pair_poll_interval: float = 1.5
        self._proxy = os.environ.get('NOVA_NOVALINK_PROXY', '').strip() or None
        if self.origin:
            self._build_host()

    def _workbench_enabled(self) -> bool:
        return bool(getattr(getattr(self.bridge, 'args', None), 'enable_workbench', False))

    def _build_host(self) -> None:
        if self._agy_workload is not None:
            self._agy_workload.close()
            self._agy_workload = None
        if self._workload is not None:
            self._workload.close()
            self._workload = None
        # Legacy unscoped identities cannot be attributed to a trusted server.
        # Leave them untouched; each origin gets its own device and credentials.
        scope = hashlib.sha256(self.origin.encode('utf-8')).hexdigest()[:32]
        server_dir = self.state_dir / scope
        self._host = NovaLinkHost(
            self.origin,
            server_dir,
            host_kind='nova',
            host_version=CONNECTOR_VERSION,
            token_backend=self._token_backend or _default_token_backend(self._home, server_dir),
            proxy=self._proxy,
            ping_interval=15.0,
        )
        self._workload = NovaDesktopWorkload(self.bridge)
        self._host.register_workload(self._workload)
        self._event_sync = NovaBridgeEventSync(self._host, self._workload)
        self._agy_workload = None
        self._agy_event_sync = None
        if self._workbench_enabled():
            self._agy_workload, self._agy_event_sync = attach_nova_agy(self._host, self.bridge)

    def notify_workbench_ready(self) -> None:
        if self._agy_workload is not None:
            self._agy_workload._sync_wb_subscription()

    async def sync_workloads(self) -> None:
        """Dynamically register/unregister optional workloads (e.g. AGY Workbench) and push manifest update."""
        async with self._lock:
            if self._host is None:
                return
            want_agy = self._workbench_enabled()
            changed = False
            if want_agy and self._agy_workload is None:
                self._agy_workload, self._agy_event_sync = attach_nova_agy(self._host, self.bridge)
                if self._running():
                    self._agy_event_sync.start()
                changed = True
            elif not want_agy and self._agy_workload is not None:
                if self._agy_event_sync is not None:
                    await self._agy_event_sync.stop()
                    self._agy_event_sync = None
                wid = self._agy_workload.spec.id
                self._agy_workload.close()
                self._agy_workload = None
                self._host.unregister_workload(wid)
                changed = True
            elif want_agy and self._agy_workload is not None:
                self._agy_workload._sync_wb_subscription()
            if changed and self._running():
                with contextlib.suppress(Exception):
                    await self._host.push_manifest_update()

    def enabled(self) -> bool:
        return _read_meta(self._home).get('enabled') is True

    def auto_connect_enabled(self) -> bool:
        meta = _read_meta(self._home)
        return meta.get('auto_connect') is True and meta.get('auto_connect_origin') == self.origin

    def _running(self) -> bool:
        task = getattr(self._host, '_run_task', None) if self._host else None
        return bool(task and not task.done())

    def _rotate_node_identity(self) -> str:
        assert self._host is not None
        new_id = secrets.token_hex(12)
        self._host.identity.state_dir.mkdir(parents=True, exist_ok=True)
        id_path = self._host.identity.identity_path
        tmp = id_path.with_suffix('.tmp')
        tmp.write_text(json.dumps({'node_id': new_id}, indent=2), encoding='utf-8')
        os.replace(tmp, id_path)
        return new_id

    def notify_session_changed(self, sid: str) -> None:
        if self._workload is not None and isinstance(sid, str) and sid:
            self._workload.wake_session(sid)

    def notify_session_deleted(self, sid: str) -> None:
        if self._workload is not None and isinstance(sid, str) and sid:
            self._workload.evict_session(sid)

    def status(self) -> dict[str, Any]:
        if self._host is None:
            return {
                'enabled': False, 'state': 'error' if self._error else 'disabled',
                'portal': None, 'code': None, 'confirm_url': None, 'device': None,
                'paired': False, 'protocol': None, 'connector_version': CONNECTOR_VERSION,
                'reconnect_count': 0, 'capabilities': [], 'workloads': [],
                'auto_connect': False, 'error': self._error,
            }
        if self._pair and time.monotonic() >= self._pair['deadline']:
            self._pair = None
            self._error = '配对码已过期，请重新获取'

        paired = False
        node_id = self._host.identity.ensure_node_id()
        try:
            node_id, tok = self._host.identity.load_credentials()
            paired = bool(tok)
        except Exception:
            pass

        running = self._running()
        diag = self._host.diagnostics
        enabled = self.enabled()

        if running:
            if diag.ready:
                state = 'connected'
            elif diag.reconnect_count > 0 or diag.last_error:
                state = 'reconnecting'
            else:
                state = 'connecting'
        elif self._pair:
            state = 'pairing'
        elif self._error:
            state = 'error'
        elif paired:
            state = 'paired'
        else:
            state = 'disabled'

        err = self._error or (diag.last_error if state == 'reconnecting' else None)
        manifest = self._host.build_manifest()
        return {
            'enabled': enabled,
            'state': state,
            'portal': self.origin,
            'code': self._pair['code'] if self._pair else None,
            'confirm_url': self._pair.get('confirm_url') if self._pair else None,
            'device': node_id,
            'paired': paired,
            'protocol': diag.protocol if running else None,
            'connector_version': CONNECTOR_VERSION,
            'reconnect_count': diag.reconnect_count,
            'capabilities': manifest.flat_capabilities() if running else [],
            'workloads': [w.to_dict() for w in manifest.workloads],
            'auto_connect': self.auto_connect_enabled(),
            'error': err,
        }

    async def auto_connect_on_startup(self) -> bool:
        async with self._lock:
            if not self.origin or not self.enabled() or not self.auto_connect_enabled():
                return False
            if self._running():
                return True
            assert self._host is not None
            try:
                _, tok = self._host.identity.load_credentials()
            except Exception as exc:
                self._error = str(exc) or '系统凭据服务暂不可用，自动连接已跳过'
                return False
            if not tok:
                return False
            await self._start_host_locked()
            return True

    def _cancel_pair_watch(self) -> None:
        task = self._pair_watch_task
        self._pair_watch_task = None
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()

    async def _stop_pair_watch(self) -> None:
        task = self._pair_watch_task
        self._pair_watch_task = None
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _open_pair_browser(self, confirm_url: str) -> None:
        if not _validate_external_pair_url(confirm_url, self.origin):
            return
        with contextlib.suppress(Exception):
            await asyncio.to_thread(webbrowser.open, confirm_url, 2)

    async def _finish_pairing_locked(self, code: str, secret: str, *, connect_now: bool) -> None:
        assert self._host is not None
        try:
            await pair_finish(self.origin, code, secret, self._host.identity, proxy=self._proxy)
        except (OSError, RuntimeError) as exc:
            self._pair = None
            msg = str(exc)
            if '409' in msg:
                raise ValueError('该节点标识在服务端仍处于绑定状态（409），请先清除本机配对后再试') from None
            self._rotate_node_identity()
            raise ValueError(f'完成配对失败：{msg}') from None
        self._pair = None
        if connect_now:
            await self._start_host_locked()

    async def _watch_pairing_background(self, code: str, secret: str, deadline: float, poll_interval: float) -> None:
        try:
            while time.monotonic() < deadline:
                await asyncio.sleep(poll_interval)
                pair = self._pair
                if not pair or pair.get('code') != code or pair.get('secret') != secret or self._running():
                    return
                try:
                    polled = await pair_poll(self.origin, code, secret, proxy=self._proxy)
                except RuntimeError as exc:
                    if '401' in str(exc):
                        async with self._lock:
                            if self._pair and self._pair.get('code') == code and self._pair.get('secret') == secret:
                                self._pair = None
                                self._error = '配对码已过期，请重新获取'
                        return
                    continue
                except Exception:
                    continue
                if polled.get('status') != 'approved':
                    continue
                async with self._lock:
                    if (
                        not self.enabled()
                        or self._running()
                        or not self._pair
                        or self._pair.get('code') != code
                        or self._pair.get('secret') != secret
                    ):
                        return
                    try:
                        await self._finish_pairing_locked(code, secret, connect_now=True)
                    except ValueError as exc:
                        self._error = str(exc)
                    return
        except asyncio.CancelledError:
            raise

    async def _start_pairing_locked(self, *, open_browser: bool = False) -> dict[str, Any]:
        assert self._host is not None
        if self._running():
            raise ValueError('请先断开连接再重新配对')
        await self._stop_pair_watch()
        self._error = None
        self._pair = None
        try:
            # Probe credential storage early so pairing never fails only at commit time.
            self._host.identity.load_credentials()
        except Exception as exc:
            raise ValueError('系统凭据服务暂不可用，无法开始配对') from exc
        host_name = ('NOVA · ' + socket.gethostname())[:80]
        try:
            started = await pair_start(self.origin, host_name, proxy=self._proxy)
        except Exception as exc:
            raise ValueError(f'无法连接 NovaLink 服务端发起配对：{exc}') from None
        code = str(started.get('code', '')).upper()
        secret = str(started.get('secret', ''))
        if not _PAIR_CODE_RE.fullmatch(code) or not secret:
            raise ValueError('NovaLink 服务端返回了无效配对码')
        ttl = max(60, int(started.get('expires_in', 600)))
        deadline = time.monotonic() + ttl
        confirm_url = _build_pair_confirm_url(self.origin, started.get('confirm_url'), code)
        self._pair = {'code': code, 'secret': secret, 'deadline': deadline, 'confirm_url': confirm_url}
        self._pair_watch_task = asyncio.create_task(
            self._watch_pairing_background(code, secret, deadline, self._pair_poll_interval)
        )
        if open_browser:
            await self._open_pair_browser(confirm_url)
        return self.status()

    async def _start_host_locked(self) -> None:
        self._error = None
        self._pair = None
        self._cancel_pair_watch()
        if self._host is None or self._host.cloud_url != self.origin:
            await self._stop_host_locked()
            self._build_host()
        assert self._host is not None and self._event_sync is not None
        if not self._running():
            self._host.start()
        self._event_sync.start()
        if self._agy_event_sync is not None:
            self._agy_event_sync.start()

    async def _stop_host_locked(self) -> None:
        self._pair = None
        self._cancel_pair_watch()
        if self._agy_event_sync is not None:
            await self._agy_event_sync.stop()
        if self._event_sync is not None:
            await self._event_sync.stop()
        if self._host is not None:
            await self._host.stop()

    async def command(
        self,
        action: str,
        *,
        enabled: bool | None = None,
        origin: str | None = None,
        open_browser: bool | None = None,
    ) -> dict[str, Any]:
        if action == 'status':
            return self.status()

        async with self._lock:
            if self._host is None and action != 'set_origin':
                raise ValueError(self._error or '请先配置并保存 NovaLink 服务地址')
            if action == 'set_enabled':
                if not isinstance(enabled, bool):
                    raise ValueError('无效的 NovaLink 启用状态')
                if self._home is None:
                    raise ValueError('当前环境不支持保存 NovaLink 配置')
                _write_meta(self._home, {'enabled': enabled})
                if not enabled:
                    await self._stop_host_locked()
                return self.status()

            if action == 'set_origin':
                if self._home is None:
                    raise ValueError('当前环境不支持保存 NovaLink 配置')
                if self._running():
                    raise ValueError('请先断开当前 NovaLink 连接再更改服务器地址')
                new_origin = validate_novalink_origin(origin or '')
                if new_origin == self.origin:
                    _write_meta(self._home, {'origin': new_origin})
                    return self.status()
                await self._stop_pair_watch()
                _write_meta(self._home, {'origin': new_origin, 'auto_connect': False, 'auto_connect_origin': None})
                self.origin = new_origin
                self._build_host()
                self._pair = None
                self._error = None
                return self.status()

            assert self._host is not None
            if action == 'set_auto_connect':
                if not isinstance(enabled, bool):
                    raise ValueError('无效的自动连接设置')
                if self._home is None:
                    raise ValueError('当前环境不支持保存自动连接设置')
                _write_meta(self._home, {'auto_connect': enabled, 'auto_connect_origin': self.origin if enabled else None})
                return self.status()

            if action == 'disconnect':
                await self._stop_pair_watch()
                await self._stop_host_locked()
                self._error = None
                return self.status()

            if action == 'unpair':
                await self._stop_pair_watch()
                await self._stop_host_locked()
                old_id = self._host.identity.ensure_node_id()
                try:
                    await asyncio.to_thread(self._host.identity.backend.clear_token, old_id)
                except Exception as exc:
                    raise ValueError('凭据清除失败，请检查系统凭据管理器') from exc
                self._rotate_node_identity()
                if self._home is not None:
                    _write_meta(self._home, {'auto_connect': False, 'auto_connect_origin': None})
                self._error = None
                return self.status()

            if action == 'quick_pair':
                if self._home is None:
                    raise ValueError('当前环境不支持保存 NovaLink 配置')
                if not self.enabled():
                    _write_meta(self._home, {'enabled': True})
                return await self._start_pairing_locked(open_browser=True if open_browser is None else bool(open_browser))

            if action == 'open_pair_page':
                self.status()
                if not self._pair or not self._pair.get('confirm_url'):
                    raise ValueError('当前没有待批准的配对码，请重新发起配对')
                await self._open_pair_browser(self._pair['confirm_url'])
                return self.status()

            if not self.enabled():
                raise ValueError('请先启用 NovaLink v3 接入开关')

            if action == 'connect':
                if self._running():
                    return self.status()
                try:
                    _, tok = self._host.identity.load_credentials()
                except Exception as exc:
                    raise ValueError('系统凭据服务暂不可用') from exc
                if not tok:
                    raise ValueError('请先完成设备配对')
                await self._start_host_locked()
                return self.status()

            if action in ('pair_start', 'pair_confirm', 'pair_connect'):
                if action == 'pair_start':
                    return await self._start_pairing_locked(open_browser=bool(open_browser))

                self.status()
                if not self._pair:
                    try:
                        _, tok = self._host.identity.load_credentials()
                    except Exception:
                        tok = None
                    if tok:
                        if action == 'pair_connect':
                            await self._start_host_locked()
                        return self.status()
                    raise ValueError('配对码已过期或尚未获取，请先点击开始配对')
                if self._running():
                    raise ValueError('请先断开连接再重新配对')
                code = self._pair['code']
                secret = self._pair['secret']
                try:
                    polled = await pair_poll(self.origin, code, secret, proxy=self._proxy)
                except Exception as exc:
                    raise ValueError(f'检查配对状态失败：{exc}') from None
                if polled.get('status') != 'approved':
                    raise ValueError('请先在 NovaLink 节点管理页批准配对')
                await self._stop_pair_watch()
                await self._finish_pairing_locked(code, secret, connect_now=(action == 'pair_connect'))
                return self.status()

            raise ValueError('未知 NovaLink 操作')

    async def close(self) -> None:
        async with self._lock:
            await self._stop_pair_watch()
            await self._stop_host_locked()
            if self._agy_workload is not None:
                self._agy_workload.close()
                self._agy_workload = None
            self._agy_event_sync = None
            if self._workload is not None:
                self._workload.close()
                self._workload = None

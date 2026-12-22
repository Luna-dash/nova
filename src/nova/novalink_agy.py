"""Independent NovaLink v3 WorkloadAdapter for NOVA's AGY / Workbench domain.

Strictly separated from NovaDesktopWorkload (NOVA Chat):
- Exposes Workbench rooms, explicit ACP connection controls, prompts, ACP tool permissions,
  and NOVA assistant task approvals under workload id ``agy``.
- Supports both NovaLink v3 stream semantics:
  * ``snapshot`` stream at ``/stream/rooms/{room}/state`` (room status, permissions, tasks)
  * ``ordered_log`` stream at ``/stream/rooms/{room}/events`` (durable room event journal)
- Preserves all NOVA Workbench safety invariants:
  * Default-off behind ``enable_workbench`` (never auto-enables, auto-spawns, or auto-connects)
  * Explicit user consent + executable path + auth method required for connect / new-session
  * Never exposes per-room loopback MCP tokens (``NOVA_WB_TOKEN``) or raw ACP credentials
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import secrets
from typing import Any, Awaitable, Callable
from urllib.parse import parse_qs, urlsplit

_LOG = logging.getLogger(__name__)
_OFFICIAL_AGY_BINARY_NAMES = frozenset({
    'agy',
    'agy.exe',
    'agy.cmd',
    'antigravity',
    'antigravity.exe',
    'antigravity.cmd',
})

from novalink_agent import (
    NovaLinkHost,
    StreamHandle,
    WorkloadAdapter,
    WorkloadRequest,
    WorkloadResponse,
)
from novalink_protocol.framing import STREAM_MODE_ORDERED_LOG, STREAM_MODE_SNAPSHOT
from novalink_protocol.manifest import WorkloadSpec

AGY_WORKLOAD_ID = 'agy'
AGY_WORKLOAD_TITLE = 'AGY Workbench'
AGY_WORKLOAD_UI_PACKAGE = '@nova/agy-workload'
AGY_WORKLOAD_UI_ENTRY = '/workloads/nova-agy-workload.js'

_VALID_AUTH_METHODS = frozenset({'oauth-personal', 'gemini-api-key', 'agent-platform'})
_VALID_TASK_ACTIONS = frozenset({'approve', 'reject', 'cancel'})
_ROOM_ID_RE = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
_ITEM_ID_RE = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
_ROOM_PATH_RE = re.compile(r'^/api/rooms/([A-Za-z0-9_-]{1,64})(?:/([a-z-]+)(?:/([A-Za-z0-9_-]{1,64}))?)?$')
_STREAM_ROOM_RE = re.compile(r'^/stream/rooms/([A-Za-z0-9_-]{1,64})/(state|events)$')
_MAX_JSON_BODY_BYTES = 256 * 1024


def agy_workload_asset_path() -> Path:
    """Return the canonical path to the packaged NOVA AGY remote web workload module."""
    return Path(__file__).resolve().parent / 'novalink_web' / 'nova-agy-workload.js'


def _json_response(
    payload: dict[str, Any],
    *,
    status: int = 200,
    headers: dict[str, str] | None = None,
) -> WorkloadResponse:
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    hdrs = {'Content-Type': 'application/json; charset=utf-8'}
    if headers:
        hdrs.update(headers)
    return WorkloadResponse(status=status, headers=hdrs, body=body)


def _error_response(
    payload: dict[str, Any],
    *,
    status: int,
    headers: dict[str, str] | None = None,
) -> WorkloadResponse:
    hdrs = {'X-NovaLink-Invalidate': 'noop'}
    if headers:
        hdrs.update(headers)
    return _json_response(payload, status=status, headers=hdrs)


def _norm_path(raw: str | Path) -> str:
    try:
        resolved = Path(raw).expanduser().resolve()
    except OSError:
        resolved = Path(raw).expanduser()
    return os.path.normcase(str(resolved))


def _etag_matches(if_none_match: str | None, etag: str) -> bool:
    if not if_none_match or not etag:
        return False
    norm = etag.removeprefix('W/').strip()
    for part in if_none_match.split(','):
        token = part.strip()
        if token == '*' or token == etag or token.removeprefix('W/').strip() == norm:
            return True
    return False


def _header(headers: dict[str, str] | None, name: str) -> str | None:
    if not headers:
        return None
    target = name.lower()
    for k, v in headers.items():
        if str(k).lower() == target:
            return str(v)
    return None


async def _read_json_body(req: WorkloadRequest) -> dict[str, Any]:
    if req.body_chunks is not None:
        buf = bytearray()
        async for chunk in req.body_chunks:
            if chunk:
                buf.extend(chunk)
                if len(buf) > _MAX_JSON_BODY_BYTES:
                    raise ValueError('Request body too large')
        raw = bytes(buf)
    else:
        raw = req.body_bytes or b''
        if len(raw) > _MAX_JSON_BODY_BYTES:
            raise ValueError('Request body too large')
    if not raw.strip():
        return {}
    try:
        parsed = json.loads(raw.decode('utf-8'))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError(f'Invalid JSON body: {exc}') from None
    if not isinstance(parsed, dict):
        raise ValueError('Request body must be a JSON object')
    return parsed


def _parse_kinds(raw_values: list[str] | None) -> tuple[str, ...]:
    if not raw_values:
        return ()
    out: list[str] = []
    seen: set[str] = set()
    for raw in raw_values:
        for part in str(raw).split(','):
            kind = part.strip()
            if kind and kind != 'all' and kind not in seen and re.fullmatch(r'[a-zA-Z0-9_.-]{1,48}', kind):
                seen.add(kind)
                out.append(kind)
    return tuple(out)


class _AgyHttpError(Exception):
    def __init__(self, status: int, message: str, *, code: str | None = None):
        super().__init__(message)
        self.status = status
        self.code = code


class NovaAgyWorkload(WorkloadAdapter):
    """Exposes NOVA's Workbench (AGY + optional NOVA assistant) over NovaLink v3."""

    def __init__(
        self,
        bridge: Any,
        *,
        workload_id: str = AGY_WORKLOAD_ID,
        title: str = AGY_WORKLOAD_TITLE,
        ui_entry: str = AGY_WORKLOAD_UI_ENTRY,
        default: bool = False,
        max_stream_replay: int = 200,
        epoch: str | None = None,
        allowed_binaries: tuple[str, ...] | list[str] | None = None,
        allowed_workspaces: tuple[str, ...] | list[str] | None = None,
    ):
        spec = WorkloadSpec(
            id=workload_id,
            title=title,
            kind='agy-workbench',
            ui_package=AGY_WORKLOAD_UI_PACKAGE,
            ui_entry=ui_entry,
            capabilities=(
                'control_events',
                'generic_stream',
                'snapshot_stream',
                'ordered_log_stream',
                'workbench_rooms',
                'workbench_permissions',
                'workbench_assistant_tasks',
            ),
            blob_prefixes=(),
            default=default,
        )
        super().__init__(spec)
        self.bridge = bridge
        self._stream_epoch = epoch or secrets.token_hex(6)
        self.max_stream_replay = max(1, int(max_stream_replay))
        self._closed = False
        self._subscribed_wb: Any = None
        self._wb_unsub: Callable[[], None] | None = None
        self._room_wakeups: dict[str, set[tuple[asyncio.AbstractEventLoop, asyncio.Event]]] = {}
        self._listeners: set[Callable[[str, str, int | None], Any]] = set()
        self._room_revisions: dict[str, tuple[str, int]] = {}
        self._active_streams: int = 0
        self.allowed_binaries: tuple[str, ...] = tuple(str(x) for x in (allowed_binaries or ()) if str(x).strip())
        self.allowed_workspaces: tuple[str, ...] = tuple(str(x) for x in (allowed_workspaces or ()) if str(x).strip())
        self._sync_wb_subscription()

    def _effective_allowed_binaries(self) -> set[str]:
        raw: list[str] = list(self.allowed_binaries)
        args_bins = getattr(getattr(self.bridge, 'args', None), 'agy_allowed_binaries', None)
        if args_bins:
            raw.extend(str(x) for x in args_bins if str(x).strip())
        env_bins = os.environ.get('NOVA_AGY_ALLOWED_BINARIES', '').strip()
        if env_bins:
            raw.extend(p.strip() for p in env_bins.split(os.pathsep) if p.strip())
        return {_norm_path(p) for p in raw}

    def _effective_allowed_workspaces(self, wb: Any) -> set[str]:
        raw: list[str] = list(self.allowed_workspaces)
        args_ws = getattr(getattr(self.bridge, 'args', None), 'agy_allowed_workspaces', None)
        if args_ws:
            raw.extend(str(x) for x in args_ws if str(x).strip())
        env_ws = os.environ.get('NOVA_AGY_ALLOWED_WORKSPACES', '').strip()
        if env_ws:
            raw.extend(p.strip() for p in env_ws.split(os.pathsep) if p.strip())
        store = getattr(self.bridge, 'store', None)
        if store is not None and callable(getattr(store, 'list_projects', None)):
            with contextlib.suppress(Exception):
                for proj in store.list_projects():
                    ws = proj.get('workspace') if isinstance(proj, dict) else None
                    if isinstance(ws, str) and ws.strip():
                        raw.append(ws.strip())
        with contextlib.suppress(Exception):
            for room in wb.repo.rooms():
                ws = room.get('workspace') if isinstance(room, dict) else None
                if isinstance(ws, str) and ws.strip():
                    raw.append(ws.strip())
        return {_norm_path(p) for p in raw}

    def _resolve_remote_workspace(self, wb: Any, body: dict[str, Any]) -> str:
        project_id = body.get('project_id')
        if isinstance(project_id, str) and project_id.strip():
            store = getattr(self.bridge, 'store', None)
            if store is None or not callable(getattr(store, 'get_project', None)):
                raise _AgyHttpError(403, '无法解析项目工作目录', code='workspace_not_allowed')
            proj = store.get_project(project_id.strip())
            ws = proj.get('workspace') if isinstance(proj, dict) else None
            if not isinstance(ws, str) or not ws.strip():
                raise _AgyHttpError(404, '未找到指定项目', code='project_not_found')
            return ws.strip()
        workspace = body.get('workspace')
        if not isinstance(workspace, str) or not workspace.strip():
            raise _AgyHttpError(400, '请指定已注册项目 ID 或桌面端已允许的工作目录', code='invalid_workspace')
        cand = Path(workspace.strip()).expanduser()
        if not cand.is_absolute():
            raise _AgyHttpError(403, '工作目录未在桌面端白名单或已注册项目中', code='workspace_not_allowed')
        if _norm_path(cand) not in self._effective_allowed_workspaces(wb):
            raise _AgyHttpError(403, '工作目录未在桌面端白名单或已注册项目中', code='workspace_not_allowed')
        return str(cand)

    @property
    def stream_epoch(self) -> str:
        return self._stream_epoch

    @property
    def active_streams(self) -> int:
        return self._active_streams

    def add_listener(self, cb: Callable[[str, str, int | None], Any]) -> Callable[[], None]:
        self._listeners.add(cb)
        self._sync_wb_subscription()
        return lambda: self._listeners.discard(cb)

    def _sync_wb_subscription(self) -> None:
        wb = getattr(self.bridge, 'workbench', None)
        if wb is self._subscribed_wb:
            return
        if self._wb_unsub is not None:
            with contextlib.suppress(Exception):
                self._wb_unsub()
            self._wb_unsub = None
        self._subscribed_wb = wb
        if wb is not None and callable(getattr(wb, 'subscribe', None)):
            self._wb_unsub = wb.subscribe(self._on_workbench_change)

    def _on_workbench_change(self, room: str, kind: str, seq: int | None = None) -> None:
        self.wake_room(room)
        for cb in list(self._listeners):
            with contextlib.suppress(Exception):
                cb(room, kind, seq)

    def wake_room(self, room: str) -> None:
        waiters = list(self._room_wakeups.get(room) or ())
        for loop, ev in waiters:
            with contextlib.suppress(Exception):
                if not loop.is_closed():
                    loop.call_soon_threadsafe(ev.set)

    def close(self) -> None:
        self._closed = True
        if self._wb_unsub is not None:
            with contextlib.suppress(Exception):
                self._wb_unsub()
            self._wb_unsub = None
        self._subscribed_wb = None
        for waiters in list(self._room_wakeups.values()):
            for loop, ev in list(waiters):
                with contextlib.suppress(Exception):
                    if not loop.is_closed():
                        loop.call_soon_threadsafe(ev.set)
        self._room_wakeups.clear()

    async def status(self) -> tuple[bool, str | None]:
        if self._closed:
            return False, 'workload_closed'
        if getattr(self.bridge, 'closed', False):
            return False, 'bridge_closed'
        if not getattr(getattr(self.bridge, 'args', None), 'enable_workbench', False):
            return False, 'workbench_disabled'
        wb = getattr(self.bridge, 'workbench', None)
        if wb is not None and getattr(wb, 'closed', False):
            return False, 'workbench_closed'
        if wb is None and getattr(getattr(self.bridge, 'args', None), 'home', None) is None:
            return False, 'home_required'
        return True, None

    async def is_ready(self) -> bool:
        ok, _ = await self.status()
        return ok

    def _ensure_workbench(self) -> Any:
        if self._closed or getattr(self.bridge, 'closed', False):
            raise _AgyHttpError(503, 'AGY 工作台已关闭', code='workbench_closed')
        if not getattr(getattr(self.bridge, 'args', None), 'enable_workbench', False):
            raise _AgyHttpError(403, 'workbench_disabled: 协作工作台默认关闭，请在设置中开启', code='workbench_disabled')
        wb = getattr(self.bridge, 'workbench', None)
        if wb is None:
            home = getattr(getattr(self.bridge, 'args', None), 'home', None)
            if home is None:
                raise _AgyHttpError(503, 'Workbench requires an application home', code='home_required')
            from nova.workbench.native import DesktopNativeAgent
            from nova.workbench.service import Workbench

            wb = Workbench(Path(home) / 'workbench.sqlite', DesktopNativeAgent(self.bridge))
            self.bridge.workbench = wb
        if getattr(wb, 'closed', False):
            raise _AgyHttpError(503, 'Workbench closed', code='workbench_closed')
        self._sync_wb_subscription()
        return wb

    def _room_summary(self, wb: Any, info: dict[str, Any]) -> dict[str, Any]:
        room_id = info['id']
        live = wb.live.get(room_id, {})
        tasks = wb.repo.tasks(room_id)
        _, latest_seq = wb.repo.event_bounds(room_id)
        return {
            'id': room_id,
            'title': info['title'],
            'workspace': info['workspace'],
            'provider_session': info.get('provider_session'),
            'assistant': bool(info.get('assistant')),
            'created': info.get('created'),
            'status': live.get('status', 'disconnected'),
            'handoff_pending': wb.repo.handoff_pending(room_id),
            'pending_permissions_count': len(live.get('permissions') or {}),
            'pending_tasks_count': sum(1 for t in tasks if t.get('status') == 'pending'),
            'running_tasks_count': sum(1 for t in tasks if t.get('status') in ('starting', 'running')),
            'latest_seq': latest_seq,
        }

    def _room_snapshot(self, wb: Any, room_id: str) -> tuple[dict[str, Any], str, int]:
        info = wb.repo.room(room_id)
        live = wb.live.get(room_id, {})
        oldest_seq, latest_seq = wb.repo.event_bounds(room_id)
        permissions = [dict(id=k, **v['display']) for k, v in (live.get('permissions') or {}).items()]
        tasks = wb.repo.tasks(room_id)
        base = {
            'type': 'room_state',
            'room_id': room_id,
            'room': {
                'id': info['id'],
                'title': info['title'],
                'workspace': info['workspace'],
                'provider_session': info.get('provider_session'),
                'assistant': bool(info.get('assistant')),
                'created': info.get('created'),
            },
            'status': live.get('status', 'disconnected'),
            'handoff_pending': wb.repo.handoff_pending(room_id),
            'permissions': permissions,
            'tasks': tasks,
            'oldest_seq': oldest_seq,
            'latest_seq': latest_seq,
        }
        sig = hashlib.sha256(json.dumps(base, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()[:16]
        prev = self._room_revisions.get(room_id)
        if prev is None:
            rev = 1
        elif prev[0] == sig:
            rev = prev[1]
        else:
            rev = prev[1] + 1
        self._room_revisions[room_id] = (sig, rev)
        snap = {
            **base,
            'mode': STREAM_MODE_SNAPSHOT,
            'epoch': self._stream_epoch,
            'revision': rev,
            'seq': rev,
        }
        return snap, sig, rev

    def _format_event_entry(self, room_id: str, row: dict[str, Any]) -> dict[str, Any]:
        return {
            'type': 'workbench_event',
            'room_id': room_id,
            'seq': int(row['seq']),
            'epoch': self._stream_epoch,
            'kind': row['kind'],
            'payload': row['payload'],
            'created': row['created'],
        }

    def _validate_connect_payload(self, wb: Any, room_id: str, body: dict[str, Any], *, fresh: bool) -> tuple[str, str, str]:
        if body.get('consent') is not True:
            raise _AgyHttpError(400, '请先确认风险并明确授权本次启动与认证', code='consent_required')
        info = wb.repo.room(room_id)
        if room_id in wb.live:
            raise _AgyHttpError(409, 'Already connected; disconnect before reconnecting', code='already_connected')
        current_op = wb.operations.get(room_id)
        if current_op and not current_op.done():
            raise _AgyHttpError(409, 'A connection operation is already pending', code='operation_pending')
        if fresh and not info.get('provider_session'):
            raise _AgyHttpError(400, 'Connect normally to create the first AGY session', code='no_prior_session')
        binary = body.get('binary')
        if not isinstance(binary, str) or not binary.strip():
            raise _AgyHttpError(400, 'Select the official AGY executable by absolute path', code='invalid_binary')
        bpath = Path(binary.strip()).expanduser()
        if not bpath.is_absolute():
            raise _AgyHttpError(400, 'Select the official AGY executable by absolute path', code='invalid_binary')
        allowed_bins = self._effective_allowed_binaries()
        if bpath.name.lower() not in _OFFICIAL_AGY_BINARY_NAMES and _norm_path(bpath) not in allowed_bins:
            raise _AgyHttpError(403, '该可执行文件不在允许的 AGY 白名单内', code='binary_not_allowed')
        if not bpath.is_file():
            raise _AgyHttpError(400, 'Select the official AGY executable by absolute path', code='invalid_binary')
        auth_method = body.get('auth_method')
        if auth_method not in _VALID_AUTH_METHODS:
            raise _AgyHttpError(400, 'Select an explicit authentication method', code='invalid_auth_method')
        handoff = body.get('handoff', '') if fresh else ''
        if not isinstance(handoff, str) or len(handoff) > 20000:
            raise _AgyHttpError(400, 'Handoff must be text up to 20000 characters for a new session', code='invalid_handoff')
        return str(bpath), str(auth_method), handoff

    async def handle_http(self, req: WorkloadRequest) -> WorkloadResponse:
        method = req.method.upper()
        parsed = urlsplit(req.path)
        clean_path = parsed.path
        query = parse_qs(parsed.query)
        inm = _header(req.headers, 'If-None-Match')

        try:
            wb = self._ensure_workbench()
        except _AgyHttpError as exc:
            return _error_response({'error': str(exc), **({'code': exc.code} if exc.code else {})}, status=exc.status)

        try:
            # 1. Collection: /api/rooms
            if clean_path == '/api/rooms':
                if method == 'GET':
                    rooms = [self._room_summary(wb, r) for r in wb.repo.rooms()]
                    payload = {
                        'rooms': rooms,
                        'workbench_enabled': True,
                        'epoch': self._stream_epoch,
                    }
                    digest = hashlib.sha256(
                        json.dumps(rooms, sort_keys=True, ensure_ascii=False).encode('utf-8'),
                    ).hexdigest()[:16]
                    etag = f'W/"agy-rooms-{digest}"'
                    headers = {
                        'ETag': etag,
                        'X-NovaLink-Cache': 'scope=rooms; ttl=300',
                    }
                    if _etag_matches(inm, etag):
                        return WorkloadResponse(status=304, headers=headers)
                    return _json_response(payload, status=200, headers=headers)
                if method == 'POST':
                    body = await _read_json_body(req)
                    title = body.get('title', '')
                    if not isinstance(title, str):
                        raise _AgyHttpError(400, 'title must be a string')
                    workspace = self._resolve_remote_workspace(wb, body)
                    assistant = body.get('assistant') is True
                    room_id = wb.create(title, workspace, assistant)
                    snap, _, _ = self._room_snapshot(wb, room_id)
                    return _json_response(
                        {'room': room_id, 'state': snap},
                        status=201,
                        headers={'X-NovaLink-Invalidate': f'rooms, room:{room_id}'},
                    )
                return _error_response({'error': 'Method not allowed'}, status=405)

            # 2. Room-scoped endpoints: /api/rooms/{room}[/{sub}[/{item}]]
            m = _ROOM_PATH_RE.fullmatch(clean_path)
            if not m:
                return _error_response({'error': 'Not found'}, status=404)

            room_id, sub, item_id = m[1], m[2], m[3]

            # GET /api/rooms/{room}
            if sub is None and item_id is None:
                if method != 'GET':
                    return _error_response({'error': 'Method not allowed'}, status=405)
                snap, sig, _ = self._room_snapshot(wb, room_id)
                cursor_raw = (query.get('cursor') or [None])[0]
                limit_raw = (query.get('limit') or ['200'])[0]
                cursor = None
                if cursor_raw is not None and cursor_raw != '':
                    try:
                        cursor = int(cursor_raw)
                        if cursor < 0:
                            raise ValueError()
                    except ValueError:
                        raise _AgyHttpError(400, 'Invalid cursor') from None
                try:
                    limit = max(1, min(500, int(limit_raw)))
                except ValueError:
                    raise _AgyHttpError(400, 'Invalid limit') from None
                events = [self._format_event_entry(room_id, e) for e in wb.repo.events_after(room_id, after=cursor or 0, limit=limit)]
                payload = {**snap, 'events': events}
                etag_basis = f'{sig}:{cursor}:{limit}:{events[-1]["seq"] if events else 0}:{len(events)}'
                etag = f'W/"agy-room-{hashlib.sha256(etag_basis.encode()).hexdigest()[:16]}"'
                headers = {
                    'ETag': etag,
                    'X-NovaLink-Cache': f'scope=room:{room_id}; ttl=60',
                }
                if _etag_matches(inm, etag):
                    return WorkloadResponse(status=304, headers=headers)
                return _json_response(payload, status=200, headers=headers)

            # GET /api/rooms/{room}/events (ordered-log authoritative catch-up)
            if sub == 'events' and item_id is None:
                if method != 'GET':
                    return _error_response({'error': 'Method not allowed'}, status=405)
                wb.repo.room(room_id)
                after_raw = (query.get('after') or ['0'])[0]
                limit_raw = (query.get('limit') or ['200'])[0]
                try:
                    after = max(0, int(after_raw))
                    limit = max(1, min(500, int(limit_raw)))
                except ValueError:
                    raise _AgyHttpError(400, 'Invalid pagination parameters') from None
                kinds = _parse_kinds(query.get('kind'))
                oldest_seq, latest_seq = wb.repo.event_bounds(room_id)
                rows = wb.repo.events_after(room_id, after=after, limit=limit + 1 if after > 0 else limit, kinds=kinds)
                has_more = False
                if after > 0 and len(rows) > limit:
                    has_more = True
                    rows = rows[:limit]
                entries = [self._format_event_entry(room_id, row) for row in rows]
                return _json_response(
                    {
                        'room_id': room_id,
                        'epoch': self._stream_epoch,
                        'oldest_seq': oldest_seq,
                        'latest_seq': latest_seq,
                        'has_more': has_more,
                        'entries': entries,
                    },
                    status=200,
                    headers={'Cache-Control': 'no-store'},
                )

            # POST /api/rooms/{room}/connect | new-session | disconnect
            if sub in ('connect', 'new-session', 'disconnect') and item_id is None:
                if method != 'POST':
                    return _error_response({'error': 'Method not allowed'}, status=405)
                if sub == 'disconnect':
                    wb.repo.room(room_id)
                    wb.submit(room_id, 'disconnect')
                    return _json_response(
                        {'accepted': True, 'room': room_id, 'action': 'disconnect'},
                        status=202,
                        headers={'X-NovaLink-Invalidate': f'room:{room_id}, rooms'},
                    )
                body = await _read_json_body(req)
                fresh = sub == 'new-session'
                binary, auth_method, handoff = self._validate_connect_payload(wb, room_id, body, fresh=fresh)
                wb.submit(
                    room_id,
                    'new_session' if fresh else 'connect',
                    binary=binary,
                    auth_method=auth_method,
                    handoff=handoff,
                )
                return _json_response(
                    {'accepted': True, 'room': room_id, 'action': sub},
                    status=202,
                    headers={'X-NovaLink-Invalidate': f'room:{room_id}, rooms'},
                )

            # POST /api/rooms/{room}/send
            if sub == 'send' and item_id is None:
                if method != 'POST':
                    return _error_response({'error': 'Method not allowed'}, status=405)
                body = await _read_json_body(req)
                text = body.get('text')
                if not isinstance(text, str):
                    raise _AgyHttpError(400, 'text must be a string')
                await wb.send(room_id, text)
                snap, _, _ = self._room_snapshot(wb, room_id)
                return _json_response(
                    {'accepted': True, 'state': snap},
                    status=200,
                    headers={'X-NovaLink-Invalidate': f'room:{room_id}, rooms'},
                )

            # POST /api/rooms/{room}/stop
            if sub == 'stop' and item_id is None:
                if method != 'POST':
                    return _error_response({'error': 'Method not allowed'}, status=405)
                wb.repo.room(room_id)
                await wb.stop(room_id)
                snap, _, _ = self._room_snapshot(wb, room_id)
                return _json_response(
                    {'accepted': True, 'state': snap},
                    status=200,
                    headers={'X-NovaLink-Invalidate': f'room:{room_id}, rooms'},
                )

            # POST /api/rooms/{room}/permissions/{perm_id}
            if sub == 'permissions' and item_id is not None:
                if method != 'POST':
                    return _error_response({'error': 'Method not allowed'}, status=405)
                wb.repo.room(room_id)
                body = await _read_json_body(req)
                option = body.get('option')
                if option is not None and not isinstance(option, str):
                    raise _AgyHttpError(400, 'option must be a string or null')
                live = wb.live.get(room_id)
                if not live or item_id not in (live.get('permissions') or {}):
                    raise _AgyHttpError(404, 'Unknown or expired permission request', code='unknown_permission')
                wb.approve(room_id, item_id, option)
                return _json_response(
                    {'accepted': True, 'room': room_id, 'permission': item_id, 'option': option},
                    status=200,
                    headers={'X-NovaLink-Invalidate': f'room:{room_id}, rooms'},
                )

            # POST /api/rooms/{room}/tasks/{task_id}
            if sub == 'tasks' and item_id is not None:
                if method != 'POST':
                    return _error_response({'error': 'Method not allowed'}, status=405)
                wb.repo.room(room_id)
                body = await _read_json_body(req)
                action = body.get('action')
                if action not in _VALID_TASK_ACTIONS:
                    raise _AgyHttpError(400, 'action must be approve, reject, or cancel')
                await wb.task_action(room_id, item_id, action)
                task = wb.repo.task(room_id, item_id)
                return _json_response(
                    {'accepted': True, 'room': room_id, 'task': task},
                    status=200,
                    headers={'X-NovaLink-Invalidate': f'room:{room_id}, rooms'},
                )

            return _error_response({'error': 'Not found'}, status=404)

        except _AgyHttpError as exc:
            return _error_response({'error': str(exc), **({'code': exc.code} if exc.code else {})}, status=exc.status)
        except ValueError as exc:
            msg = str(exc)
            status = 404 if msg in ('Unknown workbench room', 'Unknown assistant task') else 400
            return _error_response({'error': msg}, status=status)
        except KeyError as exc:
            return _error_response({'error': f'Not found: {exc}'}, status=404)
        except Exception:
            _LOG.exception('Unhandled error in NovaAgyWorkload.handle_http')
            return _error_response({'error': 'Internal server error', 'code': 'internal_error'}, status=500)

    async def open_stream(
        self,
        path: str,
        on_downstream_msg: Callable[[str | bytes], Awaitable[None]],
        on_downstream_close: Callable[[str | None], Awaitable[None]],
    ) -> StreamHandle:
        parsed = urlsplit(path)
        m = _STREAM_ROOM_RE.fullmatch(parsed.path)
        if not m:
            raise ValueError(f'Unsupported AGY stream path: {path}')
        room_id, stream_kind = m[1], m[2]
        query = parse_qs(parsed.query)
        after = 0
        with contextlib.suppress(ValueError, IndexError):
            after = max(0, int((query.get('after') or ['0'])[0]))
        client_epoch = str((query.get('epoch') or query.get('after_epoch') or [''])[0]).strip()
        kinds = _parse_kinds(query.get('kind'))

        wb = self._ensure_workbench()
        wb.repo.room(room_id)  # Validate room exists before opening stream

        loop = asyncio.get_running_loop()
        wakeup = asyncio.Event()
        entry = (loop, wakeup)
        self._room_wakeups.setdefault(room_id, set()).add(entry)
        self._active_streams += 1

        closed_notified = False

        async def notify_close(reason: str | None) -> None:
            nonlocal closed_notified
            if closed_notified:
                return
            closed_notified = True
            self._active_streams = max(0, self._active_streams - 1)
            waiters = self._room_wakeups.get(room_id)
            if waiters is not None:
                waiters.discard(entry)
                if not waiters:
                    self._room_wakeups.pop(room_id, None)
            with contextlib.suppress(Exception):
                await on_downstream_close(reason)

        if stream_kind == 'state':
            async def pump_state() -> None:
                last_sig: str | None = None
                reason: str | None = None
                try:
                    while not self._closed and not getattr(wb, 'closed', False):
                        snap, sig, rev = self._room_snapshot(wb, room_id)
                        if last_sig is None:
                            last_sig = sig
                            if client_epoch != self._stream_epoch or after == 0 or rev != after:
                                await on_downstream_msg(json.dumps(snap, ensure_ascii=False))
                        elif sig != last_sig:
                            last_sig = sig
                            await on_downstream_msg(json.dumps(snap, ensure_ascii=False))
                        try:
                            await asyncio.wait_for(wakeup.wait(), 20.0)
                            wakeup.clear()
                        except TimeoutError:
                            pass
                except asyncio.CancelledError:
                    reason = 'cancelled'
                except Exception as exc:
                    reason = str(exc)
                finally:
                    await notify_close(reason)

            task = asyncio.create_task(pump_state())
            delivery_mode = STREAM_MODE_SNAPSHOT
        else:
            async def pump_events() -> None:
                reason: str | None = None
                sent_seq = after
                try:
                    oldest_seq, latest_seq = wb.repo.event_bounds(room_id)
                    if client_epoch and client_epoch != self._stream_epoch:
                        await on_downstream_msg(json.dumps({
                            'type': 'resync_required',
                            'reason': 'epoch_changed',
                            'room_id': room_id,
                            'stream_epoch': self._stream_epoch,
                            'oldest_seq': oldest_seq,
                            'latest_seq': latest_seq,
                        }, ensure_ascii=False))
                        sent_seq = latest_seq
                    elif after > latest_seq:
                        await on_downstream_msg(json.dumps({
                            'type': 'resync_required',
                            'reason': 'cursor_ahead',
                            'room_id': room_id,
                            'stream_epoch': self._stream_epoch,
                            'oldest_seq': oldest_seq,
                            'latest_seq': latest_seq,
                        }, ensure_ascii=False))
                        sent_seq = latest_seq
                    elif after > 0 and (
                        (oldest_seq > 0 and oldest_seq > after + 1)
                        or self._count_events_after(wb, room_id, after) > self.max_stream_replay
                    ):
                        await on_downstream_msg(json.dumps({
                            'type': 'resync_required',
                            'reason': 'history_gap',
                            'room_id': room_id,
                            'stream_epoch': self._stream_epoch,
                            'oldest_seq': oldest_seq,
                            'latest_seq': latest_seq,
                        }, ensure_ascii=False))
                        sent_seq = latest_seq
                    else:
                        initial_rows = wb.repo.events_after(
                            room_id,
                            after=after,
                            limit=self.max_stream_replay,
                            kinds=kinds,
                        )
                        for row in initial_rows:
                            await on_downstream_msg(
                                json.dumps(self._format_event_entry(room_id, row), ensure_ascii=False),
                            )
                        sent_seq = max(sent_seq, latest_seq)

                    while not self._closed and not getattr(wb, 'closed', False):
                        try:
                            await asyncio.wait_for(wakeup.wait(), 20.0)
                            wakeup.clear()
                        except TimeoutError:
                            pass
                        if self._closed or getattr(wb, 'closed', False):
                            break
                        oldest_now, latest_now = wb.repo.event_bounds(room_id)
                        if latest_now <= sent_seq:
                            continue
                        if self._count_events_after(wb, room_id, sent_seq) > self.max_stream_replay:
                            await on_downstream_msg(json.dumps({
                                'type': 'resync_required',
                                'reason': 'history_gap',
                                'room_id': room_id,
                                'stream_epoch': self._stream_epoch,
                                'oldest_seq': oldest_now,
                                'latest_seq': latest_now,
                            }, ensure_ascii=False))
                            sent_seq = latest_now
                            continue
                        new_rows = wb.repo.events_after(
                            room_id,
                            after=sent_seq,
                            limit=self.max_stream_replay,
                            kinds=kinds,
                        )
                        for row in new_rows:
                            await on_downstream_msg(
                                json.dumps(self._format_event_entry(room_id, row), ensure_ascii=False),
                            )
                        sent_seq = latest_now
                except asyncio.CancelledError:
                    reason = 'cancelled'
                except Exception as exc:
                    reason = str(exc)
                finally:
                    await notify_close(reason)

            task = asyncio.create_task(pump_events())
            delivery_mode = STREAM_MODE_ORDERED_LOG

        async def send_upstream(_text: str) -> None:
            wakeup.set()

        async def close_stream() -> None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
            await notify_close('closed')

        return StreamHandle(
            send_upstream=send_upstream,
            close=close_stream,
            delivery_mode=delivery_mode,
            shareable=True,
            stream_epoch=self._stream_epoch,
        )

    @staticmethod
    def _count_events_after(wb: Any, room_id: str, after: int) -> int:
        row = wb.repo.db.execute(
            'SELECT COUNT(*) AS cnt FROM events WHERE room=? AND seq>?',
            (room_id, int(after)),
        ).fetchone()
        return int(row['cnt']) if row else 0


class NovaAgyEventSync:
    """Forwards Workbench state/event changes to scoped NovaLink control events and push alerts."""

    _ROOM_LIST_KINDS = frozenset({
        'room_created', 'connected', 'disconnected', 'provider_session_replaced', 'status_changed',
    })
    _ATTENTION_KINDS = frozenset({
        'permission_requested', 'permission_resolved', 'permission_changed',
        'assistant_proposed', 'assistant_task', 'task_status',
        'turn_finished', 'turn_failed', 'error',
    })

    def __init__(self, host: NovaLinkHost, workload: NovaAgyWorkload):
        self.host = host
        self.workload = workload
        self._dirty: dict[str, set[str]] = {}
        self._changed = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._unsub: Callable[[], None] | None = None
        self._pushed_attention: set[str] = set()

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        loop = asyncio.get_running_loop()

        def on_change(room: str, kind: str, _seq: int | None) -> None:
            self._dirty.setdefault(room, set()).add(kind)
            with contextlib.suppress(Exception):
                if not loop.is_closed():
                    loop.call_soon_threadsafe(self._changed.set)

        self._unsub = self.workload.add_listener(on_change)
        self._task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        while True:
            self.workload._sync_wb_subscription()
            try:
                await asyncio.wait_for(self._changed.wait(), 1.0)
                self._changed.clear()
            except TimeoutError:
                continue
            batch = dict(self._dirty)
            self._dirty.clear()
            wb = getattr(self.workload.bridge, 'workbench', None)
            if wb is None or getattr(wb, 'closed', False):
                continue
            for room_id, kinds in batch.items():
                if kinds & self._ROOM_LIST_KINDS:
                    ev_name = 'room.created' if 'room_created' in kinds else 'room.changed'
                    with contextlib.suppress(Exception):
                        await self.host.emit_event(
                            ev_name,
                            {'room_id': room_id, 'kinds': sorted(kinds)},
                            workload=self.workload.spec.id,
                            invalidate=('rooms', f'room:{room_id}'),
                        )
                if kinds & self._ATTENTION_KINDS:
                    try:
                        snap, _, _ = self.workload._room_snapshot(wb, room_id)
                    except Exception:
                        continue
                    with contextlib.suppress(Exception):
                        await self.host.emit_event(
                            'room.state',
                            {
                                'room_id': room_id,
                                'status': snap['status'],
                                'pending_permissions_count': len(snap['permissions']),
                                'pending_tasks_count': sum(1 for t in snap['tasks'] if t.get('status') == 'pending'),
                                'latest_seq': snap['latest_seq'],
                            },
                            workload=self.workload.spec.id,
                            invalidate=(f'room:{room_id}', 'rooms'),
                        )
                    if self.host.server_supports('web_push'):
                        for perm in snap['permissions']:
                            pkey = f"agy-perm:{perm.get('id')}"
                            if pkey not in self._pushed_attention:
                                self._pushed_attention.add(pkey)
                                title = str(perm.get('title') or 'AGY 请求工具审批')[:120]
                                with contextlib.suppress(Exception):
                                    await self.host.notify(
                                        title,
                                        '请打开 AGY Workbench 确认或拒绝操作',
                                        workload=self.workload.spec.id,
                                        tag=pkey,
                                    )
                        for task in snap['tasks']:
                            if task.get('status') != 'pending':
                                continue
                            tkey = f"agy-task:{task.get('id')}"
                            if tkey not in self._pushed_attention:
                                self._pushed_attention.add(tkey)
                                with contextlib.suppress(Exception):
                                    await self.host.notify(
                                        'AGY 提议 NOVA 助理任务',
                                        '请打开 AGY Workbench 批准或拒绝该委派任务',
                                        workload=self.workload.spec.id,
                                        tag=tkey,
                                    )

    async def stop(self) -> None:
        if self._unsub is not None:
            with contextlib.suppress(Exception):
                self._unsub()
            self._unsub = None
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None


def attach_nova_agy(
    host: NovaLinkHost,
    bridge: Any,
    *,
    workload_id: str = AGY_WORKLOAD_ID,
    title: str = AGY_WORKLOAD_TITLE,
    ui_entry: str = AGY_WORKLOAD_UI_ENTRY,
    default: bool = False,
    max_stream_replay: int = 200,
) -> tuple[NovaAgyWorkload, NovaAgyEventSync]:
    """Attach NOVA's independent AGY Workbench WorkloadAdapter to a NovaLinkHost."""
    workload = NovaAgyWorkload(
        bridge,
        workload_id=workload_id,
        title=title,
        ui_entry=ui_entry,
        default=default,
        max_stream_replay=max_stream_replay,
    )
    host.register_workload(workload)
    events = NovaAgyEventSync(host, workload)
    return workload, events

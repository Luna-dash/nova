"""Project the desktop host onto the Nova Cloud Chat & v2 relay protocol.

The portal cannot dispatch arbitrary desktop RPCs. All mutations use the same
store, execution host, and durable submission receipts as the desktop UI.
"""
import asyncio
from collections import OrderedDict
import contextlib
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import time
from urllib.parse import parse_qs, urlsplit

from nova.attachments import AttachmentError
from nova.bridge.errors import (
    NovaError,
    SESSION_COMPACTING,
    SESSION_DELETED,
    SESSION_GLOBAL_BUSY,
)
from nova.bridge.legacy_compat import legacy_receipt_fingerprint
from nova.bridge_policy import bridge_path_policy
from nova.deliverables import report_items
from nova.presentation import split_summary
from nova.remote_artifacts import RemoteArtifactStore, RemoteUploadStore, TransferError

SESSION = re.compile(r'/api/sessions/([A-Za-z0-9_-]{1,128})(?:/([a-z-]+))?')
ARTIFACT = re.compile(r'/api/sessions/([A-Za-z0-9_-]{1,128})/artifacts/([A-Za-z0-9_-]{43})(?:/(thumbnail|preview))?')
REQUEST = re.compile(r'[A-Za-z0-9_:-]{1,100}')
HEX64 = re.compile(r'[a-f0-9]{64}')
TERMINAL_RUN_STATUSES = frozenset({'completed', 'failed', 'cancelled', 'interrupted', 'needs_review'})

CHAT_APPROVAL_MODES = (
    {
        'key': 'trusted',
        'label': '护栏放权',
        'description': '常规读写与脚本直接执行，高危红线与权限扩展需人工确认',
    },
    {
        'key': 'auto',
        'label': '完全放权',
        'description': '自动执行常规工具，权限扩展与记忆归档仍需人工确认',
    },
)
VALID_APPROVAL_MODES = frozenset(m['key'] for m in CHAT_APPROVAL_MODES)

_TOOL_LABELS = {
    'file_read': '读取文件',
    'file_write': '写入文件',
    'file_patch': '修改文件',
    'search_text': '搜索文本',
    'list_files': '浏览目录',
    'file_search': '搜索文件',
    'file_list': '浏览目录',
    'code_run': '运行命令',
    'code_navigate': '代码导航',
    'output_read': '读取输出',
    'web_search': '联网搜索',
    'web_fetch': '读取网页',
    'web_map': '站点索引',
    'web_scan': '浏览网页',
    'web_execute_js': '执行浏览器脚本',
    'memory_search': '检索记忆',
    'memory_get': '读取记忆',
    'memory_write': '写入记忆',
    'subagent_run': '委派子代理',
    'subagent_send': '联系子代理',
    'subagent_wait': '等待子代理',
    'subagent_stop': '停止子代理',
    'report_task': '登记交付物',
    'ask_user': '等待回复',
    'request_read_access': '申请读取权限',
}


def text_content(content):
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        text = content.get('text')
        if isinstance(text, str):
            return text
        return ''
    return '\n'.join(
        part['text'] for part in content
        if isinstance(part, dict)
        and part.get('type') in ('text', 'input_text', 'output_text')
        and isinstance(part.get('text'), str)
    ) if isinstance(content, list) else ''


def _user_text_content(content):
    text = text_content(content)
    if isinstance(content, dict):
        atts = content.get('attachments')
        if isinstance(atts, list) and atts:
            names = [str(a.get('name') or a.get('artifact_id') or '附件') for a in atts if isinstance(a, dict)]
            if names and text in ('', '(image attached)', '(file attached)', '(attachment)'):
                return '附件：' + '、'.join(names[:8])
    return text


def _tool_label(name: str) -> str:
    return _TOOL_LABELS.get(name, name or '工具')


def _calls_summary(calls: list[dict]) -> str:
    names = []
    for call in calls:
        tname = call.get('tool_name') or ''
        if not tname or tname == 'ask_user':
            continue
        label = _tool_label(tname)
        if label not in names:
            names.append(label)
    if not names:
        return ''
    head = '、'.join(names[:3])
    return f'{head}等 {len(names)} 项操作' if len(names) > 3 else head


class PortalError(Exception):
    def __init__(self, status, message, *, payload=None):
        super().__init__(message)
        self.status = status
        self.payload = payload


@dataclass
class PortalResponse:
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes | None = b''
    stream: object | None = None

    @classmethod
    def json(cls, data, *, status: int = 200, headers: dict[str, str] | None = None) -> 'PortalResponse':
        raw = json.dumps(data, ensure_ascii=False).encode('utf-8')
        hdrs = {'content-type': 'application/json'}
        if headers:
            hdrs.update(headers)
        return cls(status=status, headers=hdrs, body=raw)

    @classmethod
    def text(cls, message: str, *, status: int = 200, headers: dict[str, str] | None = None) -> 'PortalResponse':
        hdrs = {'content-type': 'text/plain; charset=utf-8'}
        if headers:
            hdrs.update(headers)
        return cls(status=status, headers=hdrs, body=message.encode('utf-8'))


class DesktopPortal:
    def __init__(self, bridge):
        self.bridge = bridge
        home = getattr(getattr(bridge, 'args', None), 'home', None)
        self._signing = self._load_or_create_signing_key(home)
        self.artifacts = RemoteArtifactStore(bridge)
        store_path = getattr(getattr(bridge, 'store', None), 'path', None)
        if store_path is not None and str(store_path) != ':memory:':
            upload_dir = Path(store_path).parent / 'portal-uploads'
        else:
            upload_dir = (Path(home) / 'portal-uploads') if home is not None else (Path.cwd() / '.nova-portal-uploads')
        self.uploads = RemoteUploadStore(upload_dir)
        self._answer_receipts: dict[tuple[str, str, str], tuple[float, str, dict]] = {}
        self._send_uploads: dict[tuple[str, str, str], tuple[float, str, tuple[str, ...], list[str]]] = {}
        self._operations: dict[str, str] = {}
        self._progress_meta: OrderedDict[str, dict] = OrderedDict()

    @staticmethod
    def _load_or_create_signing_key(home) -> bytes:
        """Keep opaque /api/projects HMAC IDs stable across desktop restarts."""
        if home is None:
            return secrets.token_bytes(32)
        key_path = Path(home) / '.portal_project_key'
        with contextlib.suppress(OSError, ValueError, UnicodeDecodeError):
            if key_path.is_file():
                raw = bytes.fromhex(key_path.read_text(encoding='ascii').strip())
                if len(raw) == 32:
                    return raw
        key = secrets.token_bytes(32)
        try:
            key_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = key_path.with_name(f'.portal_project_key.{secrets.token_hex(6)}.tmp')
            try:
                tmp.write_text(key.hex(), encoding='ascii')
                if os.name != 'nt':
                    with contextlib.suppress(OSError):
                        os.chmod(tmp, 0o600)
                tmp.replace(key_path)
            finally:
                with contextlib.suppress(OSError):
                    if tmp.exists():
                        tmp.unlink()
        except OSError:
            pass
        return key

    def evict_session(self, sid: str) -> None:
        self._progress_meta.pop(sid, None)

    def close(self):
        self.uploads.close()

    def session(self, sid):
        try:
            info = self.bridge.store.session_info(sid)
        except ValueError:
            raise PortalError(404, '会话不存在') from None
        if info.get('deleted_at') is not None:
            raise PortalError(404, '会话不存在')
        # Never expose hidden child delegation sessions directly.
        if self.bridge.store.db.execute(
            'SELECT 1 FROM delegations WHERE child_session_id=? LIMIT 1', (sid,)
        ).fetchone() is not None:
            raise PortalError(404, '会话不存在')
        return info

    def _default_llm_key(self) -> str:
        try:
            return str(self.bridge.model_settings().get('default_profile') or '')
        except Exception:
            return ''

    def _model_catalog(self, settings_cfg: dict | None = None) -> list[dict]:
        if settings_cfg is None:
            try:
                cfg = self.bridge.model_settings()
            except Exception:
                return []
        else:
            cfg = settings_cfg
        allowed = cfg.get('session_models')
        allowed_set = set(allowed) if isinstance(allowed, list) and allowed else None
        out = []
        for opt in cfg.get('models', []):
            key = opt.get('id')
            if not isinstance(key, str) or not key:
                continue
            if allowed_set is not None and key not in allowed_set:
                continue
            model_id = str(opt.get('model') or '').strip()
            label = key if (not model_id or model_id == key) else f'{key} · {model_id}'
            out.append({'key': key, 'name': label})
        return out

    def _protected_roots(self) -> tuple[Path, ...]:
        _, denied, _, _ = bridge_path_policy(getattr(self.bridge, 'args', None))
        roots = []
        for raw in denied:
            try:
                roots.append(Path(raw).resolve())
            except OSError:
                pass
        return tuple(roots)

    def _project_catalog(self) -> dict[str, dict]:
        """Opaque HMAC-keyed catalog of existing local workspace directories used by NOVA sessions."""
        protected = self._protected_roots()
        rows = self.bridge.store.db.execute(
            "SELECT DISTINCT workspace, workspace_kind, workspace_name FROM sessions "
            "WHERE deleted_at IS NULL AND workspace_kind IN ('directory', 'retained') "
            'AND NOT EXISTS (SELECT 1 FROM delegations d WHERE d.child_session_id=sessions.id) '
            'ORDER BY created_at DESC'
        ).fetchall()
        candidates = []
        seen_paths = set()
        for row in rows:
            raw = row['workspace']
            if not isinstance(raw, str) or not raw.strip():
                continue
            try:
                resolved = Path(raw).resolve(strict=True)
            except OSError:
                continue
            if not resolved.is_dir():
                continue
            if any(resolved == p or resolved.is_relative_to(p) for p in protected):
                continue
            canonical = str(resolved)
            if canonical in seen_paths:
                continue
            seen_paths.add(canonical)
            base_name = (
                (row['workspace_name'] or '').strip()
                if row['workspace_kind'] == 'retained'
                else ''
            ) or resolved.name or canonical
            candidates.append((canonical, resolved, base_name))
        # Disambiguate duplicate folder basenames with parent folder name without exposing full path.
        counts: dict[str, int] = {}
        for _, _, base_name in candidates:
            counts[base_name] = counts.get(base_name, 0) + 1
        catalog = {}
        for canonical, resolved, base_name in candidates:
            label = f'{resolved.parent.name} / {base_name}' if counts[base_name] > 1 and resolved.parent.name else base_name
            key = hmac.new(self._signing, canonical.encode('utf-8'), hashlib.sha256).hexdigest()
            catalog[key] = {'path': canonical, 'label': label}
        return catalog

    @staticmethod
    def _project_name(row: dict) -> str | None:
        kind = row.get('workspace_kind') or 'directory'
        if kind == 'scratch':
            return None
        if kind == 'retained':
            name = (row.get('workspace_name') or '').strip()
            if name:
                return name
        ws = row.get('workspace')
        if isinstance(ws, str) and ws.strip():
            return Path(ws).name or None
        return None

    @staticmethod
    def _llm_key(row: dict, default_llm: str = '') -> str:
        raw = row.get('main_model_json')
        if isinstance(raw, str) and raw:
            try:
                saved = json.loads(raw)
                if isinstance(saved, dict) and isinstance(saved.get('profile_id'), str) and saved['profile_id']:
                    return saved['profile_id']
            except ValueError:
                pass
        return default_llm

    def _pending_approval_entries(self, sid: str) -> list[dict]:
        if not self.bridge.busy(sid):
            return []
        ctrl = self.bridge.controllers.get(sid)
        if ctrl is None:
            return []
        plugins = getattr(ctrl, 'plugins', None)
        if plugins is not None and callable(getattr(plugins, 'approval_children', None)):
            from nova.approvals import ApprovalFacade
            entries = ApprovalFacade(ctrl).pending()
        else:
            ap = getattr(ctrl, 'approval', None)
            entries = (
                [{'session': sid, 'worker': False, 'approval': dict(ap)}]
                if isinstance(ap, dict) and ap.get('decision') is None
                else []
            )
        return [
            entry for entry in entries
            if isinstance(entry.get('approval'), dict)
            and entry['approval'].get('decision') is None
            and isinstance(entry['approval'].get('id'), str)
            and entry['approval']['id']
        ]

    def _serialize_pending_approvals(self, sid: str) -> list[dict]:
        items = []
        for entry in self._pending_approval_entries(sid):
            ap = entry['approval']
            snap = ap.get('snapshot') if isinstance(ap.get('snapshot'), dict) else {}
            tool = str(snap.get('tool') or ap.get('tool') or ap.get('tool_name') or '敏感操作')
            tool_label = _tool_label(tool)
            assessment = ap.get('assessment') if isinstance(ap.get('assessment'), dict) else None
            session_grant_key = ap.get('session_grant_key')
            session_grant_label = str(ap.get('session_grant_label') or '本会话同类放行')[:40]
            preview_obj = snap.get('preview') if snap.get('preview') is not None else snap.get('arguments')
            details_parts = []
            if assessment:
                if assessment.get('summary'):
                    details_parts.append(str(assessment['summary']))
                if assessment.get('reason'):
                    details_parts.append(f"说明：{assessment['reason']}")
                meta = ' · '.join(p for p in (
                    f"风险：{assessment['risk']}" if assessment.get('risk') else '',
                    f"来源：{assessment['route']}" if assessment.get('route') else '',
                ) if p)
                if meta:
                    details_parts.append(meta)
            if preview_obj is not None:
                try:
                    rendered = (
                        preview_obj
                        if isinstance(preview_obj, str)
                        else json.dumps(preview_obj, ensure_ascii=False, indent=2)
                    )
                except (TypeError, ValueError):
                    rendered = str(preview_obj)
                if rendered:
                    details_parts.append(rendered[:6000])
            actions = [
                {'decision': 'deny', 'label': '拒绝', 'tone': 'danger'},
                {'decision': 'once', 'label': '仅允许本次', 'tone': 'primary'},
            ]
            if session_grant_key:
                actions.append({'decision': 'session', 'label': session_grant_label, 'tone': 'secondary'})
            worker = bool(entry.get('worker'))
            prefix = '[子代理] ' if worker else ''
            items.append({
                'id': ap['id'],
                'tool': tool,
                'title': f'{prefix}请求授权：{tool_label}',
                'details': '\n\n'.join(details_parts),
                'hint': (
                    '可仅授权本次，或在本会话内放行同类操作（重启或拒绝后失效）。'
                    if session_grant_key
                    else '高危或专项操作仅授权本次，不会自动允许后续操作。'
                ),
                'allow_session': bool(session_grant_key),
                'session_grant_label': session_grant_label if session_grant_key else None,
                'worker': worker,
                'actions': actions,
            })
        return items

    def _pending_question(self, ctrl):
        """Return (delegation_id_or_None, question_dict) for parent or first active subagent question."""
        if ctrl is None:
            return None, None
        if ctrl.question and not ctrl.question.get('answered'):
            return None, ctrl.question
        plugins = getattr(ctrl, 'plugins', None)
        delegate = plugins.get('subagents') if plugins is not None else None
        host = getattr(delegate, 'host', None)
        if host is not None:
            for ident in tuple(host.tasks):
                qs = host.questions(ident)
                if qs:
                    return ident, qs[0]
        return None, None

    def row(
        self,
        row,
        *,
        default_llm: str | None = None,
        prefetched_runs: tuple | None = None,
        approval_mode: str | None = None,
    ):
        if default_llm is None:
            default_llm = self._default_llm_key()
        sid = row['id']
        title = (row.get('title') or '').strip() or (row.get('task_preview') or '').strip() or ''
        rt = self.runtime(sid, prefetched_runs=prefetched_runs)
        ctrl = self.bridge.controllers.get(sid)
        _, pending_q = self._pending_question(ctrl)
        waiting_q = bool(pending_q)
        pending_approvals = rt.get('pending_approvals') or []
        out = {
            'id': sid,
            'title': title,
            'created_at': row.get('created_at'),
            'updated_at': row.get('updated_at') or row.get('created_at'),
            'status': rt['status'],
            'llm_key': self._llm_key(row, default_llm),
            'approval_mode': approval_mode if approval_mode is not None else self.bridge.store.approval_mode(sid),
            'needs_attention': waiting_q or bool(pending_approvals),
            'pending_approval_count': len(pending_approvals),
        }
        if pending_approvals:
            out['pending_approvals'] = pending_approvals
        project_name = self._project_name(row)
        if project_name:
            out['project_name'] = project_name
        return out

    def session_row(self, sid: str) -> dict:
        rows = self.bridge.store._session_summaries(session=sid)
        if not rows:
            raise PortalError(404, '会话不存在')
        return self.row(rows[0])

    def _batch_latest_and_completed_runs(self, sids: list[str]) -> dict[str, tuple[dict | None, dict | None]]:
        """Load latest and latest terminal run for many sessions in chunked SQL queries."""
        ids = list(dict.fromkeys(sid for sid in sids if isinstance(sid, str) and sid))
        if not ids:
            return {}
        latest_by_sid: dict[str, dict] = {}
        completed_by_sid: dict[str, dict] = {}
        for offset in range(0, len(ids), 500):
            chunk = ids[offset:offset + 500]
            placeholders = ','.join('?' for _ in chunk)
            for row in self.bridge.store.db.execute(
                'SELECT r.session_id, r.id, r.status, r.end_reason FROM runs r '
                'JOIN ('
                f'  SELECT session_id, MAX(rowid) AS max_rowid FROM runs WHERE session_id IN ({placeholders}) GROUP BY session_id'
                ') m ON m.max_rowid=r.rowid',
                chunk,
            ).fetchall():
                latest_by_sid[row['session_id']] = dict(row)
            for row in self.bridge.store.db.execute(
                'SELECT r.session_id, r.id, r.status, r.end_reason FROM runs r '
                'JOIN ('
                f'  SELECT session_id, MAX(rowid) AS max_rowid FROM runs WHERE session_id IN ({placeholders}) '
                "  AND status IN ('completed','failed','cancelled','interrupted','needs_review') GROUP BY session_id"
                ') m ON m.max_rowid=r.rowid',
                chunk,
            ).fetchall():
                completed_by_sid[row['session_id']] = dict(row)
        return {sid: (latest_by_sid.get(sid), completed_by_sid.get(sid)) for sid in ids}

    def _latest_and_completed_runs(self, sid: str):
        latest = self.bridge.store.db.execute(
            'SELECT id, status, end_reason FROM runs WHERE session_id=? ORDER BY rowid DESC LIMIT 1',
            (sid,),
        ).fetchone()
        completed = self.bridge.store.db.execute(
            "SELECT id, status, end_reason FROM runs WHERE session_id=? "
            "AND status IN ('completed','failed','cancelled','interrupted','needs_review') "
            'ORDER BY rowid DESC LIMIT 1',
            (sid,),
        ).fetchone()
        return latest, completed

    def runtime(self, sid, *, fallback_run_id: str | None = None, prefetched_runs: tuple | None = None):
        running = self.bridge.busy(sid)
        ctrl = self.bridge.controllers.get(sid)
        if prefetched_runs is not None:
            latest, completed = prefetched_runs
        else:
            latest, completed = self._latest_and_completed_runs(sid)
        latest_id = latest['id'] if latest else None
        latest_status = latest['status'] if latest else None
        active_id = (getattr(ctrl, 'active', None) if ctrl else None) or latest_id or fallback_run_id

        _, pending_q = self._pending_question(ctrl)
        waiting_q = bool(running and pending_q)
        pending_approvals = self._serialize_pending_approvals(sid) if running else []
        waiting_a = bool(pending_approvals)

        if waiting_q:
            # Expose 'idle' while ask_user awaits an answer so the cloud Chat composer
            # and askUserCard options remain enabled; POST /runs routes into ctrl.answer().
            status = 'idle'
            phase = 'question'
            run_id = active_id
        elif running:
            if latest_status == 'stopping':
                status = 'aborting'
                phase = 'stopping'
            elif waiting_a:
                status = 'running'
                phase = 'approval'
            else:
                status = 'running'
                phase = 'running'
            run_id = active_id
        else:
            has_err = bool(self.bridge.errors.get(sid)) or latest_status == 'failed'
            status = 'error' if has_err else 'idle'
            phase = 'idle'
            run_id = latest_id or fallback_run_id

        out = {
            'status': status,
            'run_id': run_id,
            'completed_run_id': completed['id'] if completed else None,
            'outcome': completed['status'] if completed else None,
            'phase': phase,
            'pending_approvals': pending_approvals,
        }
        if run_id and run_id in self._operations:
            out['operation'] = self._operations[run_id]
        return out

    def _active_subagents_summary(self, ctrl) -> str:
        plugins = getattr(ctrl, 'plugins', None) if ctrl else None
        delegate = plugins.get('subagents') if plugins is not None else None
        host = getattr(delegate, 'host', None)
        controllers = getattr(host, 'controllers', None) if host is not None else None
        tasks = getattr(host, 'tasks', None) if host is not None else None
        if not controllers or not tasks:
            return ''
        active_children = [
            child for ident, child in controllers.items()
            if ident in tasks and not tasks[ident].done()
        ]
        if not active_children:
            return ''
        count = len(active_children)
        tools = []
        for child in active_children:
            clive = getattr(child, 'live', None)
            if isinstance(clive, dict) and clive.get('tool'):
                tools.append(_tool_label(str(clive['tool'])))
        detail = f'（{", ".join(tools[:2])}）' if tools else ''
        return f'子代理并行处理中（{count} 个）{detail}'

    def _build_assistant_turn(self, turn_no: int, raw_text: str, step_calls: list[dict]) -> tuple[dict, str, dict | None, list[dict]]:
        summaries, body = split_summary(raw_text)
        question = None
        artifacts = []
        for call in step_calls:
            tname = call.get('tool_name')
            if tname == 'ask_user':
                try:
                    args = json.loads(call.get('args_json') or '{}')
                except ValueError:
                    args = {}
                q_text = args.get('question')
                if isinstance(q_text, str) and q_text.strip():
                    cands = [c for c in (args.get('candidates') or []) if isinstance(c, str) and c.strip()]
                    question = {'question': q_text.strip(), 'candidates': cands}
            elif tname == 'report_task' and call.get('state') == 'succeeded':
                try:
                    res = json.loads(call.get('result_json') or '{}')
                except ValueError:
                    res = {}
                artifacts.extend(report_items(res))
        tool_summary = _calls_summary(step_calls)
        summary = summaries[-1] if summaries else (tool_summary or ('等待回复' if question else f'第 {turn_no} 步'))
        turn = {
            'turn': turn_no,
            'summary': summary[:80],
            'content': body[:16000],
        }
        return turn, body, question, artifacts

    def _run_calls_by_seq(self, sid: str, seqs: list[int]) -> dict[int, list[dict]]:
        if not seqs:
            return {}
        placeholders = ','.join('?' for _ in seqs)
        rows = self.bridge.store.db.execute(
            'SELECT c.id, c.tool_name, c.state, c.args_json, c.result_json, m.seq AS message_seq '
            'FROM messages m '
            'JOIN steps s ON s.id=m.step_id '
            'JOIN calls c ON c.step_id=s.id '
            f"WHERE m.session_id=? AND m.role='assistant' AND m.seq IN ({placeholders}) ORDER BY m.seq, c.ordinal",
            (sid, *seqs),
        ).fetchall()
        grouped: dict[int, list[dict]] = {}
        for row in rows:
            grouped.setdefault(row['message_seq'], []).append(dict(row))
        return grouped

    def progress(self, sid, *, owner: str = ''):
        runtime = self.runtime(sid)
        meta = self._progress_meta.get(sid)
        if meta is None:
            meta = {'revision': 0, 'history_revision': 0, 'last_status': None}
            self._progress_meta[sid] = meta
            if len(self._progress_meta) > 512:
                self._progress_meta.popitem(last=False)
        else:
            self._progress_meta.move_to_end(sid)
        prev_status = meta['last_status']
        if prev_status is None or (runtime['status'] in ('idle', 'error') and prev_status not in ('idle', 'error', None)):
            meta['history_revision'] += 1
        meta['last_status'] = runtime['status']
        meta['revision'] += 1

        ctrl = self.bridge.controllers.get(sid)
        live = getattr(ctrl, 'live', None) if ctrl else None
        live = live if isinstance(live, dict) else {}
        items = []

        sub_q_ident, sub_q = self._pending_question(ctrl)
        has_sub_question = bool(
            runtime.get('phase') == 'question' and sub_q_ident is not None and sub_q is not None
        )
        if (runtime['status'] in ('running', 'aborting') or has_sub_question) and runtime.get('run_id'):
            run_id = runtime['run_id']
            # Project already-committed steps of the active run plus live phase telemetry.
            committed_rows = self.bridge.store.db.execute(
                "SELECT m.seq, m.content_json, e.created_at FROM messages m "
                'LEFT JOIN events e ON e.session_id=m.session_id AND e.seq=m.seq '
                "WHERE m.session_id=? AND m.run_id=? AND m.role='assistant' ORDER BY m.seq",
                (sid, run_id),
            ).fetchall()
            calls_by_seq = self._run_calls_by_seq(sid, [r['seq'] for r in committed_rows])
            turns = []
            for idx, crow in enumerate(committed_rows, 1):
                raw_text = text_content(json.loads(crow['content_json']))
                turn, _, _, _ = self._build_assistant_turn(idx, raw_text, calls_by_seq.get(crow['seq'], []))
                turns.append(turn)

            live_text = ''
            live_summary = ''
            live_question = None
            phase = live.get('phase') if live.get('run_id') == run_id else None
            pending_approvals = runtime.get('pending_approvals') or []
            if has_sub_question:
                q_text = str(sub_q.get('text') or '').strip()
                q_cands = [
                    str(opt.get('label')).strip()
                    for opt in (sub_q.get('options') or ())
                    if isinstance(opt, dict) and isinstance(opt.get('label'), str) and opt.get('label').strip()
                ]
                live_summary = '子代理等待你的回复'
                live_text = q_text[:16000]
                if q_text:
                    live_question = {'question': q_text[:16000], 'candidates': q_cands}
            elif pending_approvals:
                ap_tool = _tool_label(str(pending_approvals[0].get('tool') or '敏感操作'))
                live_summary = f'等待授权审批 · {ap_tool}'
                live_text = f'当前操作「{ap_tool}」正在等待授权，请在下方审批卡片选择允许或拒绝。'
            elif phase == 'model' and live.get('text'):
                summaries, body = split_summary(str(live['text']))
                live_summary = summaries[-1] if summaries else '正在生成回复…'
                live_text = body[:64000]
            elif phase == 'tool':
                tlabel = _tool_label(str(live.get('tool') or ''))
                sub_note = self._active_subagents_summary(ctrl)
                live_summary = sub_note or f'正在执行 · {tlabel}'
                live_text = ''
            elif phase == 'retry':
                attempt = live.get('retry') or 1
                live_summary = f'连接波动，正在第 {attempt} 次重试…'
            elif phase == 'maintenance':
                live_summary = str(live.get('label') or '正在整理上下文…')
            elif runtime['status'] == 'aborting':
                live_summary = '正在停止任务…'

            if live_summary or live_text:
                turns.append({
                    'turn': len(turns) + 1,
                    'summary': live_summary[:80] or '处理中…',
                    'content': live_text[:16000],
                })
            if turns or live_text or live_question is not None:
                live_ordinal = committed_rows[-1]['seq'] if committed_rows else (self.bridge.store.latest_event_seq(sid) + 1)
                items.append({
                    'id': f'{sid}:assistant:{run_id}',
                    'ordinal': live_ordinal,
                    'role': 'assistant',
                    'run_id': run_id,
                    'content': live_text[:64000],
                    'compact': True,
                    'streaming': not has_sub_question,
                    'progress': {
                        'turns': turns,
                        'turn_count': len(turns),
                        'final_body': live_text[:64000],
                        'question': live_question,
                    },
                })
        return {
            'type': 'progress',
            'session_id': sid,
            'presentation_version': 1,
            'runtime': runtime,
            'items': items,
            'revision': meta['revision'],
            'history_revision': meta['history_revision'],
        }

    def history(self, sid, query, *, owner: str = ''):
        try:
            limit = min(40, max(1, int(query.get('limit', ['40'])[0])))
            before = int(query['before'][0]) if 'before' in query else None
            if before is not None and not 0 < before < 2**63:
                raise ValueError()
        except ValueError:
            raise PortalError(400, '无效历史游标') from None

        # Collect logical groups from newest backwards until we have limit + 1 groups
        # (and never split a run's consecutive assistant rows across a batch boundary).
        groups: list[dict] = []  # newest -> oldest
        cursor = before
        exhausted = False
        while len(groups) <= limit + 1 and not exhausted:
            rows = self.bridge.message_rows(sid, before=cursor, limit=64)
            if not rows:
                exhausted = True
                break
            if len(rows) < 64:
                exhausted = True
            cursor = rows[0]['seq']
            for row in reversed(rows):
                role = row['role']
                if role not in ('user', 'assistant'):
                    continue
                if role == 'user':
                    content = _user_text_content(json.loads(row['content_json']))
                    if not content:
                        continue
                    groups.append({
                        'role': 'user',
                        'run_id': row['run_id'],
                        'rows': [row],
                        'first_seq': row['seq'],
                        'last_seq': row['seq'],
                    })
                else:
                    # Merge consecutive assistant rows belonging to the same run.
                    if (
                        groups
                        and groups[-1]['role'] == 'assistant'
                        and row['run_id'] is not None
                        and groups[-1]['run_id'] == row['run_id']
                    ):
                        groups[-1]['rows'].append(row)
                        groups[-1]['first_seq'] = row['seq']
                    else:
                        groups.append({
                            'role': 'assistant',
                            'run_id': row['run_id'],
                            'rows': [row],
                            'first_seq': row['seq'],
                            'last_seq': row['seq'],
                        })

        has_more = len(groups) > limit
        page_groups = groups[:limit][::-1]  # oldest -> newest

        # Batch-load calls and runs for all assistant groups on this page.
        assistant_seqs = []
        run_ids = set()
        for grp in page_groups:
            if grp['run_id']:
                run_ids.add(grp['run_id'])
            if grp['role'] == 'assistant':
                grp['rows'].reverse()  # chronological order within the group
                assistant_seqs.extend(r['seq'] for r in grp['rows'])

        calls_by_seq = self._run_calls_by_seq(sid, assistant_seqs)
        runs_by_id: dict[str, dict] = {}
        last_assistant_by_run: dict[str, int] = {}
        if run_ids:
            placeholders = ','.join('?' for _ in run_ids)
            for rrow in self.bridge.store.db.execute(
                f'SELECT id, status, end_reason FROM runs WHERE session_id=? AND id IN ({placeholders})',
                (sid, *run_ids),
            ):
                runs_by_id[rrow['id']] = dict(rrow)
            for mrow in self.bridge.store.db.execute(
                f"SELECT run_id, MAX(seq) AS max_seq FROM messages WHERE session_id=? AND role='assistant' "
                f'AND run_id IN ({placeholders}) GROUP BY run_id',
                (sid, *run_ids),
            ):
                last_assistant_by_run[mrow['run_id']] = mrow['max_seq']

        items = []
        has_artifacts = False
        for grp in page_groups:
            if grp['role'] == 'user':
                row = grp['rows'][0]
                content = _user_text_content(json.loads(row['content_json']))
                item = {
                    'id': str(row['seq']),
                    'ordinal': row['seq'],
                    'role': 'user',
                    'run_id': row['run_id'],
                    'content': content[:64000],
                    'compact': True,
                    'timestamp': row['created_at'],
                }
                if row['run_id'] and row['run_id'] in self._operations:
                    item['operation'] = self._operations[row['run_id']]
                items.append(item)
                continue

            step_rows = grp['rows']
            run_id = grp['run_id']
            run_info = runs_by_id.get(run_id) if run_id else None
            is_last_of_run = bool(run_id and last_assistant_by_run.get(run_id) == grp['last_seq'])
            run_status = run_info['status'] if run_info else None
            is_terminal = bool(is_last_of_run and run_status in TERMINAL_RUN_STATUSES)

            turns = []
            all_artifacts = []
            final_question = None
            last_nonempty_body = ''
            last_step_body = ''
            last_step_has_tools = False
            report_summary_fallback = ''

            for idx, srow in enumerate(step_rows, 1):
                raw_text = text_content(json.loads(srow['content_json']))
                scalls = calls_by_seq.get(srow['seq'], [])
                turn, body, question, step_artifacts = self._build_assistant_turn(idx, raw_text, scalls)
                all_artifacts.extend(step_artifacts)
                for c in scalls:
                    if c.get('tool_name') == 'report_task' and c.get('state') == 'succeeded':
                        try:
                            rs = json.loads(c.get('result_json') or '{}').get('summary')
                            if isinstance(rs, str) and rs.strip():
                                report_summary_fallback = rs.strip()
                        except ValueError:
                            pass
                has_non_ask_tools = any(c.get('tool_name') not in (None, '', 'ask_user') for c in scalls)
                if idx < len(step_rows) or has_non_ask_tools:
                    turns.append(turn)
                if body:
                    last_nonempty_body = body
                if idx == len(step_rows):
                    last_step_body = body
                    last_step_has_tools = has_non_ask_tools
                    if question is not None:
                        final_question = question

            if last_step_body and not last_step_has_tools:
                final_body = last_step_body
            elif last_step_body:
                final_body = last_step_body
            elif report_summary_fallback:
                final_body = report_summary_fallback
            elif last_nonempty_body:
                final_body = last_nonempty_body
            elif is_terminal and run_status in ('failed', 'cancelled', 'interrupted', 'needs_review'):
                reason = (run_info.get('end_reason') or '').strip() if run_info else ''
                fallback_labels = {
                    'failed': '执行失败',
                    'cancelled': '任务已停止',
                    'interrupted': '任务已中断',
                    'needs_review': '任务结束，需要核查',
                }
                final_body = f'{fallback_labels[run_status]}：{reason}' if reason else fallback_labels[run_status]
            else:
                final_body = ''

            if not final_body and not turns and final_question is None and not all_artifacts:
                continue

            item = {
                'id': str(grp['last_seq']),
                'ordinal': grp['last_seq'],
                'role': 'assistant',
                'run_id': run_id,
                'content': (final_body or (turns[-1]['content'] if turns else ''))[:64000],
                'compact': True,
                'timestamp': step_rows[-1]['created_at'],
                'progress': {
                    'turns': turns,
                    'turn_count': len(turns),
                    'final_body': final_body[:64000],
                    'question': final_question,
                },
            }
            if is_terminal:
                item['outcome'] = run_status
            if all_artifacts and owner:
                published = self.artifacts.publish_report_items(sid, owner, all_artifacts)
                if published:
                    item['artifacts'] = published
                    has_artifacts = True
            items.append(item)

        next_before = page_groups[0]['first_seq'] if (has_more and page_groups) else None
        return {
            'session_id': sid,
            'presentation_version': 1,
            'items': items,
            'has_more': has_more,
            'next_before': next_before,
        }, has_artifacts

    @staticmethod
    def _submission_id(owner: str, op: str, request_id: str) -> str:
        digest = hashlib.sha256((owner + ':' + op + ':' + request_id).encode()).hexdigest()
        return 'portal-' + digest

    async def write(self, op, body, owner, *, staged_uploads=None, require_globally_idle=False, receipt_scope=None, **params):
        request_id = body.get('request_id')
        if not isinstance(request_id, str) or not REQUEST.fullmatch(request_id):
            raise PortalError(400, '缺少有效请求标识')
        # Use the same durable receipt as the desktop; reconnects must not replay writes.
        submission_id = self._submission_id(owner, op, request_id)
        legacy_req = dict(op=op, **params)
        fp = legacy_receipt_fingerprint(legacy_req, receipt_scope)
        if op == 'send':
            v2_op = 'sessions.send'
            payload = {
                'session': params['session'],
                'text': params.get('text', ''),
                'mode': params.get('mode', 'send'),
                'attachments': params.get('attachments', []),
            }
            extras = {
                'staged_uploads': staged_uploads,
                'require_globally_idle': require_globally_idle,
            }
        elif op == 'create':
            v2_op = 'sessions.create'
            payload = {'workspace': params.get('workspace', '')}
            for key in ('profile', 'effort', 'persona'):
                if params.get(key) is not None:
                    payload[key] = params[key]
            extras = None
        else:
            raise PortalError(403, '此操作未开放')
        try:
            return await self.bridge.bridge_runtime.call(
                v2_op,
                payload,
                idempotency_key=submission_id,
                fingerprint_override=fp,
                extras=extras,
            )
        except AttachmentError as exc:
            raise PortalError(400, f'附件校验失败：{exc}') from None
        except NovaError as exc:
            if (exc.details or {}).get('attachment_error'):
                raise PortalError(400, f'附件校验失败：{exc.message}') from None
            msg = exc.message.strip()
            if exc.code == SESSION_DELETED or msg.startswith('session_deleted:'):
                if msg.startswith('session_deleted:'):
                    msg = msg.split(':', 1)[1].strip() or '会话已删除'
                raise PortalError(409, msg or '会话已删除') from None
            if exc.code in (SESSION_GLOBAL_BUSY, SESSION_COMPACTING) or (
                msg and ('另一会话' in msg or '整理上下文' in msg or '已删除' in msg)
            ):
                raise PortalError(409, msg) from None
            raise PortalError(409, '桌面拒绝操作：会话忙或参数无效') from None
        except (ValueError, RuntimeError) as exc:
            msg = str(exc).strip()
            if msg.startswith('session_deleted:'):
                msg = msg.split(':', 1)[1].strip() or '会话已删除'
            if msg and ('另一会话' in msg or '整理上下文' in msg or '已删除' in msg):
                raise PortalError(409, msg) from None
            raise PortalError(409, '桌面拒绝操作：会话忙或参数无效') from None

    async def _answer_pending_question(self, sid: str, ctrl, body: dict, owner: str) -> dict:
        request_id = body.get('request_id')
        if not isinstance(request_id, str) or not REQUEST.fullmatch(request_id):
            raise PortalError(400, '缺少有效请求标识')
        if body.get('upload_ids') not in (None, []):
            raise PortalError(400, '回答提问时暂不支持附带文件，请先回复问题')
        text = body.get('text')
        if not isinstance(text, str) or not text.strip() or len(text) > 64000:
            raise PortalError(400, '请输入非空回复内容')
        now = time.monotonic()
        self._answer_receipts = {k: v for k, v in self._answer_receipts.items() if now - v[0] < 1800}
        key = (owner, sid, request_id)
        prev = self._answer_receipts.get(key)
        if prev is not None:
            if prev[1] != text:
                raise PortalError(409, 'request_id 已被用于不同内容')
            return prev[2]
        active_run = getattr(ctrl, 'active', None) or self.bridge.store.latest_run_id(sid)
        q_delegation_id, pending_q = self._pending_question(ctrl)
        if pending_q is None:
            raise PortalError(409, '提问已关闭或会话状态已变化，请刷新重试')
        try:
            ans_sub_id = self._submission_id(owner, 'answer', request_id)
            if q_delegation_id is not None:
                legacy_req = {
                    'op': 'subagent_answer',
                    'session': sid,
                    'delegation_id': q_delegation_id,
                    'question_id': pending_q['envelope_id'],
                    'text': text.strip(),
                    'dedup_key': f'portal:{request_id}',
                }
                await self.bridge.bridge_runtime.call(
                    'sessions.subagent_answer',
                    {k: v for k, v in legacy_req.items() if k != 'op'},
                    idempotency_key=ans_sub_id,
                    fingerprint_override=legacy_receipt_fingerprint(legacy_req),
                )
            else:
                legacy_req = {
                    'op': 'answer',
                    'session': sid,
                    'id': pending_q['id'],
                    'text': text.strip(),
                }
                await self.bridge.bridge_runtime.call(
                    'sessions.answer',
                    {k: v for k, v in legacy_req.items() if k != 'op'},
                    idempotency_key=ans_sub_id,
                    fingerprint_override=legacy_receipt_fingerprint(legacy_req),
                )
        except (NovaError, ValueError, RuntimeError):
            raise PortalError(409, '提问已关闭或会话状态已变化，请刷新重试') from None
        rt = self.runtime(sid, fallback_run_id=active_run)
        if rt.get('status') == 'idle' and self.bridge.busy(sid):
            rt['status'] = 'running'
            rt['phase'] = 'running'
        if len(self._answer_receipts) >= 512:
            self._answer_receipts.pop(next(iter(self._answer_receipts)))
        self._answer_receipts[key] = (now, text, rt)
        return rt

    async def _send_run(self, sid: str, body: dict, owner: str) -> dict:
        ctrl = self.bridge.controllers.get(sid)
        _, pending_q = self._pending_question(ctrl)
        if self.bridge.busy(sid) and pending_q is not None:
            return await self._answer_pending_question(sid, ctrl, body, owner)

        text = body.get('text', '')
        mode = body.get('mode', 'send')
        if mode not in ('send', 'queue', 'steer'):
            raise PortalError(400, '发送模式无效')
        upload_ids = body.get('upload_ids')
        if upload_ids is None:
            upload_ids = []
        if not isinstance(text, str) or len(text) > 64000:
            raise PortalError(400, '消息文本无效或过长')
        if not isinstance(upload_ids, list) or len(upload_ids) > 8 or any(not isinstance(x, str) or not x for x in upload_ids) or len(set(upload_ids)) != len(upload_ids):
            raise PortalError(400, '附件列表无效')
        if not text.strip() and not upload_ids:
            raise PortalError(400, '只接受非空文本消息或附件')

        request_id = body.get('request_id')
        if not isinstance(request_id, str) or not REQUEST.fullmatch(request_id):
            raise PortalError(400, '缺少有效请求标识')

        # Check durable receipt BEFORE touching staged uploads or global-busy gates so
        # retries after TTL expiry or desktop restart succeed idempotently.
        now = time.monotonic()
        self._send_uploads = {k: v for k, v in self._send_uploads.items() if now - v[0] < 3600}
        upload_key = (owner, sid, request_id)
        cached_send = self._send_uploads.get(upload_key)
        submission_id = self._submission_id(owner, 'send', request_id)
        existing_receipt = self.bridge.store.db.execute(
            'SELECT fingerprint, result_json FROM desktop_receipts WHERE id=?',
            (submission_id,),
        ).fetchone()
        if existing_receipt is None:
            ans_sub_id = self._submission_id(owner, 'answer', request_id)
            ans_receipt = self.bridge.store.db.execute(
                'SELECT result_json FROM desktop_receipts WHERE id=?',
                (ans_sub_id,),
            ).fetchone()
            if ans_receipt is not None:
                saved_ans = json.loads(ans_receipt['result_json'])
                if (
                    saved_ans.get('session') != sid
                    or bool(upload_ids)
                    or saved_ans.get('text') != text.strip()
                ):
                    raise PortalError(409, 'request_id 已被用于不同内容')
                rt = self.runtime(sid)
                if rt.get('status') == 'idle' and self.bridge.busy(sid):
                    rt['status'] = 'running'
                    rt['phase'] = 'running'
                return rt
        receipt_scope = {'upload_ids': list(upload_ids)}
        if existing_receipt is not None:
            if cached_send is not None:
                if cached_send[1] != text or cached_send[2] != tuple(upload_ids):
                    raise PortalError(409, 'request_id 已被用于不同内容')
            else:
                expected_body = {
                    'op': 'send',
                    'session': sid,
                    'text': text,
                    'attachments': [],
                    '_receipt_scope': receipt_scope,
                    **({'mode': mode} if mode != 'send' else {}),
                }
                expected_fp = hashlib.sha256(
                    json.dumps(expected_body, sort_keys=True, ensure_ascii=False).encode()
                ).hexdigest()
                if existing_receipt['fingerprint'] != expected_fp:
                    raise PortalError(409, 'request_id 已被用于不同内容')
            saved_res = json.loads(existing_receipt['result_json'])
            input_id = saved_res.get('input_id')
            run_id = None
            if isinstance(input_id, str) and input_id:
                inp_row = self.bridge.store.db.execute(
                    'SELECT run_id FROM inputs WHERE session_id=? AND id=?', (sid, input_id)
                ).fetchone()
                if inp_row and inp_row['run_id']:
                    run_id = inp_row['run_id']
            rt = self.runtime(sid, fallback_run_id=run_id or input_id)
            if run_id and not rt.get('run_id'):
                rt['run_id'] = run_id
            if request_id and not rt.get('operation'):
                rt['operation'] = request_id
            return rt

        # Reject early before importing any attachments when this or another session is active.
        if mode == 'send' and self.bridge.busy(sid):
            raise PortalError(409, '当前会话正在运行，请等待任务结束后再发送')
        if hasattr(self.bridge, '_other_active_session') and self.bridge._other_active_session(sid) is not None:
            raise PortalError(409, '桌面端另一会话正在执行任务，请等待其结束后再发送')

        staged_blobs = None
        if upload_ids:
            try:
                staged_blobs = await self.uploads.read_staged(owner, upload_ids)
            except TransferError as exc:
                raise PortalError(exc.status, str(exc), payload=exc.payload) from None

        prev_run_id = self.bridge.store.latest_run_id(sid)
        result = await self.write(
            'send',
            body,
            owner,
            session=sid,
            text=text,
            attachments=[],
            staged_uploads=staged_blobs,
            require_globally_idle=True,
            receipt_scope=receipt_scope,
            **({'mode': mode} if mode != 'send' else {}),
        )
        if upload_ids:
            self.uploads.consume(owner, upload_ids)
        if upload_ids and upload_key not in self._send_uploads:
            if len(self._send_uploads) >= 512:
                self._send_uploads.pop(next(iter(self._send_uploads)))
            self._send_uploads[upload_key] = (
                now, text, tuple(upload_ids), list(result.get('attachments') or ()),
            )

        # Yield once (then briefly poll) for controller task to claim the input and create
        # the run row so the cloud UI receives a real non-null run_id on a session's first run.
        run_id = None
        for attempt in range(25):
            ctrl = self.bridge.controllers.get(sid)
            active = getattr(ctrl, 'active', None) if ctrl else None
            if active and active != prev_run_id:
                run_id = active
                break
            latest = self.bridge.store.latest_run_id(sid)
            if latest and latest != prev_run_id:
                run_id = latest
                break
            if not self.bridge.busy(sid):
                break
            await asyncio.sleep(0 if attempt == 0 else 0.01)

        if run_id:
            if len(self._operations) >= 1024:
                self._operations.pop(next(iter(self._operations)))
            self._operations[run_id] = request_id
        rt = self.runtime(sid, fallback_run_id=run_id or result.get('input_id'))
        if run_id and not rt.get('run_id'):
            rt['run_id'] = run_id
        if request_id and not rt.get('operation'):
            rt['operation'] = request_id
        return rt

    async def dispatch(
        self,
        method: str,
        path: str,
        *,
        headers: dict | None = None,
        body: bytes = b'',
        body_stream=None,
        owner: str = '',
    ) -> PortalResponse:
        headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
        url = urlsplit(path)
        if url.scheme or url.netloc or url.fragment or len(url.query) > 256:
            raise PortalError(403, '此操作未开放')
        clean_path = url.path

        # 1. File uploads (streaming multipart and resumable chunked uploads).
        if clean_path == '/api/upload' and method == 'POST':
            if url.query:
                raise PortalError(400, '不接受查询参数')
            stream = body_stream
            if stream is None:
                async def _single():
                    if body:
                        yield body
                stream = _single()
            try:
                res = await self.uploads.handle_multipart(owner, headers.get('content-type', ''), stream)
            except TransferError as exc:
                raise PortalError(exc.status, str(exc), payload=exc.payload) from None
            return PortalResponse.json(res)

        if clean_path.startswith('/api/upload/chunked/'):
            tail = clean_path.removeprefix('/api/upload/chunked')
            json_body = None
            raw_bytes = body
            if method == 'PUT':
                if body_stream is not None:
                    chunks = bytearray()
                    async for chunk in body_stream:
                        chunks.extend(chunk)
                        if len(chunks) > 1024 * 1024 + 1:
                            raise PortalError(400, '分片大小无效')
                    raw_bytes = bytes(chunks)
            elif method == 'POST' and tail == '/init':
                if body_stream is not None:
                    chunks = bytearray()
                    async for chunk in body_stream:
                        chunks.extend(chunk)
                        if len(chunks) > 16384:
                            raise PortalError(413, '请求过大')
                    raw_bytes = bytes(chunks)
                try:
                    json_body = json.loads(raw_bytes) if raw_bytes else {}
                except (UnicodeError, ValueError):
                    raise PortalError(400, '无效请求') from None
            try:
                status, res = await self.uploads.handle_chunked(method, tail, url.query, owner, raw_bytes, json_body)
            except TransferError as exc:
                raise PortalError(exc.status, str(exc), payload=exc.payload) from None
            if status == 204:
                return PortalResponse(status=204, headers={}, body=b'')
            return PortalResponse.json(res, status=status)

        # 2. Deliverable downloads and image thumbnails/previews.
        art_match = ARTIFACT.fullmatch(clean_path)
        if art_match and method in ('GET', 'HEAD'):
            if url.query:
                raise PortalError(400, '不接受查询参数')
            sid, token, variant = art_match.groups()
            self.session(sid)
            try:
                status, resp_headers, resp_body, resp_stream = await self.artifacts.prepare_download(
                    method, sid, token, owner, variant=variant,
                )
            except TransferError as exc:
                raise PortalError(exc.status, str(exc), payload=exc.payload) from None
            return PortalResponse(status=status, headers=resp_headers, body=resp_body, stream=resp_stream)

        # 3. Parse JSON body for remaining Chat API endpoints.
        if body_stream is not None:
            buf = bytearray()
            async for chunk in body_stream:
                buf.extend(chunk)
                if len(buf) > 512 * 1024:
                    raise PortalError(413, '请求过大')
            raw_json = bytes(buf)
        else:
            if len(body) > 512 * 1024:
                raise PortalError(413, '请求过大')
            raw_json = body
        try:
            data = json.loads(raw_json) if raw_json else {}
        except (UnicodeError, ValueError):
            raise PortalError(400, '无效请求') from None
        if not isinstance(data, dict):
            raise PortalError(400, '无效请求')

        # 4. Collection & catalog routes.
        if clean_path == '/api/sessions' and method == 'GET':
            default_llm = self._default_llm_key()
            sessions = self.bridge.store.desktop_sessions()
            sids = [r['id'] for r in sessions]
            runs_by_sid = self._batch_latest_and_completed_runs(sids)
            modes_by_sid = self.bridge.store.batch_approval_modes(sids)
            payload = {
                'items': [
                    self.row(
                        r,
                        default_llm=default_llm,
                        prefetched_runs=runs_by_sid.get(r['id']),
                        approval_mode=modes_by_sid.get(r['id']),
                    )
                    for r in sessions
                ],
            }
            encoded = json.dumps(payload, ensure_ascii=False).encode('utf-8')
            etag = 'W/"hub-sessions-' + hashlib.sha256(encoded).hexdigest() + '"'
            if headers.get('if-none-match') == etag:
                return PortalResponse(status=304, headers={'etag': etag, 'cache-control': 'private, no-cache'}, body=b'')
            return PortalResponse(status=200, headers={'content-type': 'application/json', 'etag': etag}, body=encoded)

        if clean_path == '/api/sessions' and method == 'POST':
            project_id = data.get('project_id')
            workspace = ''
            if project_id is not None:
                if not isinstance(project_id, str) or not HEX64.fullmatch(project_id):
                    raise PortalError(403, '不能远程指定未登记的本机项目')
                project = self._project_catalog().get(project_id)
                if project is None:
                    raise PortalError(409, '所选本机工作区不可用，请刷新列表重试')
                workspace = project['path']
            create_params = {'workspace': workspace} if workspace else {}
            result = await self.write('create', data, owner, **create_params)
            sid = result['session']['id']
            row = self.session_row(sid)
            return PortalResponse.json(row, status=201)

        if clean_path == '/api/projects' and method == 'GET':
            catalog = self._project_catalog()
            return PortalResponse.json({'items': [{'id': k, 'name': v['label']} for k, v in catalog.items()]})

        if clean_path == '/api/llms' and method == 'GET':
            return PortalResponse.json({
                'llms': self._model_catalog(),
                'approval_modes': [dict(m) for m in CHAT_APPROVAL_MODES],
            })

        if clean_path == '/api/session-runtimes' and method == 'GET':
            sessions = self.bridge.store.desktop_sessions()
            sids = [r['id'] for r in sessions]
            runs_by_sid = self._batch_latest_and_completed_runs(sids)
            return PortalResponse.json({
                r['id']: self.runtime(r['id'], prefetched_runs=runs_by_sid.get(r['id']))
                for r in sessions
            })

        # 5. Session-scoped routes.
        match = SESSION.fullmatch(clean_path)
        if not match:
            raise PortalError(403, '此操作未开放')
        sid, action = match.groups()
        info = self.session(sid)

        if action is None:
            if method == 'PATCH':
                title = data.get('title')
                if not isinstance(title, str) or not title.strip() or len(title.strip()) > 120:
                    raise PortalError(400, '会话名称需为 1–120 个字符')
                try:
                    await self.bridge.bridge_runtime.call('sessions.rename', {'session': sid, 'title': title.strip()})
                except (NovaError, ValueError) as exc:
                    msg = (exc.message if isinstance(exc, NovaError) else str(exc)).strip()
                    if (isinstance(exc, NovaError) and exc.code == SESSION_DELETED) or msg.startswith('session_deleted:') or '已删除' in msg:
                        raise PortalError(404, '会话不存在') from None
                    if (isinstance(exc, NovaError) and exc.code == SESSION_COMPACTING) or '整理上下文' in msg:
                        raise PortalError(409, msg) from None
                    raise PortalError(400, msg) from None
                return PortalResponse.json(self.session_row(sid))
            if method == 'DELETE':
                if self.bridge.busy(sid):
                    raise PortalError(409, '会话正在运行，请等待任务结束后再删除')
                try:
                    await self.bridge.bridge_runtime.call('sessions.delete', {'session': sid})
                except (NovaError, ValueError) as exc:
                    msg = (exc.message if isinstance(exc, NovaError) else str(exc)).strip()
                    raise PortalError(409, msg) from None
                return PortalResponse.json({'deleted': True})
            raise PortalError(403, '此操作未开放')

        if method == 'PUT' and action == 'model':
            key = data.get('llm_key')
            if not isinstance(key, str) or not key or len(key) > 256:
                raise PortalError(400, '无效模型标识')
            try:
                settings_cfg = self.bridge.model_settings()
            except Exception:
                settings_cfg = {}
            catalog = self._model_catalog(settings_cfg)
            if key not in {row['key'] for row in catalog}:
                raise PortalError(409, '所选模型当前不可用，请刷新模型列表')
            if self.bridge.busy(sid):
                raise PortalError(409, '请等待当前任务结束后再切换模型')
            # Preserve existing session reasoning_effort if supported by the target model.
            preserved_effort = None
            raw_saved = info.get('main_model_json')
            if isinstance(raw_saved, str) and raw_saved:
                with contextlib.suppress(ValueError, TypeError):
                    saved_obj = json.loads(raw_saved)
                    existing_effort = (saved_obj.get('spec') or {}).get('reasoning_effort') if isinstance(saved_obj, dict) else None
                    if isinstance(existing_effort, str) and existing_effort:
                        target_opt = next((m for m in settings_cfg.get('models', ()) if m.get('id') == key), None)
                        efforts = target_opt.get('efforts') if isinstance(target_opt, dict) else None
                        if isinstance(efforts, list) and existing_effort in efforts:
                            preserved_effort = existing_effort
            try:
                req = {'session': sid, 'profile': key}
                if preserved_effort is not None:
                    req['effort'] = preserved_effort
                await self.bridge.bridge_runtime.call('sessions.select_model', req)
            except (NovaError, ValueError) as exc:
                msg = (exc.message if isinstance(exc, NovaError) else str(exc)).strip()
                if (isinstance(exc, NovaError) and exc.code == SESSION_DELETED) or msg.startswith('session_deleted:') or '已删除' in msg:
                    raise PortalError(404, '会话不存在') from None
                raise PortalError(409, msg) from None
            return PortalResponse.json(self.session_row(sid))

        if method == 'PUT' and action == 'approval-mode':
            mode = data.get('mode')
            if not isinstance(mode, str) or mode not in VALID_APPROVAL_MODES:
                raise PortalError(400, '无效权限模式（支持 trusted / smart / auto）')
            if self.bridge.busy(sid):
                raise PortalError(409, '请等待当前任务结束后再切换权限模式')
            try:
                await self.bridge.bridge_runtime.call(
                    'sessions.select_approval_mode',
                    {
                        'session': sid,
                        'mode': mode,
                        'origin': 'remote',
                    },
                )
            except (NovaError, ValueError) as exc:
                msg = (exc.message if isinstance(exc, NovaError) else str(exc)).strip()
                if (isinstance(exc, NovaError) and exc.code == SESSION_DELETED) or msg.startswith('session_deleted:') or '已删除' in msg:
                    raise PortalError(404, '会话不存在') from None
                raise PortalError(409, msg) from None
            return PortalResponse.json(self.session_row(sid))

        if method == 'POST' and action == 'approve':
            approval_id = data.get('id')
            decision = data.get('decision')
            if not isinstance(approval_id, str) or not 1 <= len(approval_id) <= 128:
                raise PortalError(400, '缺少有效审批编号')
            if decision not in ('once', 'session', 'deny'):
                raise PortalError(400, '无效审批决定（支持 once / session / deny）')
            entries = self._pending_approval_entries(sid)
            matched = next((e for e in entries if e['approval'].get('id') == approval_id), None)
            if matched is None:
                raise PortalError(409, '该审批请求已失效或已完成')
            if decision == 'session' and not matched['approval'].get('session_grant_key'):
                raise PortalError(400, '高危或专项操作仅支持单次授权')
            try:
                await self.bridge.bridge_runtime.call(
                    'sessions.approve',
                    {'session': sid, 'id': approval_id, 'decision': decision},
                )
            except (NovaError, ValueError) as exc:
                msg = (exc.message if isinstance(exc, NovaError) else str(exc)).strip()
                raise PortalError(409, msg) from None
            portal = getattr(self.bridge, 'portal', None)
            if portal is not None and callable(getattr(portal, '_wake_live_session', None)):
                portal._wake_live_session(sid)
            rt = self.runtime(sid)
            return PortalResponse.json({
                'accepted': True,
                'runtime': rt,
                'pending_approvals': rt.get('pending_approvals', []),
            })

        if method == 'GET' and action == 'messages':
            payload, has_artifacts = self.history(sid, parse_qs(url.query), owner=owner)
            encoded = json.dumps(payload, ensure_ascii=False).encode('utf-8')
            resp_headers = {'content-type': 'application/json'}
            if not has_artifacts:
                etag = 'W/"hub-history-' + hashlib.sha256(encoded).hexdigest() + '"'
                if headers.get('if-none-match') == etag:
                    return PortalResponse(status=304, headers={'etag': etag, 'cache-control': 'private, no-cache'}, body=b'')
                resp_headers['etag'] = etag
            return PortalResponse(status=200, headers=resp_headers, body=encoded)

        if method == 'GET' and action == 'progress':
            return PortalResponse.json(self.progress(sid, owner=owner))

        if method == 'GET' and action == 'runtime':
            return PortalResponse.json(self.runtime(sid))

        if method == 'POST' and action == 'runs':
            return PortalResponse.json(await self._send_run(sid, data, owner))

        if method == 'POST' and action == 'abort':
            if self.bridge.busy(sid):
                try:
                    await self.bridge.bridge_runtime.call('sessions.stop', {'session': sid})
                except (NovaError, ValueError):
                    if self.bridge.busy(sid):
                        raise PortalError(409, '桌面任务尚未就绪，暂无法停止') from None
            return PortalResponse.json(self.runtime(sid))

        raise PortalError(403, '此操作未开放')

    async def request(self, method, path, body, owner, *, headers=None):
        """JSON convenience wrapper retained for direct callers and unit tests."""
        raw = json.dumps(body, ensure_ascii=False).encode('utf-8') if body else b''
        resp = await self.dispatch(method, path, headers=headers, body=raw, owner=owner)
        if resp.status == 204 or not resp.body:
            return {}
        return json.loads(resp.body)

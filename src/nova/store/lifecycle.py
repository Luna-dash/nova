"""Storage lifecycle governance: tiering, protection guards, hard purge, cold bundles, and GC.

Pure ``nova.store`` module with zero imports from host/adapter layers. All SQLite
mutations run in short synchronous transactions on the Store owner thread; never
span an await or pass ``Store`` into worker threads.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import time

from nova.model.schema import RETENTION_DEFAULTS, normalize_retention_config
from nova.store import archive
from nova.store.capabilities import store_capabilities
from nova.store.cold_archive import (
    ManagedColdArchiveRefs as ManagedColdArchiveRefs,
    write_cold_bundle,
    restore_cold_session as restore_cold_session,
    scan_managed_cold_archives as scan_managed_cold_archives,
)
from nova.store.records import now
from nova.store.runs import UNRESOLVED_UNKNOWN_CALL_SQL
from nova.store.session_rows import (
    _collect_delegation_ids,
    _collect_run_ids,
    _collect_step_ids,
    _placeholders,
    _table_columns,
    _table_exists,
)
from nova.usage import _step_profile, normalize_usage

_ACTIVE_RUN_STATUSES = ('running', 'waiting_user', 'waiting_approval', 'stopping', 'queued')
_HEX64_RE = re.compile(r'^[0-9a-f]{64}$')
_HEX32_RE = re.compile(r'^[0-9a-f]{32}$')
_BLOB_DIGEST_IN_TEXT_RE = re.compile(r'"_nova_blob"\s*:\s*"([0-9a-f]{64})"')
_PURGE_BATCH_SIZE = 25
_SKELETON_BATCH_SIZE = 20
_WATERMARK_RECLAIM_BATCH_PAGES = 4096
_WATERMARK_RECLAIM_MAX_ROUNDS = 64
_WAL_TRUNCATE_BUSY_TIMEOUT_MS = 150


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso(value: str | None) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith(('Z', 'z')):
        raw = raw[:-1] + '+00:00'
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _is_link(path: Path) -> bool:
    try:
        st = path.lstat()
    except OSError:
        return False
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, 'st_file_attributes', 0) & 0x400)


def _dir_size(path: Path) -> tuple[int, int]:
    """Return (file_count, total_bytes) for regular files under path without following links."""
    if not path.is_dir() or _is_link(path):
        return 0, 0
    count = 0
    total = 0
    for root_dir, dirs, files in os.walk(path, followlinks=False):
        base = Path(root_dir)
        dirs[:] = [d for d in dirs if not _is_link(base / d)]
        for name in files:
            fp = base / name
            try:
                st = fp.lstat()
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                count += 1
                total += st.st_size
    return count, total


def _resolve_roots(store, *, data_dir=None, temp_dir=None) -> tuple[Path, Path]:
    state_dir = store.path.parent.resolve()
    if data_dir is not None:
        resolved_data = Path(data_dir).resolve()
    elif state_dir.name == 'state':
        resolved_data = state_dir.parent
    else:
        resolved_data = state_dir.with_name(state_dir.name + '-data')
    resolved_temp = Path(temp_dir).resolve() if temp_dir is not None else resolved_data
    return resolved_data, resolved_temp


def expand_session_tree(db, root_session_ids) -> list[str]:
    """Expand root session IDs to include every delegated child session recursively."""
    roots = [sid for sid in dict.fromkeys(root_session_ids) if isinstance(sid, str) and sid]
    if not roots:
        return []
    if not _table_exists(db, 'delegations'):
        return roots
    ph = _placeholders(roots)
    rows = db.execute(f"""
        WITH RECURSIVE tree(sid) AS (
            SELECT id FROM sessions WHERE id IN ({ph})
            UNION
            SELECT d.child_session_id
            FROM delegations d
            JOIN runs r ON r.id = d.origin_run_id
            JOIN tree t ON t.sid = r.session_id
        )
        SELECT sid FROM tree
    """, tuple(roots)).fetchall()
    return [r[0] for r in rows]


def _root_session_ids(db, *, include_deleted: bool = True, caps=None) -> list[str]:
    where = []
    has_soft_delete = caps.soft_delete if caps is not None else ('deleted_at' in _table_columns(db, 'sessions'))
    has_delegations = caps.delegations if caps is not None else _table_exists(db, 'delegations')
    if not include_deleted and has_soft_delete:
        where.append('s.deleted_at IS NULL')
    if has_delegations:
        where.append('NOT EXISTS (SELECT 1 FROM delegations d WHERE d.child_session_id=s.id)')
    sql = 'SELECT s.id FROM sessions s'
    if where:
        sql += ' WHERE ' + ' AND '.join(where)
    return [r[0] for r in db.execute(sql).fetchall()]


def _session_last_activity(db, session_id: str) -> str:
    row = db.execute(
        "SELECT COALESCE((SELECT MAX(created_at) FROM events WHERE session_id=?), "
        "(SELECT created_at FROM sessions WHERE id=?))",
        (session_id, session_id),
    ).fetchone()
    return row[0] if row and row[0] else ''


def _tree_last_activity(db, tree_ids: list[str]) -> str:
    if not tree_ids:
        return ''
    ph = _placeholders(tree_ids)
    ev = db.execute(f'SELECT MAX(created_at) FROM events WHERE session_id IN ({ph})', tuple(tree_ids)).fetchone()
    if ev and ev[0]:
        return ev[0]
    cr = db.execute(f'SELECT MAX(created_at) FROM sessions WHERE id IN ({ph})', tuple(tree_ids)).fetchone()
    return cr[0] if cr and cr[0] else ''


def estimate_session_tree_bytes(db, session_ids: list[str]) -> int:
    """Estimate inline SQLite payload + referenced L4 raw bytes for a session tree."""
    if not session_ids:
        return 0
    ph = _placeholders(session_ids)
    total = 0
    total += int(db.execute(
        f'SELECT COALESCE(SUM(length(CAST(content_json AS BLOB))),0) FROM messages WHERE session_id IN ({ph})',
        tuple(session_ids),
    ).fetchone()[0])
    total += int(db.execute(
        f'SELECT COALESCE(SUM(length(CAST(payload_json AS BLOB))),0) FROM events WHERE session_id IN ({ph})',
        tuple(session_ids),
    ).fetchone()[0])
    run_ids = _collect_run_ids(db, session_ids)
    if run_ids:
        rph = _placeholders(run_ids)
        for row in db.execute(
            f'SELECT request_json, COALESCE(length(CAST(usage_json AS BLOB)), 0) FROM steps WHERE run_id IN ({rph})',
            tuple(run_ids),
        ):
            text = row[0] or ''
            total += int(row[1] or 0)
            ref = None
            if archive.MARKER in text:
                try:
                    ref = archive.reference(text)
                except ValueError:
                    ref = None
            if ref is not None:
                total += int(ref[archive.MARKER].get('bytes', 0))
            elif archive.SKELETON_MARKER in text:
                total += len(text.encode('utf-8'))
            else:
                total += len(text.encode('utf-8'))
        total += int(db.execute(
            f'SELECT COALESCE(SUM(length(CAST(c.args_json AS BLOB)) + COALESCE(length(CAST(c.result_json AS BLOB)),0)),0) '
            f'FROM calls c JOIN steps st ON st.id=c.step_id WHERE st.run_id IN ({rph})',
            tuple(run_ids),
        ).fetchone()[0])
    if _table_exists(db, 'code_outputs'):
        for row in db.execute(
            f'SELECT streams_json FROM code_outputs WHERE session_id IN ({ph})',
            tuple(session_ids),
        ):
            text = row[0] or ''
            if archive.MARKER in text:
                try:
                    ref = archive.reference(text)
                except ValueError:
                    ref = None
                if ref is not None:
                    total += int(ref[archive.MARKER].get('bytes', 0))
                    continue
            total += len(text.encode('utf-8'))
    return total


def _workbench_protected_sessions(store) -> set[str]:
    """Read-only probe of sibling workbench.sqlite so linked NOVA sessions are never auto-pruned."""
    wb_path = store.path.parent / 'workbench.sqlite'
    if not wb_path.is_file():
        return set()
    protected = set()
    try:
        uri = wb_path.resolve().as_uri() + '?mode=ro'
        conn = sqlite3.connect(uri, uri=True, timeout=1.0)
        try:
            conn.execute('PRAGMA query_only=ON')
            if _table_exists(conn, 'rooms'):
                for row in conn.execute('SELECT native_session FROM rooms WHERE native_session IS NOT NULL'):
                    if row[0]:
                        protected.add(row[0])
            if _table_exists(conn, 'tasks'):
                for row in conn.execute('SELECT session FROM tasks WHERE session IS NOT NULL'):
                    if row[0]:
                        protected.add(row[0])
        finally:
            conn.close()
    except sqlite3.Error:
        pass
    return protected


def _unit_has_active_work(db, tree_ids: list[str]) -> bool:
    if not tree_ids:
        return False
    ph = _placeholders(tree_ids)
    aph = _placeholders(_ACTIVE_RUN_STATUSES)
    if db.execute(
        f'SELECT 1 FROM runs WHERE session_id IN ({ph}) AND status IN ({aph}) LIMIT 1',
        (*tree_ids, *_ACTIVE_RUN_STATUSES),
    ).fetchone() is not None:
        return True
    if db.execute(
        f"SELECT 1 FROM inputs WHERE session_id IN ({ph}) AND state='queued' LIMIT 1",
        tuple(tree_ids),
    ).fetchone() is not None:
        return True
    return False


def _unit_has_surviving_branches(db, tree_ids: list[str]) -> bool:
    if not tree_ids or not _table_exists(db, 'session_branches'):
        return False
    ph = _placeholders(tree_ids)
    row = db.execute(
        f"""SELECT 1 FROM session_branches sb
            JOIN sessions child ON child.id = sb.session_id
            WHERE sb.parent_id IN ({ph})
              AND sb.session_id NOT IN ({ph})
            LIMIT 1""",
        (*tree_ids, *tree_ids),
    ).fetchone()
    return row is not None


def _unit_has_unresolved_review(db, tree_ids: list[str]) -> bool:
    if not tree_ids:
        return False
    ph = _placeholders(tree_ids)
    row = db.execute(f"""
        SELECT 1 FROM runs r
        WHERE r.session_id IN ({ph})
          AND r.id IN (
              SELECT id FROM runs WHERE status='needs_review'
              UNION
              SELECT st.run_id FROM calls c JOIN steps st ON st.id=c.step_id
              WHERE {UNRESOLVED_UNKNOWN_CALL_SQL}
          )
          AND NOT EXISTS (SELECT 1 FROM events e WHERE e.run_id=r.id AND e.kind='review_resolved')
        LIMIT 1
    """, tuple(tree_ids)).fetchone()
    return row is not None


def protected_root_sessions(store, *, include_workbench: bool = True) -> dict[str, set[str]]:
    """Classify root sessions shielded by the 6 deterministic retention guardrails."""
    db = store.db
    reasons: dict[str, set[str]] = {
        'active': set(),
        'needs_review': set(),
        'pinned_or_retained': set(),
        'branch_parent': set(),
        'project_or_automation': set(),
        'workbench': set(),
    }
    caps = store_capabilities(store)
    has_pinned = caps.pinned_sessions
    has_wk = caps.workspace_kind
    roots = _root_session_ids(db, include_deleted=False, caps=caps)
    wb_set = _workbench_protected_sessions(store) if include_workbench else set()
    auto_tasks = set()
    auto_active = set()
    if caps.automation_tasks:
        auto_tasks = {r[0] for r in db.execute('SELECT session FROM automation_tasks')}
    if caps.automation_instances:
        aph = _placeholders(_ACTIVE_RUN_STATUSES)
        auto_active = {
            r[0] for r in db.execute(
                f'SELECT DISTINCT session FROM automation_instances WHERE status IN ({aph})',
                _ACTIVE_RUN_STATUSES,
            )
        }
    project_sessions = set()
    if caps.projects:
        if caps.has_column('projects', 'status'):
            project_sessions = {
                r[0] for r in db.execute(
                    "SELECT sp.session_id FROM session_projects sp "
                    "JOIN projects p ON p.id=sp.project_id "
                    "WHERE p.status NOT IN ('completed','archived','cancelled')"
                )
            }
        else:
            project_sessions = {r[0] for r in db.execute('SELECT session_id FROM session_projects')}

    wk_expr = 'workspace_kind' if has_wk else "'directory' AS workspace_kind"
    pin_expr = 'pinned_at' if has_pinned else 'NULL AS pinned_at'
    for root_sid in roots:
        tree = expand_session_tree(db, [root_sid])
        tree_set = set(tree)
        if _unit_has_active_work(db, tree):
            reasons['active'].add(root_sid)
        if _unit_has_unresolved_review(db, tree):
            reasons['needs_review'].add(root_sid)
        if _unit_has_surviving_branches(db, tree):
            reasons['branch_parent'].add(root_sid)
        srow = db.execute(f'SELECT {wk_expr}, {pin_expr} FROM sessions WHERE id=?', (root_sid,)).fetchone()
        if srow is not None and (srow['workspace_kind'] == 'retained' or srow['pinned_at'] is not None):
            reasons['pinned_or_retained'].add(root_sid)
        if tree_set & (auto_tasks | auto_active | project_sessions):
            reasons['project_or_automation'].add(root_sid)
        if wb_set and (tree_set & wb_set):
            reasons['workbench'].add(root_sid)
    return reasons


def _rollup_usage_for_steps(db, store, step_rows) -> list[dict]:
    """Aggregate usage for steps being purged into daily usage_rollups buckets.

    Returns the exact list of aggregated buckets so cold-archive restoration can
    debit them back idempotently.
    """
    if not step_rows or not _table_exists(db, 'usage_rollups'):
        return []
    buckets: dict[tuple[str, str, str], dict] = {}
    for row in step_rows:
        day_raw = row['step_date'] or row['run_created_at'] or ''
        day_utc = day_raw[:10] if len(day_raw) >= 10 and day_raw[4:5] == '-' else now()[:10]
        workspace = row['workspace'] or ''
        profile_id = _step_profile(row['request_json'], default_profile_id='', archive_shim=store) or ''
        key = (day_utc, workspace, profile_id)
        acc = buckets.get(key)
        if acc is None:
            acc = {
                'day_utc': day_utc,
                'workspace': workspace,
                'profile_id': profile_id,
                'steps': 0,
                'reported_steps': 0,
                'input_reported_steps': 0,
                'output_reported_steps': 0,
                'total_reported_steps': 0,
                'cache_reported_steps': 0,
                'prompt_tokens': 0,
                'completion_tokens': 0,
                'total_tokens': 0,
                'cached_tokens': 0,
                'cache_creation_tokens': 0,
                'cache_input_tokens': 0,
            }
            buckets[key] = acc
        acc['steps'] += 1
        usage = normalize_usage(row['usage_json'])
        if 'total_tokens' not in usage and 'prompt_tokens' in usage and 'completion_tokens' in usage:
            usage['total_tokens'] = usage['prompt_tokens'] + usage['completion_tokens']
        if usage:
            acc['reported_steps'] += 1
            acc['input_reported_steps'] += int('prompt_tokens' in usage)
            acc['output_reported_steps'] += int('completion_tokens' in usage)
            acc['total_reported_steps'] += int('total_tokens' in usage)
            acc['cache_reported_steps'] += int(usage.get('cache_reported_steps') or 0)
            for k in (
                'prompt_tokens', 'completion_tokens', 'total_tokens',
                'cached_tokens', 'cache_creation_tokens', 'cache_input_tokens',
            ):
                acc[k] += int(usage.get(k) or 0)

    result = []
    for acc in buckets.values():
        db.execute("""
            INSERT INTO usage_rollups (
                day_utc, workspace, profile_id, steps, reported_steps,
                input_reported_steps, output_reported_steps, total_reported_steps, cache_reported_steps,
                prompt_tokens, completion_tokens, total_tokens,
                cached_tokens, cache_creation_tokens, cache_input_tokens
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(day_utc, workspace, profile_id) DO UPDATE SET
                steps = steps + excluded.steps,
                reported_steps = reported_steps + excluded.reported_steps,
                input_reported_steps = input_reported_steps + excluded.input_reported_steps,
                output_reported_steps = output_reported_steps + excluded.output_reported_steps,
                total_reported_steps = total_reported_steps + excluded.total_reported_steps,
                cache_reported_steps = cache_reported_steps + excluded.cache_reported_steps,
                prompt_tokens = prompt_tokens + excluded.prompt_tokens,
                completion_tokens = completion_tokens + excluded.completion_tokens,
                total_tokens = total_tokens + excluded.total_tokens,
                cached_tokens = cached_tokens + excluded.cached_tokens,
                cache_creation_tokens = cache_creation_tokens + excluded.cache_creation_tokens,
                cache_input_tokens = cache_input_tokens + excluded.cache_input_tokens
        """, (
            acc['day_utc'], acc['workspace'], acc['profile_id'], acc['steps'], acc['reported_steps'],
            acc['input_reported_steps'], acc['output_reported_steps'], acc['total_reported_steps'],
            acc['cache_reported_steps'], acc['prompt_tokens'], acc['completion_tokens'], acc['total_tokens'],
            acc['cached_tokens'], acc['cache_creation_tokens'], acc['cache_input_tokens'],
        ))
        result.append(acc)
    return result


def _step_payload_reclaim_bytes(text: str) -> int:
    if not text or archive.SKELETON_MARKER in text:
        return 0
    if archive.MARKER in text:
        try:
            ref = archive.reference(text)
            if ref is not None:
                return max(0, int(ref[archive.MARKER].get('bytes', 0)))
        except ValueError:
            pass
    return len(text.encode('utf-8'))


def skeletonize_sessions(
    store,
    session_ids=None,
    *,
    older_than_days: int | None = 30,
    keep_recent_steps_per_session: int = 1,
    apply: bool = False,
    max_sessions: int = 200,
    skip_protected: bool = True,
) -> dict:
    """Tier down old completed sessions to L2 warm skeletons (keep dialogue, FTS, usage)."""
    caps = store_capabilities(store)
    caps.require_lifecycle_maintenance('records skeletonize')
    db = store.db
    keep_recent = max(0, int(keep_recent_steps_per_session))
    protected_union: set[str] = set()
    protection_map: dict[str, set[str]] = {}
    if skip_protected or session_ids is None:
        protection_map = protected_root_sessions(store)
        for grp in ('active', 'needs_review', 'pinned_or_retained', 'project_or_automation', 'workbench'):
            protected_union |= protection_map.get(grp, set())

    has_skel_col = caps.skeletonized_sessions
    candidates: list[str] = []
    if session_ids is not None:
        for sid in dict.fromkeys(session_ids):
            row = db.execute('SELECT id, deleted_at FROM sessions WHERE id=?', (sid,)).fetchone()
            if row is None or row['deleted_at'] is not None:
                continue
            tree = expand_session_tree(db, [sid])
            if _unit_has_active_work(db, tree):
                raise ValueError(f'Session {sid} has active work')
            if skip_protected and sid in protected_union:
                continue
            candidates.append(sid)
    else:
        if older_than_days is not None and older_than_days < 0:
            raise ValueError('older_than_days must be non-negative')
        cutoff = (_utc_now() - timedelta(days=int(older_than_days or 0))) if older_than_days is not None else None
        scored: list[tuple[datetime, str]] = []
        for root_sid in _root_session_ids(db, include_deleted=False, caps=caps):
            if root_sid in protected_union:
                continue
            if has_skel_col:
                skel_val = db.execute('SELECT skeletonized_at FROM sessions WHERE id=?', (root_sid,)).fetchone()[0]
                if skel_val is not None:
                    continue
            tree = expand_session_tree(db, [root_sid])
            last_iso = _tree_last_activity(db, tree)
            last_dt = _parse_iso(last_iso) or datetime.min.replace(tzinfo=timezone.utc)
            if cutoff is not None and last_dt > cutoff:
                continue
            scored.append((last_dt, root_sid))
        scored.sort(key=lambda item: (item[0], item[1]))
        candidates = [sid for _, sid in scored[:max(1, int(max_sessions))]]

    total_steps = 0
    total_outputs = 0
    total_checkpoints = 0
    estimated_reclaimed = 0
    pruned_at = now()
    processed_roots: list[str] = []
    has_cp_released = caps.file_checkpoint_release
    has_outputs = caps.code_outputs

    for offset in range(0, len(candidates), _SKELETON_BATCH_SIZE):
        batch = candidates[offset:offset + _SKELETON_BATCH_SIZE]
        if apply:
            ctx = store.transaction()
            ctx.__enter__()
        else:
            ctx = None
        try:
            for root_sid in batch:
                tree = expand_session_tree(db, [root_sid])
                if not tree:
                    continue
                session_changed = False
                for sid in tree:
                    run_ids = [r[0] for r in db.execute('SELECT id FROM runs WHERE session_id=?', (sid,)).fetchall()]
                    if run_ids:
                        rph = _placeholders(run_ids)
                        step_rows = db.execute(
                            f"SELECT id, state, request_json FROM steps WHERE run_id IN ({rph}) ORDER BY rowid",
                            tuple(run_ids),
                        ).fetchall()
                        cutoff_idx = max(0, len(step_rows) - keep_recent) if keep_recent > 0 else len(step_rows)
                        for row in step_rows[:cutoff_idx]:
                            if row['state'] == 'request_started':
                                continue
                            text = row['request_json'] or ''
                            if not text or archive.SKELETON_MARKER in text:
                                continue
                            reclaim = _step_payload_reclaim_bytes(text)
                            if reclaim <= 0:
                                continue
                            total_steps += 1
                            estimated_reclaimed += reclaim
                            session_changed = True
                            if apply:
                                stub = archive.make_skeleton_stub(text, request=True, pruned_at=pruned_at, store=store)
                                db.execute('UPDATE steps SET request_json=? WHERE id=?', (stub, row['id']))
                    if has_outputs:
                        out_rows = db.execute(
                            'SELECT id, streams_json FROM code_outputs WHERE session_id=?', (sid,)
                        ).fetchall()
                        for row in out_rows:
                            text = row['streams_json'] or ''
                            if not text or archive.SKELETON_MARKER in text:
                                continue
                            reclaim = _step_payload_reclaim_bytes(text)
                            if reclaim <= 0:
                                continue
                            total_outputs += 1
                            estimated_reclaimed += reclaim
                            session_changed = True
                            if apply:
                                stub = archive.make_skeleton_stub(text, request=False, pruned_at=pruned_at)
                                db.execute('UPDATE code_outputs SET streams_json=? WHERE id=?', (stub, row['id']))
                    if has_cp_released:
                        cp_rows = db.execute(
                            """SELECT id FROM file_checkpoints fc
                               WHERE fc.session_id=? AND fc.released_at IS NULL
                                 AND NOT EXISTS (
                                     SELECT 1 FROM file_restore_plans p
                                     WHERE p.target_id=fc.id AND p.state IN ('preview','applying')
                                 )""",
                            (sid,),
                        ).fetchall()
                        if cp_rows:
                            total_checkpoints += len(cp_rows)
                            session_changed = True
                            if apply:
                                cp_ids = [r[0] for r in cp_rows]
                                cph = _placeholders(cp_ids)
                                db.execute(
                                    f'UPDATE file_checkpoints SET released_at=? WHERE id IN ({cph})',
                                    (pruned_at, *cp_ids),
                                )
                    if apply and has_skel_col:
                        db.execute('UPDATE sessions SET skeletonized_at=? WHERE id=?', (pruned_at, sid))
                if session_changed:
                    processed_roots.append(root_sid)
        except BaseException:
            if ctx is not None:
                ctx.__exit__(*_sys_exc_info())
            raise
        else:
            if ctx is not None:
                ctx.__exit__(None, None, None)

    return {
        'applied': bool(apply),
        'sessions': len(processed_roots),
        'session_ids': processed_roots,
        'steps_skeletonized': total_steps,
        'outputs_skeletonized': total_outputs,
        'checkpoints_released': total_checkpoints,
        'estimated_reclaimed_bytes': estimated_reclaimed,
    }


def _sys_exc_info():
    import sys
    return sys.exc_info()


def prune_file_checkpoints(
    store,
    *,
    max_turns: int = 60,
    retention_days: int = 30,
    apply: bool = False,
) -> dict:
    """Release old file_checkpoint manifests (mark released_at) so GC can free blobs."""
    caps = store_capabilities(store)
    db = store.db
    if not caps.file_checkpoint_release:
        return {'applied': bool(apply), 'released_checkpoints': 0}

    has_pinned = caps.pinned_sessions
    active_sessions = {
        r[0] for r in db.execute(
            f'SELECT DISTINCT session_id FROM runs WHERE status IN ({_placeholders(_ACTIVE_RUN_STATUSES)})',
            _ACTIVE_RUN_STATUSES,
        )
    }
    pinned_sessions = (
        {r[0] for r in db.execute('SELECT id FROM sessions WHERE pinned_at IS NOT NULL')}
        if has_pinned else set()
    )
    in_flight_targets = set()
    if caps.file_restore_plans:
        in_flight_targets = {
            r[0] for r in db.execute(
                "SELECT DISTINCT target_id FROM file_restore_plans WHERE state IN ('preview','applying')"
            )
        }

    cutoff = (_utc_now() - timedelta(days=int(retention_days))) if retention_days and retention_days > 0 else None
    rows = db.execute(
        'SELECT id, session_id, workspace, created_at FROM file_checkpoints '
        'WHERE released_at IS NULL ORDER BY workspace, rowid DESC'
    ).fetchall()
    by_ws: dict[str, list] = defaultdict(list)
    for row in rows:
        by_ws[row['workspace']].append(row)

    to_release: list[str] = []
    for _ws, items in by_ws.items():
        for idx, row in enumerate(items):
            if row['id'] in in_flight_targets:
                continue
            if row['session_id'] in active_sessions or row['session_id'] in pinned_sessions:
                continue
            over_count = max_turns > 0 and idx >= max_turns
            over_age = False
            if cutoff is not None:
                dt = _parse_iso(row['created_at'])
                if dt is not None and dt <= cutoff:
                    over_age = True
            if over_count or over_age:
                to_release.append(row['id'])

    if apply and to_release:
        ts = now()
        with store.transaction():
            for offset in range(0, len(to_release), 200):
                chunk = to_release[offset:offset + 200]
                ph = _placeholders(chunk)
                db.execute(f'UPDATE file_checkpoints SET released_at=? WHERE id IN ({ph})', (ts, *chunk))
    return {'applied': bool(apply), 'released_checkpoints': len(to_release)}


def _rmtree_readonly_safe(target: Path) -> None:
    """Remove directory tree, clearing read-only attributes (e.g. Windows .git/objects) safely."""
    def _onexc(func, p, exc):
        if isinstance(exc, PermissionError):
            path_obj = Path(p)
            if not _is_link(path_obj):
                try:
                    os.chmod(path_obj, stat.S_IWRITE | stat.S_IREAD)
                    func(p)
                    return
                except OSError:
                    pass
        raise exc
    shutil.rmtree(target, onexc=_onexc)


def _safe_remove_sandbox_dir(target: Path, allowed_parent: Path) -> int:
    """Delete a managed per-session sandbox dir only if strictly nested under allowed_parent."""
    if not target.exists() or _is_link(target):
        return 0
    try:
        parent_res = allowed_parent.resolve(strict=True)
        target_res = target.resolve(strict=True)
    except OSError:
        return 0
    if target_res.parent != parent_res or not _HEX32_RE.fullmatch(target_res.name):
        return 0
    _, size = _dir_size(target_res)
    _rmtree_readonly_safe(target_res)
    return size


def _delete_session_unit_rows(db, tree_ids: list[str]) -> tuple[list[tuple[str, str]], list[str]]:
    """Delete all rows belonging to tree_ids in strict reverse-FK topological order."""
    if not tree_ids:
        return [], []
    sph = _placeholders(tree_ids)
    sandbox_dirs: list[tuple[str, str]] = []
    if _table_exists(db, 'session_directories'):
        for row in db.execute(
            f'SELECT files_dir, runtime_dir FROM session_directories WHERE session_id IN ({sph})',
            tuple(tree_ids),
        ):
            sandbox_dirs.append((row['files_dir'], row['runtime_dir']))
    managed_attachments = []
    if _table_exists(db, 'artifacts'):
        for row in db.execute(
            f"SELECT relative_path FROM artifacts WHERE session_id IN ({sph}) "
            "AND json_extract(metadata_json, '$.source_path') IS NULL",
            tuple(tree_ids),
        ):
            if row[0]:
                managed_attachments.append(row[0])

    run_ids = _collect_run_ids(db, tree_ids)
    step_ids = _collect_step_ids(db, run_ids)
    delegation_ids = _collect_delegation_ids(db, tree_ids, run_ids)
    input_ids = [r[0] for r in db.execute(f'SELECT id FROM inputs WHERE session_id IN ({sph})', tuple(tree_ids))]

    # 1) FTS5 virtual table MUST be cleared before history_fts_meta/sessions cascade!
    if _table_exists(db, 'history_fts_meta') and _table_exists(db, 'history_fts'):
        doc_ids = [r[0] for r in db.execute(
            f'SELECT doc_id FROM history_fts_meta WHERE session_id IN ({sph})', tuple(tree_ids)
        )]
        for off in range(0, len(doc_ids), 400):
            chunk = doc_ids[off:off + 400]
            cph = _placeholders(chunk)
            db.execute(f'DELETE FROM history_fts WHERE rowid IN ({cph})', tuple(chunk))
        db.execute(f'DELETE FROM history_fts_meta WHERE session_id IN ({sph})', tuple(tree_ids))

    # 2) mailbox_envelopes (break self-referential correlation_id first)
    if _table_exists(db, 'mailbox_envelopes'):
        env_clauses = [f'target_session_id IN ({sph})']
        env_args: list = [*tree_ids]
        if delegation_ids:
            env_clauses.append(f'delegation_id IN ({_placeholders(delegation_ids)})')
            env_args.extend(delegation_ids)
        if run_ids:
            env_clauses.append(f'source_run_id IN ({_placeholders(run_ids)})')
            env_args.extend(run_ids)
        if input_ids:
            env_clauses.append(f'input_id IN ({_placeholders(input_ids)})')
            env_args.extend(input_ids)
        where_env = ' OR '.join(env_clauses)
        env_ids = [r[0] for r in db.execute(f'SELECT input_id FROM mailbox_envelopes WHERE {where_env}', tuple(env_args))]
        if env_ids:
            eph = _placeholders(env_ids)
            db.execute(f'UPDATE mailbox_envelopes SET correlation_id=NULL WHERE correlation_id IN ({eph})', tuple(env_ids))
            db.execute(f'DELETE FROM mailbox_envelopes WHERE input_id IN ({eph})', tuple(env_ids))

    # 3) delegation child tables
    if _table_exists(db, 'delegation_attempts'):
        clauses, args = [], []
        if delegation_ids:
            clauses.append(f'delegation_id IN ({_placeholders(delegation_ids)})')
            args.extend(delegation_ids)
        if run_ids:
            clauses.append(f'child_run_id IN ({_placeholders(run_ids)})')
            args.extend(run_ids)
        if input_ids:
            clauses.append(f'triggering_input_id IN ({_placeholders(input_ids)})')
            args.extend(input_ids)
        if clauses:
            db.execute(f"DELETE FROM delegation_attempts WHERE {' OR '.join(clauses)}", tuple(args))
    if _table_exists(db, 'delegation_inputs'):
        clauses, args = [], []
        if delegation_ids:
            clauses.append(f'delegation_id IN ({_placeholders(delegation_ids)})')
            args.extend(delegation_ids)
        if run_ids:
            clauses.append(f'parent_run_id IN ({_placeholders(run_ids)})')
            args.extend(run_ids)
        if input_ids:
            clauses.append(f'input_id IN ({_placeholders(input_ids)})')
            args.extend(input_ids)
        if clauses:
            db.execute(f"DELETE FROM delegation_inputs WHERE {' OR '.join(clauses)}", tuple(args))
    if _table_exists(db, 'delegation_snapshots') and delegation_ids:
        db.execute(f'DELETE FROM delegation_snapshots WHERE delegation_id IN ({_placeholders(delegation_ids)})', tuple(delegation_ids))

    # 4) persistent project work tables
    if _table_exists(db, 'work_attempts'):
        clauses, args = [f'session_id IN ({sph})'], [*tree_ids]
        if run_ids:
            clauses.append(f'run_id IN ({_placeholders(run_ids)})')
            args.extend(run_ids)
        if delegation_ids:
            clauses.append(f'delegation_id IN ({_placeholders(delegation_ids)})')
            args.extend(delegation_ids)
        attempt_ids = [r[0] for r in db.execute(
            f"SELECT id FROM work_attempts WHERE {' OR '.join(clauses)}", tuple(args)
        )]
        if attempt_ids:
            aph = _placeholders(attempt_ids)
            if _table_exists(db, 'work_reviews'):
                db.execute(f'DELETE FROM work_reviews WHERE attempt_id IN ({aph})', tuple(attempt_ids))
            if _table_exists(db, 'work_artifacts'):
                db.execute(f'DELETE FROM work_artifacts WHERE attempt_id IN ({aph})', tuple(attempt_ids))
            db.execute(f'DELETE FROM work_attempts WHERE id IN ({aph})', tuple(attempt_ids))
    if _table_exists(db, 'work_artifacts') and run_ids:
        db.execute(f'DELETE FROM work_artifacts WHERE run_id IN ({_placeholders(run_ids)})', tuple(run_ids))

    # 5) calls -> approvals / receipts / artifacts
    call_ids = []
    if step_ids:
        stph = _placeholders(step_ids)
        call_ids = [r[0] for r in db.execute(f'SELECT id FROM calls WHERE step_id IN ({stph})', tuple(step_ids))]
    if _table_exists(db, 'approvals'):
        clauses, args = [], []
        if call_ids:
            clauses.append(f'call_id IN ({_placeholders(call_ids)})')
            args.extend(call_ids)
        if input_ids:
            clauses.append(f'decision_input_id IN ({_placeholders(input_ids)})')
            args.extend(input_ids)
        if clauses:
            db.execute(f"DELETE FROM approvals WHERE {' OR '.join(clauses)}", tuple(args))
    if _table_exists(db, 'input_request_receipts'):
        clauses, args = [], []
        if input_ids:
            clauses.append(f'input_id IN ({_placeholders(input_ids)})')
            args.extend(input_ids)
        if step_ids:
            stph = _placeholders(step_ids)
            clauses.append(f'projected_step_id IN ({stph}) OR observed_step_id IN ({stph})')
            args.extend((*step_ids, *step_ids))
        if clauses:
            db.execute(f"DELETE FROM input_request_receipts WHERE {' OR '.join(clauses)}", tuple(args))
    if _table_exists(db, 'input_messages') and input_ids:
        db.execute(f'DELETE FROM input_messages WHERE input_id IN ({_placeholders(input_ids)})', tuple(input_ids))

    # 6) artifacts & code_outputs (must run before calls delete because artifacts.call_id -> calls.id)
    if _table_exists(db, 'artifacts'):
        if call_ids:
            db.execute(
                f'DELETE FROM artifacts WHERE session_id IN ({sph}) OR call_id IN ({_placeholders(call_ids)})',
                (*tree_ids, *call_ids),
            )
        else:
            db.execute(f'DELETE FROM artifacts WHERE session_id IN ({sph})', tuple(tree_ids))
    if _table_exists(db, 'code_outputs'):
        db.execute(f'DELETE FROM code_outputs WHERE session_id IN ({sph})', tuple(tree_ids))

    # 7) delegations (references origin_call_id, origin_run_id, root_run_id, child_session_id)
    if _table_exists(db, 'delegations') and delegation_ids:
        db.execute(f'DELETE FROM delegations WHERE id IN ({_placeholders(delegation_ids)})', tuple(delegation_ids))

    # 8) calls -> messages -> steps -> hooks
    if step_ids:
        db.execute(f'DELETE FROM calls WHERE step_id IN ({_placeholders(step_ids)})', tuple(step_ids))
    db.execute(f'DELETE FROM messages WHERE session_id IN ({sph})', tuple(tree_ids))
    if step_ids:
        db.execute(f'DELETE FROM steps WHERE id IN ({_placeholders(step_ids)})', tuple(step_ids))
    if run_ids:
        rph = _placeholders(run_ids)
        if _table_exists(db, 'hook_items'):
            db.execute(f'DELETE FROM hook_items WHERE run_id IN ({rph})', tuple(run_ids))
        if _table_exists(db, 'hook_state'):
            db.execute(f'DELETE FROM hook_state WHERE run_id IN ({rph})', tuple(run_ids))

    # 9) checkpoints, branches, inputs, events, runs
    if _table_exists(db, 'file_restore_plans'):
        db.execute(f'DELETE FROM file_restore_plans WHERE session_id IN ({sph})', tuple(tree_ids))
    if _table_exists(db, 'file_checkpoints'):
        db.execute(f'DELETE FROM file_checkpoints WHERE session_id IN ({sph})', tuple(tree_ids))
    if _table_exists(db, 'session_branches'):
        db.execute(f'DELETE FROM session_branches WHERE session_id IN ({sph})', tuple(tree_ids))
    db.execute(f'DELETE FROM inputs WHERE session_id IN ({sph})', tuple(tree_ids))
    db.execute(f'DELETE FROM events WHERE session_id IN ({sph})', tuple(tree_ids))
    if run_ids:
        rph = _placeholders(run_ids)
        db.execute(f'UPDATE runs SET parent_run_id=NULL WHERE parent_run_id IN ({rph})', tuple(run_ids))
        db.execute(f'DELETE FROM runs WHERE id IN ({rph})', tuple(run_ids))

    # 10) per-session state/metadata tables & finally sessions
    for table in (
        'session_usage_buckets',
        'session_usage_state',
        'working_memory',
        'session_context_state',
        'session_access',
        'session_delegation_settings',
        'session_projects',
        'session_workspace_invalidations',
        'session_directories',
    ):
        if _table_exists(db, table):
            db.execute(f'DELETE FROM {table} WHERE session_id IN ({sph})', tuple(tree_ids))
    if _table_exists(db, 'workspace_file_invalidations'):
        db.execute(f'DELETE FROM workspace_file_invalidations WHERE source_session_id IN ({sph})', tuple(tree_ids))
    db.execute(f'DELETE FROM sessions WHERE id IN ({sph})', tuple(tree_ids))
    return sandbox_dirs, managed_attachments


def purge_sessions(
    store,
    session_ids=None,
    *,
    older_than_deleted_days: int | None = None,
    all_deleted: bool = False,
    allow_active_trash_only: bool = False,
    force_soft_delete_first: bool = False,
    temp_dir=None,
    apply: bool = False,
) -> dict:
    """Hard-purge root session trees after folding their usage into usage_rollups."""
    caps = store_capabilities(store)
    caps.require_lifecycle_maintenance('session purge')
    db = store.db
    _data_dir, resolved_temp = _resolve_roots(store, temp_dir=temp_dir)
    selected_roots: list[str] = []
    if session_ids is not None:
        for sid in dict.fromkeys(session_ids):
            row = db.execute('SELECT id, deleted_at FROM sessions WHERE id=?', (sid,)).fetchone()
            if row is None:
                continue
            if not force_soft_delete_first and row['deleted_at'] is None:
                raise ValueError(f'Session {sid} is not soft-deleted; delete it first or pass force_soft_delete_first=True')
            selected_roots.append(sid)
    elif all_deleted:
        selected_roots = [
            r[0] for r in db.execute(
                'SELECT s.id FROM sessions s WHERE s.deleted_at IS NOT NULL'
                + (' AND NOT EXISTS (SELECT 1 FROM delegations d WHERE d.child_session_id=s.id)'
                   if _table_exists(db, 'delegations') else '')
                + ' ORDER BY s.deleted_at, s.id'
            ).fetchall()
        ]
    elif older_than_deleted_days is not None:
        cutoff = _utc_now() - timedelta(days=max(0, int(older_than_deleted_days)))
        for row in db.execute(
            'SELECT s.id, s.deleted_at FROM sessions s WHERE s.deleted_at IS NOT NULL'
            + (' AND NOT EXISTS (SELECT 1 FROM delegations d WHERE d.child_session_id=s.id)'
               if _table_exists(db, 'delegations') else '')
            + ' ORDER BY s.deleted_at, s.id'
        ).fetchall():
            dt = _parse_iso(row['deleted_at'])
            if dt is not None and dt <= cutoff:
                selected_roots.append(row['id'])
    else:
        return {
            'applied': bool(apply), 'purged_roots': 0, 'purged_sessions': 0,
            'session_ids': [], 'estimated_reclaimed_bytes': 0, 'skipped_protected': [],
            'rolled_up_buckets': [], 'sandbox_bytes_removed': 0,
        }

    # Check guardrails per root session tree.
    eligible_roots: list[tuple[str, list[str]]] = []
    skipped_protected: list[dict] = []
    for root_sid in selected_roots:
        tree = expand_session_tree(db, [root_sid])
        if _unit_has_active_work(db, tree):
            if session_ids is not None and not allow_active_trash_only:
                raise ValueError(f'Session {root_sid} has active work')
            skipped_protected.append({'session_id': root_sid, 'reason': 'active'})
            continue
        if _unit_has_surviving_branches(db, tree):
            if session_ids is not None and not allow_active_trash_only:
                raise ValueError(f'Session {root_sid} has surviving branched sessions')
            skipped_protected.append({'session_id': root_sid, 'reason': 'branch_parent'})
            continue
        eligible_roots.append((root_sid, tree))

    purged_roots = 0
    purged_sessions = 0
    estimated_reclaimed = 0
    purged_ids: list[str] = []
    all_sandbox_dirs: list[tuple[str, str]] = []
    rolled_up_total: list[dict] = []

    for off in range(0, len(eligible_roots), _PURGE_BATCH_SIZE):
        batch = eligible_roots[off:off + _PURGE_BATCH_SIZE]
        batch_tree = list(dict.fromkeys(sid for _, tree in batch for sid in tree))
        batch_roots = [root for root, _ in batch]
        estimated_reclaimed += estimate_session_tree_bytes(db, batch_tree)
        purged_roots += len(batch_roots)
        purged_sessions += len(batch_tree)
        purged_ids.extend(batch_roots)
        if not apply:
            continue
        with store.transaction():
            run_ids = _collect_run_ids(db, batch_tree)
            if run_ids:
                rph = _placeholders(run_ids)
                step_rows = db.execute(f"""
                    WITH step_times AS (
                        SELECT json_extract(payload_json, '$.step_id') AS step_id,
                               MIN(created_at) AS date
                        FROM events WHERE kind='request_started' AND run_id IN ({rph})
                        GROUP BY step_id
                    )
                    SELECT st.id, st.usage_json, st.request_json,
                           r.created_at AS run_created_at, s.workspace, t.date AS step_date
                    FROM steps st
                    JOIN runs r ON r.id=st.run_id
                    JOIN sessions s ON s.id=r.session_id
                    LEFT JOIN step_times t ON t.step_id=st.id
                    WHERE st.run_id IN ({rph})
                """, (*run_ids, *run_ids)).fetchall()
                rolled_up_total.extend(_rollup_usage_for_steps(db, store, step_rows))
            sandboxes, _managed_atts = _delete_session_unit_rows(db, batch_tree)
            all_sandbox_dirs.extend(sandboxes)

    sandbox_bytes_removed = 0
    if apply and all_sandbox_dirs:
        tasks_root = resolved_temp / 'tasks'
        runtime_root = resolved_temp / 'runtime'
        for files_dir, runtime_dir in all_sandbox_dirs:
            if files_dir:
                sandbox_bytes_removed += _safe_remove_sandbox_dir(Path(files_dir), tasks_root)
            if runtime_dir:
                sandbox_bytes_removed += _safe_remove_sandbox_dir(Path(runtime_dir), runtime_root)

    if apply and purged_roots and getattr(store, '_event_listeners', None):
        listeners = tuple(store._event_listeners)
        for listener in listeners:
            try:
                listener(purged_ids[0], 0)
            except Exception:
                pass

    return {
        'applied': bool(apply),
        'purged_roots': purged_roots,
        'purged_sessions': purged_sessions,
        'session_ids': purged_ids,
        'estimated_reclaimed_bytes': estimated_reclaimed,
        'sandbox_bytes_removed': sandbox_bytes_removed,
        'skipped_protected': skipped_protected,
        'rolled_up_buckets': rolled_up_total,
    }


def archive_sessions_cold(
    store,
    session_ids: list[str],
    *,
    archive_dir: str | Path,
    temp_dir=None,
    apply: bool = False,
) -> dict:
    """Export session trees to verified self-contained bundles (tables + L4/blobs + managed assets) and purge from state.db."""
    store_capabilities(store).require_lifecycle_maintenance('session archive-cold')
    db = store.db
    target_base = Path(archive_dir) / 'sessions'
    exported = []
    skipped = []
    for root_sid in dict.fromkeys(session_ids):
        srow = db.execute('SELECT id, created_at FROM sessions WHERE id=?', (root_sid,)).fetchone()
        if srow is None:
            continue
        tree = expand_session_tree(db, [root_sid])
        if _unit_has_active_work(db, tree):
            skipped.append({'session_id': root_sid, 'reason': 'active'})
            continue
        if _unit_has_surviving_branches(db, tree):
            skipped.append({'session_id': root_sid, 'reason': 'branch_parent'})
            continue
        month = (srow['created_at'] or now())[:7]
        if not re.fullmatch(r'\d{4}-\d{2}', month):
            month = now()[:7]
        bundle_path = target_base / month / f'{root_sid}.bundle.json.gz'
        est_bytes = estimate_session_tree_bytes(db, tree)
        if not apply:
            exported.append({'session_id': root_sid, 'bundle_path': str(bundle_path), 'estimated_bytes': est_bytes})
            continue

        bundle = write_cold_bundle(store, root_sid, tree, bundle_path, est_bytes)
        purge_sessions(store, [root_sid], force_soft_delete_first=True, temp_dir=temp_dir, apply=True)
        exported.append(bundle)
    return {'applied': bool(apply), 'archived': exported, 'skipped': skipped}


def _extract_live_blob_and_l4_refs(store) -> tuple[set[str], set[str]]:
    """Collect every live request_blobs SHA-256 and state.db.l4 SHA-256 referenced by DB."""
    db = store.db
    live_blobs: set[str] = set()
    live_l4: set[str] = set()
    for table, field in archive.FIELDS:
        if not _table_exists(db, table):
            continue
        for row in db.execute(f'SELECT {field} FROM {table}'):
            text = row[0] or ''
            if archive.MARKER in text:
                try:
                    ref = archive.reference(text)
                except ValueError:
                    ref = None
                if ref is not None:
                    sha = ref[archive.MARKER].get('sha256')
                    if isinstance(sha, str) and _HEX64_RE.fullmatch(sha):
                        live_l4.add(sha)
                    if table == 'steps':
                        refs = ref.get('blob_refs')
                        if isinstance(refs, list):
                            for b in refs:
                                if isinstance(b, str) and _HEX64_RE.fullmatch(b):
                                    live_blobs.add(b)
                        else:
                            # Backward compatibility: legacy L4 stubs lack blob_refs; inspect once.
                            try:
                                raw_inner = archive._read(store, ref)
                                live_blobs.update(_BLOB_DIGEST_IN_TEXT_RE.findall(raw_inner))
                            except archive.ArchiveError:
                                pass
                    continue
            if table == 'steps' and archive.BLOB_MARKER in text:
                live_blobs.update(_BLOB_DIGEST_IN_TEXT_RE.findall(text))
    return live_blobs, live_l4


def _reclaim_sqlite_pages(
    store,
    *,
    reclaim_pages: int = 1000,
    truncate_wal: bool = False,
    truncate_busy_timeout_ms: int | None = None,
) -> dict[str, int | bool]:
    """Run bounded SQLite incremental_vacuum (consuming all cursor rows) and WAL checkpoint."""
    db = store.db
    if store._read_only:
        return {
            'ran': False,
            'auto_vacuum_mode': int(db.execute('PRAGMA auto_vacuum').fetchone()[0]),
            'pages_reclaimed': 0,
            'bytes_reclaimed': 0,
            'free_pages_remaining': int(db.execute('PRAGMA freelist_count').fetchone()[0]),
            'wal_truncated': False,
            'wal_checkpoint_blocked': False,
        }
    page_size = int(db.execute('PRAGMA page_size').fetchone()[0])
    auto_vac = int(db.execute('PRAGMA auto_vacuum').fetchone()[0])
    before_free = int(db.execute('PRAGMA freelist_count').fetchone()[0])
    before_pages = int(db.execute('PRAGMA page_count').fetchone()[0])
    pages_req = max(0, int(reclaim_pages))
    if auto_vac == 2 and pages_req > 0 and before_free > 0:
        # SQLite's PRAGMA incremental_vacuum(N) advances one page per sqlite3_step();
        # fetchall() is required to reclaim the requested budget instead of just 1 page.
        db.execute(f'PRAGMA incremental_vacuum({pages_req})').fetchall()
    after_free = int(db.execute('PRAGMA freelist_count').fetchone()[0])
    after_pages = int(db.execute('PRAGMA page_count').fetchone()[0])
    reclaimed_pages = max(0, before_pages - after_pages)
    if reclaimed_pages == 0 and auto_vac == 2:
        reclaimed_pages = max(0, before_free - after_free)
    wal_truncated = False
    wal_checkpoint_blocked = False
    if truncate_wal:
        # Cap busy_timeout around TRUNCATE so an active read transaction on another connection
        # does not stall maintenance for multiple full busy_timeout intervals.
        bound_ms = (
            _WAL_TRUNCATE_BUSY_TIMEOUT_MS
            if truncate_busy_timeout_ms is None
            else max(0, int(truncate_busy_timeout_ms))
        )
        orig_busy_ms = int(db.execute('PRAGMA busy_timeout').fetchone()[0])
        changed_timeout = orig_busy_ms > bound_ms
        try:
            if changed_timeout:
                db.execute(f'PRAGMA busy_timeout={bound_ms}')
            chk = db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
        finally:
            if changed_timeout:
                db.execute(f'PRAGMA busy_timeout={orig_busy_ms}')
        wal_truncated = bool(chk and chk[0] == 0)
        wal_checkpoint_blocked = bool(chk and chk[0] != 0)
        if not wal_truncated:
            db.execute('PRAGMA wal_checkpoint(PASSIVE)').fetchall()
    else:
        db.execute('PRAGMA wal_checkpoint(PASSIVE)').fetchall()
    return {
        'ran': True,
        'auto_vacuum_mode': auto_vac,
        'pages_reclaimed': reclaimed_pages,
        'bytes_reclaimed': reclaimed_pages * page_size,
        'free_pages_remaining': after_free,
        'wal_truncated': wal_truncated,
        'wal_checkpoint_blocked': wal_checkpoint_blocked,
    }


def _effective_managed_bytes(status: dict) -> int:
    """Logical live occupancy: SQLite live pages (including uncheckpointed WAL writes) + non-SQLite managed files."""
    if 'logical_managed_bytes' in status:
        return int(status['logical_managed_bytes'])
    return max(0, int(status['managed_state_bytes']) - int(status['free_page_bytes']))


def _reclaim_freelist_for_watermark(
    store,
    *,
    data_dir: Path,
    temp_dir: Path,
    target_bytes: int,
    max_rounds: int | None = None,
    batch_pages: int | None = None,
    skip_truncate: bool = False,
) -> tuple[int, int, dict, bool]:
    """Drain SQLite freelist in bounded batches and run at most one bounded WAL truncate."""
    total_pages = 0
    total_bytes = 0
    wal_blocked = bool(skip_truncate)
    status = storage_status(store, data_dir=data_dir, temp_dir=temp_dir)
    if store._read_only:
        return 0, 0, status, wal_blocked
    resolved_rounds = _WATERMARK_RECLAIM_MAX_ROUNDS if max_rounds is None else max_rounds
    resolved_batch = _WATERMARK_RECLAIM_BATCH_PAGES if batch_pages is None else batch_pages
    page_size = max(512, int(store.db.execute('PRAGMA page_size').fetchone()[0]))
    if status['auto_vacuum_mode'] == 2:
        non_sqlite = max(0, int(status['managed_state_bytes']) - int(status['db_bytes']) - int(status['wal_bytes']))
        for _ in range(max(1, int(resolved_rounds))):
            page_count = int(store.db.execute('PRAGMA page_count').fetchone()[0])
            free_pages = int(store.db.execute('PRAGMA freelist_count').fetchone()[0])
            logical_total_bytes = page_count * page_size + non_sqlite
            if logical_total_bytes <= target_bytes or free_pages <= 0:
                break
            deficit = max(0, logical_total_bytes - target_bytes)
            needed_pages = (deficit + page_size - 1) // page_size
            budget = min(free_pages, max(1, min(int(resolved_batch), needed_pages)))
            # Run incremental_vacuum + non-blocking PASSIVE checkpoint inside the loop, deferring the
            # single bounded TRUNCATE checkpoint until after batches complete.
            rec = _reclaim_sqlite_pages(store, reclaim_pages=budget, truncate_wal=False)
            total_pages += int(rec['pages_reclaimed'])
            total_bytes += int(rec['bytes_reclaimed'])
            if rec['pages_reclaimed'] <= 0:
                break
        status = storage_status(store, data_dir=data_dir, temp_dir=temp_dir)
    if (
        not skip_truncate
        and status['managed_state_bytes'] > target_bytes
        and (status['wal_bytes'] > 0 or status['pending_checkpoint_bytes'] > 0 or total_pages > 0)
    ):
        rec_chk = _reclaim_sqlite_pages(store, reclaim_pages=0, truncate_wal=True)
        wal_blocked = bool(rec_chk.get('wal_checkpoint_blocked', False))
        status = storage_status(store, data_dir=data_dir, temp_dir=temp_dir)
    return total_pages, total_bytes, status, wal_blocked


def gc_storage(
    store,
    *,
    data_dir=None,
    temp_dir=None,
    grace_seconds: float = 60.0,
    reclaim_pages: int = 1000,
    apply: bool = False,
) -> dict:
    """Two-phase mark-and-sweep GC across request_blobs, L4, checkpoints, attachments, and sandboxes."""
    caps = store_capabilities(store)
    caps.require_lifecycle_maintenance('records gc')
    db = store.db
    resolved_data, resolved_temp = _resolve_roots(store, data_dir=data_dir, temp_dir=temp_dir)
    cold_refs = scan_managed_cold_archives(store, data_dir=resolved_data)
    if apply and cold_refs.has_unreadable:
        cold_refs.require_verified_for_gc('records gc')
    archive_blocked = cold_refs.has_unreadable
    now_ts = time.time()
    grace = max(0.0, float(grace_seconds))
    cutoff_mtime = now_ts - grace
    cutoff_iso = (_utc_now() - timedelta(seconds=grace)).isoformat()
    has_active = db.execute(
        f'SELECT 1 FROM runs WHERE status IN ({_placeholders(_ACTIVE_RUN_STATUSES)}) LIMIT 1',
        _ACTIVE_RUN_STATUSES,
    ).fetchone() is not None

    live_blobs, live_l4 = _extract_live_blob_and_l4_refs(store)
    live_blobs.update(cold_refs.request_blobs)
    live_l4.update(cold_refs.l4_digests)

    # 1) request_blobs GC
    blobs_removed = 0
    blobs_removed_bytes = 0
    if not archive_blocked and caps.request_blobs:
        sel_c = 'sha256, length(data) AS sz, created_at' if caps.request_blob_created_at else "sha256, length(data) AS sz, '' AS created_at"
        orphan_blobs = []
        for row in db.execute(f'SELECT {sel_c} FROM request_blobs').fetchall():
            if row['sha256'] in live_blobs:
                continue
            ts = row['created_at'] or ''
            if grace > 0 and ts and ts > cutoff_iso:
                continue
            orphan_blobs.append((row['sha256'], int(row['sz'] or 0)))
        blobs_removed = len(orphan_blobs)
        blobs_removed_bytes = sum(sz for _, sz in orphan_blobs)
        if apply and orphan_blobs:
            with store.transaction():
                for off in range(0, len(orphan_blobs), 200):
                    digests = [d for d, _ in orphan_blobs[off:off + 200]]
                    db.execute(f'DELETE FROM request_blobs WHERE sha256 IN ({_placeholders(digests)})', tuple(digests))

    # 2) state.db.l4 GC
    l4_dir = archive.root(store)
    l4_removed = 0
    l4_removed_bytes = 0
    if not archive_blocked and l4_dir.is_dir() and not _is_link(l4_dir):
        for entry in sorted(l4_dir.iterdir()):
            if _is_link(entry):
                continue
            try:
                st = entry.lstat()
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            if grace > 0 and st.st_mtime >= cutoff_mtime:
                continue
            name = entry.name
            is_orphan = False
            if name.endswith('.json.gz') and _HEX64_RE.fullmatch(name[:-8]):
                is_orphan = name[:-8] not in live_l4
            elif name.startswith('.pending-'):
                is_orphan = True
            if is_orphan:
                l4_removed += 1
                l4_removed_bytes += st.st_size
                if apply:
                    entry.unlink(missing_ok=True)

    # 3) file-checkpoints/objects GC (only delete when idle; dry-run always safe)
    from nova.file_checkpoints import FileCheckpoints
    cp_svc = FileCheckpoints(store)
    cp_report = cp_svc.gc_objects(
        apply=(apply and not has_active),
        grace_seconds=grace,
        data_dir=resolved_data,
        _cold_refs=cold_refs,
    )

    # 4) Managed attachments GC (att_* only; never touch user source_path files)
    att_dir = store.path.parent / 'attachments'
    att_removed = 0
    att_removed_bytes = 0
    if not archive_blocked and att_dir.is_dir() and not _is_link(att_dir) and _table_exists(db, 'artifacts'):
        live_atts = {
            r[0] for r in db.execute(
                "SELECT relative_path FROM artifacts WHERE json_extract(metadata_json, '$.source_path') IS NULL"
            )
            if r[0]
        }
        live_atts.update(cold_refs.attachments)
        for entry in sorted(att_dir.iterdir()):
            if not entry.name.startswith('att_') or _is_link(entry):
                continue
            try:
                st = entry.lstat()
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            if grace > 0 and st.st_mtime >= cutoff_mtime:
                continue
            if entry.name not in live_atts:
                att_removed += 1
                att_removed_bytes += st.st_size
                if apply:
                    entry.unlink(missing_ok=True)

    # 5) Orphan tasks/<sid> and runtime/<sid> sandbox directories
    live_sessions = {r[0] for r in db.execute('SELECT id FROM sessions')}
    sandbox_removed = 0
    sandbox_removed_bytes = 0
    for sub_name in ('tasks', 'runtime'):
        parent = resolved_temp / sub_name
        if not parent.is_dir() or _is_link(parent):
            continue
        for entry in sorted(parent.iterdir()):
            if _is_link(entry) or not _HEX32_RE.fullmatch(entry.name):
                continue
            if entry.name in live_sessions:
                continue
            try:
                st = entry.lstat()
            except OSError:
                continue
            if not stat.S_ISDIR(st.st_mode):
                continue
            if grace > 0 and st.st_mtime >= cutoff_mtime:
                continue
            _, sz = _dir_size(entry)
            sandbox_removed += 1
            sandbox_removed_bytes += sz
            if apply:
                _safe_remove_sandbox_dir(entry, parent)

    # 6) Stale web-bridge-*.ws-secret tokens (>24h old) & desktop_receipts
    secret_removed = 0
    secret_cutoff = now_ts - 86400.0
    if store.path.parent.is_dir():
        for entry in sorted(store.path.parent.glob('web-bridge-*.ws-secret')):
            if _is_link(entry):
                continue
            try:
                st = entry.lstat()
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode) and st.st_mtime < secret_cutoff:
                secret_removed += 1
                if apply:
                    entry.unlink(missing_ok=True)

    receipts_pruned = store.prune_desktop_receipts() if apply else 0

    # 7) Online incremental page reclamation & WAL checkpoint (consume full pragma cursor!)
    vac_info = (
        _reclaim_sqlite_pages(store, reclaim_pages=reclaim_pages, truncate_wal=False)
        if apply and not store._read_only else
        {
            'ran': False,
            'auto_vacuum_mode': int(db.execute('PRAGMA auto_vacuum').fetchone()[0]),
            'pages_reclaimed': 0,
            'bytes_reclaimed': 0,
            'free_pages_remaining': int(db.execute('PRAGMA freelist_count').fetchone()[0]),
            'wal_truncated': False,
        }
    )

    total_bytes = (
        blobs_removed_bytes
        + l4_removed_bytes
        + int(cp_report.get('orphan_bytes' if not apply else 'removed_bytes', 0))
        + att_removed_bytes
        + sandbox_removed_bytes
        + int(vac_info['bytes_reclaimed'])
    )
    return {
        'applied': bool(apply),
        'blobs_orphaned': blobs_removed,
        'blobs_bytes': blobs_removed_bytes,
        'l4_orphaned': l4_removed,
        'l4_bytes': l4_removed_bytes,
        'checkpoint_objects_orphaned': cp_report.get('orphan_objects', 0),
        'checkpoint_bytes': cp_report.get('removed_bytes' if apply else 'orphan_bytes', 0),
        'attachments_orphaned': att_removed,
        'attachments_bytes': att_removed_bytes,
        'sandbox_dirs_orphaned': sandbox_removed,
        'sandbox_bytes': sandbox_removed_bytes,
        'ws_secrets_removed': secret_removed,
        'receipts_pruned': receipts_pruned,
        'incremental_vacuum_ran': bool(vac_info['ran']),
        'incremental_vacuum_pages': int(vac_info['pages_reclaimed']),
        'incremental_vacuum_bytes': int(vac_info['bytes_reclaimed']),
        'free_pages_remaining': int(vac_info['free_pages_remaining']),
        'total_reclaimable_bytes': total_bytes,
        'protected_v1_archives': len(cold_refs.v1_bundles),
        'archive_protection_blocked': archive_blocked,
        'unreadable_cold_archives': list(cold_refs.unreadable_bundles),
    }


def _evals_stats(data_dir: Path) -> tuple[int, int]:
    evals_dir = data_dir / 'evals'
    if not evals_dir.is_dir() or _is_link(evals_dir):
        return 0, 0
    runs = [p for p in evals_dir.iterdir() if p.is_dir() and not _is_link(p)]
    total = 0
    for p in runs:
        _, sz = _dir_size(p)
        total += sz
    return len(runs), total


def clean_eval_artifacts(
    data_dir: str | Path,
    *,
    keep_latest: int = 0,
    older_than_days: int = 0,
    apply: bool = False,
) -> dict:
    """Manual-only cleanup for offline eval trial artifacts under <data-dir>/evals/."""
    evals_dir = Path(data_dir).resolve() / 'evals'
    if not evals_dir.is_dir() or _is_link(evals_dir):
        return {
            'applied': bool(apply), 'evals_dir': str(evals_dir),
            'total_runs': 0, 'total_bytes': 0,
            'matched_runs': 0, 'matched_bytes': 0,
            'removed_runs': 0, 'removed_bytes': 0,
        }
    runs = []
    for entry in evals_dir.iterdir():
        if entry.is_dir() and not _is_link(entry):
            try:
                mtime = entry.lstat().st_mtime
            except OSError:
                continue
            _, sz = _dir_size(entry)
            runs.append((mtime, entry, sz))
    runs.sort(key=lambda item: item[0], reverse=True)
    total_bytes = sum(sz for _, _, sz in runs)
    keep_n = max(0, int(keep_latest))
    cutoff = (time.time() - int(older_than_days) * 86400.0) if older_than_days and older_than_days > 0 else None
    matched = []
    for idx, (mtime, entry, sz) in enumerate(runs):
        if idx < keep_n:
            continue
        if cutoff is not None and mtime > cutoff:
            continue
        matched.append((entry, sz))
    removed_runs = 0
    removed_bytes = 0
    if apply:
        parent_res = evals_dir.resolve()
        for entry, sz in matched:
            if _is_link(entry):
                continue
            if entry.resolve().parent != parent_res:
                continue
            _rmtree_readonly_safe(entry)
            removed_runs += 1
            removed_bytes += sz
    return {
        'applied': bool(apply),
        'evals_dir': str(evals_dir),
        'total_runs': len(runs),
        'total_bytes': total_bytes,
        'matched_runs': len(matched),
        'matched_bytes': sum(sz for _, sz in matched),
        'removed_runs': removed_runs,
        'removed_bytes': removed_bytes,
    }


def storage_status(store, *, data_dir=None, temp_dir=None) -> dict:
    """Comprehensive read-only disk usage and session-tier snapshot."""
    caps = store_capabilities(store)
    db = store.db
    resolved_data, resolved_temp = _resolve_roots(store, data_dir=data_dir, temp_dir=temp_dir)
    page_size = int(db.execute('PRAGMA page_size').fetchone()[0])
    page_count = int(db.execute('PRAGMA page_count').fetchone()[0])
    freelist_count = int(db.execute('PRAGMA freelist_count').fetchone()[0])
    free_bytes = freelist_count * page_size
    sqlite_total_logical_bytes = page_count * page_size
    sqlite_logical_bytes = max(0, (page_count - freelist_count) * page_size)
    auto_vac = int(db.execute('PRAGMA auto_vacuum').fetchone()[0])
    db_bytes = store.path.stat().st_size if store.path.is_file() else 0
    wal_path = Path(str(store.path) + '-wal')
    wal_bytes = wal_path.stat().st_size if wal_path.is_file() else 0
    _, l4_bytes = _dir_size(archive.root(store))
    blob_bytes = 0
    if caps.request_blobs:
        blob_bytes = int(db.execute('SELECT COALESCE(SUM(length(data)), 0) FROM request_blobs').fetchone()[0])
    _, checkpoint_bytes = _dir_size(store.path.parent / 'file-checkpoints' / 'objects')
    _, attachment_bytes = _dir_size(store.path.parent / 'attachments')
    _, tasks_bytes = _dir_size(resolved_temp / 'tasks')
    _, runtime_bytes = _dir_size(resolved_temp / 'runtime')
    cold_count, cold_bytes = _dir_size(resolved_data / 'archive' / 'sessions')
    evals_runs, evals_bytes = _evals_stats(resolved_data)

    has_soft_delete = caps.soft_delete
    has_pinned = caps.pinned_sessions
    has_skel = caps.skeletonized_sessions
    is_root_sql = (
        'AND NOT EXISTS (SELECT 1 FROM delegations d WHERE d.child_session_id=s.id)'
        if caps.delegations else ''
    )
    active_predicate = 's.deleted_at IS NULL' if has_soft_delete else '1=1'
    active_count = int(db.execute(
        f'SELECT COUNT(*) FROM sessions s WHERE {active_predicate} {is_root_sql}'
    ).fetchone()[0])
    pinned_count = (
        int(db.execute(
            f'SELECT COUNT(*) FROM sessions s WHERE {active_predicate} AND s.pinned_at IS NOT NULL {is_root_sql}'
        ).fetchone()[0])
        if has_pinned else 0
    )
    warm_count = (
        int(db.execute(
            f'SELECT COUNT(*) FROM sessions s WHERE {active_predicate} AND s.skeletonized_at IS NOT NULL {is_root_sql}'
        ).fetchone()[0])
        if has_skel else 0
    )
    trash_rows = (
        db.execute(f'SELECT s.id FROM sessions s WHERE s.deleted_at IS NOT NULL {is_root_sql}').fetchall()
        if has_soft_delete else []
    )
    trash_bytes = 0
    for r in trash_rows:
        trash_bytes += estimate_session_tree_bytes(db, expand_session_tree(db, [r[0]]))
    rollup_count = (
        int(db.execute('SELECT COUNT(*) FROM usage_rollups').fetchone()[0])
        if caps.usage_rollups else 0
    )

    non_sqlite_managed_bytes = l4_bytes + checkpoint_bytes + attachment_bytes + tasks_bytes + runtime_bytes
    managed_state_bytes = db_bytes + wal_bytes + non_sqlite_managed_bytes
    logical_managed_bytes = sqlite_logical_bytes + non_sqlite_managed_bytes
    pending_checkpoint_bytes = max(0, (db_bytes + wal_bytes) - sqlite_total_logical_bytes)
    return {
        'db_bytes': db_bytes,
        'wal_bytes': wal_bytes,
        'free_page_bytes': free_bytes,
        'sqlite_logical_bytes': sqlite_logical_bytes,
        'pending_checkpoint_bytes': pending_checkpoint_bytes,
        'logical_managed_bytes': logical_managed_bytes,
        'auto_vacuum_mode': auto_vac,
        'l4_bytes': l4_bytes,
        'blob_bytes': blob_bytes,
        'checkpoint_bytes': checkpoint_bytes,
        'attachment_bytes': attachment_bytes,
        'tasks_bytes': tasks_bytes + runtime_bytes,
        'managed_state_bytes': managed_state_bytes,
        'active_sessions_count': active_count,
        'warm_sessions_count': warm_count,
        'pinned_sessions_count': pinned_count,
        'trash_sessions_count': len(trash_rows),
        'trash_estimated_bytes': trash_bytes,
        'cold_archives_count': cold_count,
        'cold_archives_bytes': cold_bytes,
        'usage_rollups_count': rollup_count,
        'evals_runs_count': evals_runs,
        'evals_bytes': evals_bytes,
    }


def run_maintenance(
    store,
    policy: dict | None = None,
    *,
    data_dir=None,
    temp_dir=None,
    apply: bool = False,
) -> dict:
    """Execute the full retention pipeline: trash purge -> warm tier -> checkpoints -> cold -> GC -> watermark."""
    caps = store_capabilities(store)
    caps.require_lifecycle_maintenance('records maintain')
    cfg = normalize_retention_config(policy or RETENTION_DEFAULTS)
    resolved_data, resolved_temp = _resolve_roots(store, data_dir=data_dir, temp_dir=temp_dir)
    if apply and not cfg['enabled']:
        return {'applied': False, 'disabled': True, 'policy': cfg, 'total_reclaimed_bytes': 0}

    trash_res = {'applied': bool(apply), 'purged_roots': 0, 'estimated_reclaimed_bytes': 0}
    if cfg['trash_retention_days'] > 0:
        trash_res = purge_sessions(
            store,
            older_than_deleted_days=cfg['trash_retention_days'],
            allow_active_trash_only=True,
            temp_dir=resolved_temp,
            apply=apply,
        )

    warm_res = {'applied': bool(apply), 'sessions': 0, 'estimated_reclaimed_bytes': 0}
    if cfg['warm_after_days'] > 0:
        warm_res = skeletonize_sessions(
            store,
            older_than_days=cfg['warm_after_days'],
            apply=apply,
        )

    cp_res = {'applied': bool(apply), 'released_checkpoints': 0}
    if cfg['checkpoint_max_turns'] > 0 or cfg['checkpoint_retention_days'] > 0:
        cp_res = prune_file_checkpoints(
            store,
            max_turns=cfg['checkpoint_max_turns'],
            retention_days=cfg['checkpoint_retention_days'],
            apply=apply,
        )

    cold_res = {'applied': bool(apply), 'archived': [], 'skipped': []}
    if cfg['cold_archive_after_days'] > 0:
        cutoff = _utc_now() - timedelta(days=cfg['cold_archive_after_days'])
        pmap = protected_root_sessions(store)
        shielded = set().union(*pmap.values())
        cold_candidates = []
        for root_sid in _root_session_ids(store.db, include_deleted=False):
            if root_sid in shielded:
                continue
            dt = _parse_iso(_tree_last_activity(store.db, expand_session_tree(store.db, [root_sid])))
            if dt is not None and dt <= cutoff:
                cold_candidates.append(root_sid)
        if cold_candidates:
            cold_res = archive_sessions_cold(
                store,
                cold_candidates,
                archive_dir=resolved_data / 'archive',
                temp_dir=resolved_temp,
                apply=apply,
            )

    gc_res = gc_storage(
        store,
        data_dir=resolved_data,
        temp_dir=resolved_temp,
        apply=apply,
    )

    watermark_res = {
        'triggered': False,
        'reclaimed_pages': 0,
        'reclaimed_page_bytes': 0,
        'extra_sessions': 0,
        'extra_bytes': 0,
        'needs_full_vacuum': False,
        'reclaim_deferred': False,
        'remaining_free_page_bytes': 0,
        'wal_checkpoint_blocked': False,
        'pending_checkpoint_bytes': 0,
    }
    if apply and cfg['max_storage_mib'] > 0:
        cap_bytes = cfg['max_storage_mib'] * 1024 * 1024
        target_bytes = int(cap_bytes * 0.85)
        st_now = storage_status(store, data_dir=resolved_data, temp_dir=resolved_temp)
        if st_now['managed_state_bytes'] > cap_bytes:
            watermark_res['triggered'] = True
            # Phase 1: Reclaim already-free SQLite pages & run at most one bounded WAL truncate
            # BEFORE considering session degradation.
            rec_pages, rec_bytes, st_now, wal_blocked = _reclaim_freelist_for_watermark(
                store, data_dir=resolved_data, temp_dir=resolved_temp, target_bytes=target_bytes,
            )
            watermark_res['reclaimed_pages'] += rec_pages
            watermark_res['reclaimed_page_bytes'] += rec_bytes
            watermark_res['extra_bytes'] += rec_bytes
            if wal_blocked:
                watermark_res['wal_checkpoint_blocked'] = True

            def _should_stop_degrading(status_snap: dict) -> bool:
                """Stop degrading once either physical size OR logical live occupancy meets target."""
                if status_snap['managed_state_bytes'] <= target_bytes:
                    return True
                if _effective_managed_bytes(status_snap) <= target_bytes:
                    watermark_res['remaining_free_page_bytes'] = int(status_snap['free_page_bytes'])
                    watermark_res['pending_checkpoint_bytes'] = int(status_snap.get('pending_checkpoint_bytes', 0))
                    post_checkpoint_bytes = max(
                        0,
                        int(status_snap['managed_state_bytes']) - int(status_snap.get('pending_checkpoint_bytes', 0)),
                    )
                    if status_snap['auto_vacuum_mode'] != 2 and post_checkpoint_bytes > target_bytes:
                        watermark_res['needs_full_vacuum'] = True
                    else:
                        # Either per-run incremental_vacuum budget was exhausted or a concurrent reader
                        # blocked WAL truncation; logical live data is already under target, so defer
                        # physical truncation to a later pass instead of sacrificing fresh sessions.
                        watermark_res['reclaim_deferred'] = True
                    return True
                return False

            if not _should_stop_degrading(st_now):
                # Phase 2: Only when logical live occupancy still exceeds target_bytes, degrade oldest
                # eligible sessions in small steps and reclaim newly freed pages before re-checking.
                for _ in range(10):
                    if _should_stop_degrading(st_now):
                        break
                    step = skeletonize_sessions(store, older_than_days=0, max_sessions=5, apply=True)
                    if step['sessions'] == 0:
                        break
                    gc_extra = gc_storage(
                        store,
                        data_dir=resolved_data,
                        temp_dir=resolved_temp,
                        grace_seconds=0.0,
                        reclaim_pages=_WATERMARK_RECLAIM_BATCH_PAGES,
                        apply=True,
                    )
                    more_pages, more_bytes, st_now, more_wal_blocked = _reclaim_freelist_for_watermark(
                        store,
                        data_dir=resolved_data,
                        temp_dir=resolved_temp,
                        target_bytes=target_bytes,
                        skip_truncate=watermark_res['wal_checkpoint_blocked'],
                    )
                    if more_wal_blocked:
                        watermark_res['wal_checkpoint_blocked'] = True
                    watermark_res['reclaimed_pages'] += int(gc_extra.get('incremental_vacuum_pages', 0)) + more_pages
                    watermark_res['reclaimed_page_bytes'] += int(gc_extra.get('incremental_vacuum_bytes', 0)) + more_bytes
                    watermark_res['extra_sessions'] += step['sessions']
                    watermark_res['extra_bytes'] += (
                        step['estimated_reclaimed_bytes'] + gc_extra['total_reclaimable_bytes'] + more_bytes
                    )
                _should_stop_degrading(st_now)
            if st_now['managed_state_bytes'] > target_bytes:
                watermark_res['pending_checkpoint_bytes'] = int(st_now.get('pending_checkpoint_bytes', 0))

    total_reclaimed = (
        int(trash_res.get('estimated_reclaimed_bytes', 0))
        + int(trash_res.get('sandbox_bytes_removed', 0))
        + int(warm_res.get('estimated_reclaimed_bytes', 0))
        + int(sum(int(item.get('estimated_bytes', 0)) for item in cold_res.get('archived', ())))
        + int(gc_res.get('total_reclaimable_bytes', 0))
        + int(watermark_res['extra_bytes'])
    )
    return {
        'applied': bool(apply),
        'policy': cfg,
        'trash': trash_res,
        'warm': warm_res,
        'checkpoints': cp_res,
        'cold': cold_res,
        'gc': gc_res,
        'watermark': watermark_res,
        'total_reclaimed_bytes': total_reclaimed,
    }


class LifecycleMixin:
    """Thin Store facade delegating to standalone lifecycle functions."""

    def storage_status(self, *, data_dir=None, temp_dir=None) -> dict:
        return storage_status(self, data_dir=data_dir, temp_dir=temp_dir)

    def skeletonize_sessions(self, session_ids=None, **kwargs) -> dict:
        return skeletonize_sessions(self, session_ids, **kwargs)

    def purge_sessions(self, session_ids=None, **kwargs) -> dict:
        return purge_sessions(self, session_ids, **kwargs)

    def gc_storage(self, **kwargs) -> dict:
        return gc_storage(self, **kwargs)

    def run_maintenance(self, policy=None, **kwargs) -> dict:
        return run_maintenance(self, policy, **kwargs)

    def archive_sessions_cold(self, session_ids, **kwargs) -> dict:
        return archive_sessions_cold(self, session_ids, **kwargs)

    def restore_cold_session(self, bundle_path, **kwargs) -> dict:
        return restore_cold_session(self, bundle_path, **kwargs)

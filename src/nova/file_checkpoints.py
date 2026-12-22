"""Request-level workspace checkpoints. Trusted local filesystem, not a race sandbox.

Snapshots are opt-in, bounded and content addressed. No shell/git commands are
used, and user Git history/index are never touched. File recovery is deliberately
separate from conversation branching and never claims to undo external effects.
"""
from __future__ import annotations

import asyncio
import difflib
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile
import time

from nova.store.records import encode, now, uid

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS file_checkpoint_settings (workspace TEXT PRIMARY KEY, enabled INTEGER NOT NULL)",
    """CREATE TABLE IF NOT EXISTS file_checkpoints (
        id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id), run_id TEXT REFERENCES runs(id),
        phase TEXT NOT NULL, workspace TEXT NOT NULL, manifest_json TEXT NOT NULL,
        errors_json TEXT NOT NULL, created_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS file_restore_plans (
        id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id), target_id TEXT NOT NULL,
        payload_json TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'preview', created_at TEXT NOT NULL)""",
)

# Excluded before opening any file. These are scope exclusions, not errors.
EXCLUDED_DIRS = {'.git', '.hg', '.svn', 'node_modules', '.venv', 'venv', '__pycache__',
                 '.pytest_cache', '.mypy_cache', '.ruff_cache', 'target', 'dist', 'build',
                 'data', '.nova', '.ssh', '.aws', '.azure', '.gnupg', 'credentials', 'secrets'}
MAX_FILE = 8 * 1024 * 1024
MAX_TOTAL = 64 * 1024 * 1024
MAX_FILES = 10000


def excluded(name):
    name = name.lower()
    return (name in EXCLUDED_DIRS or name in {'.env', '.npmrc', '.pypirc', 'id_rsa', 'id_ed25519'}
            or name.startswith('.env.') or any(x in name for x in ('credential', 'secret', 'keychain'))
            or name.endswith(('.pem', '.key', '.p12', '.pfx', '.sqlite', '.sqlite3', '.db', '-wal', '-shm')))


def linked(path):
    return path.is_symlink() or getattr(path, 'is_junction', lambda: False)()


class FileCheckpoints:
    def __init__(self, store, protected=()):
        self.store = store
        self.objects = store.path.parent / 'file-checkpoints' / 'objects'
        self.protected = [Path(p).resolve() for p in protected if p]
        self.protected += [store.path.parent.resolve()]

    def root(self, session):
        return Path(self.store.workspace(session)).resolve(strict=True)

    def enabled(self, session):
        row = self.store.db.execute('SELECT enabled FROM file_checkpoint_settings WHERE workspace=?',
                                    (str(self.root(session)),)).fetchone()
        return bool(row and row[0])

    def configure(self, session, enabled):
        root = self.root(session)
        if any(root.is_relative_to(p) for p in self.protected):
            raise ValueError('checkpoint_workspace_protected')
        with self.store.transaction():
            self.store.db.execute('INSERT INTO file_checkpoint_settings VALUES (?,?) '
                                  'ON CONFLICT(workspace) DO UPDATE SET enabled=excluded.enabled',
                                  (str(root), int(bool(enabled))))
            self.store._event(session, None, 'file_checkpoints_configured', {'enabled': bool(enabled)})
        return self.list(session)

    def allowed(self, root, rel):
        root = Path(root).resolve()
        path = Path(rel)
        if path.is_absolute() or not path.parts or '..' in path.parts or any(excluded(p) for p in path.parts):
            return False
        current = root
        for part in path.parts:
            current = current / part
            if linked(current):
                return False
        resolved = current.resolve()
        return resolved.is_relative_to(root) and not any(resolved.is_relative_to(p) for p in self.protected)

    def put(self, data):
        from nova.atomic_io import atomic_write_bytes

        digest = hashlib.sha256(data).hexdigest()
        self.objects.mkdir(parents=True, exist_ok=True)
        target = self.objects / digest
        if linked(target):
            raise ValueError('invalid_checkpoint_object')
        if target.exists():
            if not target.is_file():
                raise ValueError('invalid_checkpoint_object')
            try:
                existing = target.read_bytes()
            except OSError:
                existing = None
            if existing is not None and len(existing) == len(data) and hashlib.sha256(existing).hexdigest() == digest:
                return digest
        # Publish completed objects only, never truncate a shared object or trust corrupt bytes.
        atomic_write_bytes(target, data, replace_fn=os.replace)
        return digest

    def blob(self, digest):
        if len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
            raise ValueError('invalid_checkpoint_object')
        target = self.objects / digest
        if linked(target) or (target.exists() and not target.is_file()):
            raise ValueError('invalid_checkpoint_object')
        data = target.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError('checkpoint_object_corrupt')
        return data

    def _scan_full(self, root):
        root = Path(root).resolve()
        manifest, errors, skipped_large, total = {}, [], [], 0

        def walk_error(exc):
            errors.append(f'scan:{getattr(exc, "filename", "?")}:{type(exc).__name__}')

        for folder, dirs, files in os.walk(root, followlinks=False, onerror=walk_error):
            base = Path(folder)
            dirs[:] = sorted(d for d in dirs if self.allowed(root, (base / d).relative_to(root)))
            for name in sorted(files):
                path = base / name
                rel = path.relative_to(root).as_posix()
                if not self.allowed(root, rel):
                    continue
                try:
                    before = path.stat()
                    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                        errors.append(f'{rel}:not_regular_or_hardlinked')
                        continue
                    # Individual oversized files (>MAX_FILE) are scope-excluded rather than
                    # invalidating recovery for the entire workspace.
                    if before.st_size > MAX_FILE:
                        skipped_large.append(rel)
                        continue
                    if total + before.st_size > MAX_TOTAL or len(manifest) >= MAX_FILES:
                        errors.append(f'{rel}:snapshot_limit')
                        continue
                    data = path.read_bytes()
                    after = path.stat()
                    if (before.st_size, before.st_mtime_ns, before.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino):
                        errors.append(f'{rel}:changed_during_snapshot')
                        continue
                    total += len(data)
                    manifest[rel] = {'hash': self.put(data), 'mode': stat.S_IMODE(after.st_mode)}
                except OSError as exc:
                    errors.append(f'{rel}:{type(exc).__name__}')
        return manifest, errors, skipped_large

    def scan(self, root):
        manifest, errors, _ = self._scan_full(root)
        return manifest, errors

    def capture(self, session, run, phase, *, manifest=None, errors=None, skipped_large=None):
        root = self.root(session)
        if manifest is None:
            files, scan_errors, skipped = self._scan_full(root)
        else:
            files = manifest
            scan_errors = list(errors or ())
            skipped = list(skipped_large or ())
        skipped = sorted(set(skipped))
        checkpoint = uid()
        with self.store.transaction():
            self.store.db.execute(
                'INSERT INTO file_checkpoints '
                '(id, session_id, run_id, phase, workspace, manifest_json, errors_json, created_at, skipped_large_json) '
                'VALUES (?,?,?,?,?,?,?,?,?)',
                (checkpoint, session, run, phase, str(root), encode(files), encode(scan_errors), now(), encode(skipped)),
            )
            payload = {'id': checkpoint, 'phase': phase, 'files': len(files), 'complete': not scan_errors}
            if skipped:
                payload['skipped_large'] = len(skipped)
            self.store._event(session, run, 'file_checkpoint', payload)
        return self.get(session, checkpoint)

    async def capture_async(self, session, run, phase):
        root = self.root(session)
        files, scan_errors, skipped = await asyncio.to_thread(self._scan_full, root)
        return self.capture(session, run, phase, manifest=files, errors=scan_errors, skipped_large=skipped)

    def get(self, session, checkpoint):
        row = self.store.db.execute('SELECT * FROM file_checkpoints WHERE id=? AND session_id=?',
                                    (checkpoint, session)).fetchone()
        if row is None:
            raise ValueError('unknown_file_checkpoint')
        result = dict(row)
        result['manifest'] = json.loads(result.pop('manifest_json'))
        result['errors'] = json.loads(result.pop('errors_json'))
        raw_skipped = result.pop('skipped_large_json', None)
        result['skipped_large'] = json.loads(raw_skipped) if raw_skipped else []
        result.setdefault('released_at', None)
        return result

    def list(self, session):
        from nova.store.capabilities import store_capabilities
        caps = store_capabilities(self.store)
        if not caps.file_checkpoints:
            return {'enabled': self.enabled(session), 'checkpoints': [],
                    'scope': '工作区内普通文件（单个 ≤8MB）；排除凭证、依赖、缓存、构建、大文件及运行数据；不撤销外部副作用'}
        rel_col = ',released_at' if caps.file_checkpoint_release else ",NULL AS released_at"
        rows = self.store.db.execute(f'SELECT id,run_id,phase,errors_json,created_at{rel_col} FROM file_checkpoints '
                                    'WHERE session_id=? ORDER BY rowid', (session,))
        items = [dict(id=r['id'], run=r['run_id'], phase=r['phase'],
                      complete=not json.loads(r['errors_json']), created_at=r['created_at'],
                      released=bool(r['released_at'])) for r in rows]
        return {'enabled': self.enabled(session), 'checkpoints': items,
                'scope': '工作区内普通文件（单个 ≤8MB）；排除凭证、依赖、缓存、构建、大文件及运行数据；不撤销外部副作用'}

    def idle(self, session):
        root = self.root(session)
        for row in self.store.db.execute("SELECT s.workspace FROM runs r JOIN sessions s ON s.id=r.session_id "
                                         "WHERE r.status IN ('running','waiting_user','waiting_approval','stopping')"):
            other = Path(row[0]).resolve()
            if root.is_relative_to(other) or other.is_relative_to(root):
                raise ValueError('workspace_has_active_run')
        if self.store.unresolved_reviews(session):
            raise ValueError('workspace_has_uncertain_effects')

    def _build_preview(self, session, checkpoint, target, root, current, errors, skipped_large):
        if errors:
            raise ValueError('current_workspace_snapshot_incomplete')
        # Latest completed snapshot is the reference for detecting manual changes.
        row = self.store.db.execute('SELECT id FROM file_checkpoints WHERE workspace=? AND errors_json=\'[]\' '
                                    'ORDER BY rowid DESC LIMIT 1', (str(root),)).fetchone()
        reference = self.get_any(row[0])['manifest'] if row else {}
        current_skipped = sorted(set(skipped_large))
        target_skipped = sorted(set(target.get('skipped_large') or ()))
        skipped_all = sorted(set(current_skipped) | set(target_skipped))
        protected_skipped = set(skipped_all)
        changes = []
        for rel in sorted(set(current) | set(target['manifest'])):
            # Paths outside MAX_FILE in either the current workspace or target checkpoint have
            # unrecorded/un-undoable state: conservatively skip rather than overwriting or deleting.
            if rel in protected_skipped:
                continue
            before, after = current.get(rel), target['manifest'].get(rel)
            if before == after:
                continue
            if not self.allowed(root, rel):
                raise ValueError('checkpoint_path_no_longer_allowed')
            a = self.blob(before['hash']) if before else b''
            b = self.blob(after['hash']) if after else b''
            try:
                diff = ''.join(difflib.unified_diff(a.decode('utf-8').splitlines(True),
                               b.decode('utf-8').splitlines(True), fromfile=rel, tofile=rel))[:16000] if len(a)+len(b) < 64000 else '[large file]'
            except UnicodeDecodeError:
                diff = '[binary file]'
            changes.append({'path': rel, 'action': 'delete' if after is None else 'create' if before is None else 'overwrite',
                            'conflict': before != reference.get(rel), 'diff': diff})
        plan = {
            'target': checkpoint,
            'current': current,
            'current_skipped_large': current_skipped,
            'target_skipped_large': target_skipped,
            'skipped_large': skipped_all,
            'changes': changes,
        }
        ident = uid()
        with self.store.transaction():
            self.store.db.execute('INSERT INTO file_restore_plans(id,session_id,target_id,payload_json,created_at) '
                                  'VALUES (?,?,?,?,?)', (ident, session, checkpoint, encode(plan), now()))
        return {'id': ident, 'target': checkpoint, 'changes': changes, 'skipped_large': skipped_all}

    def preview(self, session, checkpoint):
        self.idle(session)
        target = self.get(session, checkpoint)
        if target.get('released_at'):
            raise ValueError('checkpoint_blobs_released')
        root = self.root(session)
        if target['workspace'] != str(root) or target['errors']:
            raise ValueError('checkpoint_incomplete_or_workspace_changed')
        current, errors, skipped_large = self._scan_full(root)
        return self._build_preview(session, checkpoint, target, root, current, errors, skipped_large)

    async def preview_async(self, session, checkpoint):
        self.idle(session)
        target = self.get(session, checkpoint)
        if target.get('released_at'):
            raise ValueError('checkpoint_blobs_released')
        root = self.root(session)
        if target['workspace'] != str(root) or target['errors']:
            raise ValueError('checkpoint_incomplete_or_workspace_changed')
        current, errors, skipped_large = await asyncio.to_thread(self._scan_full, root)
        return self._build_preview(session, checkpoint, target, root, current, errors, skipped_large)

    def get_any(self, checkpoint):
        row = self.store.db.execute('SELECT session_id FROM file_checkpoints WHERE id=?', (checkpoint,)).fetchone()
        return self.get(row[0], checkpoint)

    def apply(self, session, plan_id, *, confirm_conflicts=False):
        self.idle(session)
        row = self.store.db.execute("SELECT * FROM file_restore_plans WHERE id=? AND session_id=? AND state='preview'",
                                    (plan_id, session)).fetchone()
        if row is None:
            raise ValueError('restore_plan_not_available')
        plan = json.loads(row['payload_json'])
        if (
            not isinstance(plan.get('current_skipped_large'), list)
            or not isinstance(plan.get('target_skipped_large'), list)
        ):
            raise ValueError('restore_preview_stale')
        target = self.get(session, plan['target'])
        if target.get('released_at'):
            raise ValueError('checkpoint_blobs_released')
        root = self.root(session)
        if target['workspace'] != str(root) or target['errors']:
            raise ValueError('checkpoint_incomplete_or_workspace_changed')
        current, errors, current_skipped = self._scan_full(root)
        current_skipped = sorted(set(current_skipped))
        expected_current_skipped = sorted(set(plan['current_skipped_large']))
        expected_target_skipped = sorted(set(plan['target_skipped_large']))
        actual_target_skipped = sorted(set(target.get('skipped_large') or ()))
        if (
            errors
            or current != plan['current']
            or current_skipped != expected_current_skipped
            or actual_target_skipped != expected_target_skipped
        ):
            raise ValueError('restore_preview_stale')
        if not confirm_conflicts and any(c['conflict'] for c in plan['changes']):
            raise ValueError('restore_conflicts_require_confirmation')
        current_skipped_set = set(current_skipped)
        target_skipped_set = set(actual_target_skipped) | set(expected_target_skipped)
        protected_skipped = current_skipped_set | target_skipped_set
        # Validate all objects, paths, and on-disk preconditions before changing any file.
        content = {}
        for change in plan['changes']:
            rel = change['path']
            if rel in protected_skipped:
                raise ValueError('restore_preview_stale')
            if not self.allowed(root, rel):
                raise ValueError('restore_path_denied')
            path = root / rel
            if change['action'] == 'create':
                if path.exists() or linked(path):
                    raise ValueError('restore_preview_stale')
            elif change['action'] in ('overwrite', 'delete'):
                if linked(path) or not path.is_file():
                    raise ValueError('restore_preview_stale')
                try:
                    st = path.stat()
                except OSError:
                    raise ValueError('restore_preview_stale') from None
                if st.st_size > MAX_FILE:
                    raise ValueError('restore_preview_stale')
            if rel in target['manifest']:
                content[rel] = self.blob(target['manifest'][rel]['hash'])
        undo = self.capture(session, None, 'pre_restore', manifest=current, skipped_large=current_skipped)
        completed, error = [], None
        with self.store.transaction():
            self.store.db.execute("UPDATE file_restore_plans SET state='applying' WHERE id=?", (plan_id,))
        try:
            for change in plan['changes']:
                rel = change['path']
                if not self.allowed(root, rel):
                    raise ValueError('restore_path_changed')
                path = root / rel
                if change['action'] == 'delete':
                    if linked(path) or not path.is_file() or path.stat().st_size > MAX_FILE:
                        raise ValueError('restore_path_changed')
                    path.unlink()
                else:
                    if change['action'] == 'create' and (path.exists() or linked(path)):
                        raise ValueError('restore_path_exists')
                    if change['action'] == 'overwrite':
                        if linked(path) or not path.is_file() or path.stat().st_size > MAX_FILE:
                            raise ValueError('restore_path_changed')
                    path.parent.mkdir(parents=True, exist_ok=True)
                    fd, temporary = tempfile.mkstemp(dir=path.parent)
                    try:
                        with os.fdopen(fd, 'wb') as stream:
                            stream.write(content[rel])
                            stream.flush()
                            os.fsync(stream.fileno())
                        os.chmod(temporary, target['manifest'][rel]['mode'])
                        if change['action'] == 'create' and (path.exists() or linked(path)):
                            raise ValueError('restore_path_exists')
                        os.replace(temporary, path)
                    finally:
                        if os.path.exists(temporary):
                            os.unlink(temporary)
                completed.append(rel)
        except (OSError, ValueError) as exc:
            error = type(exc).__name__ + ':' + str(exc)
        after = self.capture(session, None, 'post_restore')
        after_skipped_set = set(after.get('skipped_large') or ())
        expected_manifest = {k: v for k, v in target['manifest'].items() if k not in protected_skipped}
        actual_manifest = {k: v for k, v in after['manifest'].items() if k not in protected_skipped}
        if after['errors'] or actual_manifest != expected_manifest or after_skipped_set != current_skipped_set:
            error = error or 'restore_verification_failed'
        result = {'status': 'partial' if error else 'completed', 'error': error, 'completed': completed,
                  'undo': undo['id'], 'target': target['id']}
        with self.store.transaction():
            self.store.db.execute('UPDATE file_restore_plans SET state=? WHERE id=?', (result['status'], plan_id))
            self.store._event(session, None, 'files_restored', result)
            self.store.invalidate_file_observations(session, result)
            self.store.record_workspace_file_invalidation(session, str(root), result)
        return result

    def start(self, session, run):
        self.lifecycle(session, run, 'start')

    async def start_async(self, session, run):
        await self.lifecycle_async(session, run, 'start')

    def before_tool(self, session, run, tool, args):
        self.edit_hook(session, run, tool, args)

    def finish(self, session, run):
        self.lifecycle(session, run, 'end')

    async def finish_async(self, session, run):
        await self.lifecycle_async(session, run, 'end')

    def edit_hook(self, session, run, tool, args):
        if tool not in ('file_write', 'file_patch') or not self.enabled(session):
            return
        # Request baseline is authoritative. The hook adds provenance, not new restore points.
        path = args.get('path', '')
        root = self.root(session)
        candidate = Path(path)
        candidate = candidate if candidate.is_absolute() else root / candidate
        try:
            rel = candidate.relative_to(root).as_posix()
        except ValueError:
            return
        if self.allowed(root, rel):
            with self.store.transaction():
                self.store._event(session, run, 'file_edit_tracked', {'path': rel, 'tool': tool})

    def lifecycle(self, session, run, phase):
        try:
            if not self.enabled(session):
                return
            self.capture(session, run, phase)
        except Exception as exc:
            with self.store.transaction():
                self.store._event(session, run, 'file_checkpoint_failed', {'phase': phase, 'error': type(exc).__name__})

    async def lifecycle_async(self, session, run, phase):
        try:
            if not self.enabled(session):
                return
            await self.capture_async(session, run, phase)
        except Exception as exc:
            with self.store.transaction():
                self.store._event(session, run, 'file_checkpoint_failed', {'phase': phase, 'error': type(exc).__name__})

    def gc_objects(self, *, apply=False, grace_seconds=0, data_dir=None, _cold_refs=None):
        """Report (and with apply=True, remove) unreferenced content-addressed checkpoint blobs."""
        from nova.store.capabilities import store_capabilities
        from nova.store.cold_archive import scan_managed_cold_archives
        caps = store_capabilities(self.store)
        caps.require_lifecycle_maintenance('records gc-checkpoints')
        cold_refs = _cold_refs if _cold_refs is not None else scan_managed_cold_archives(self.store, data_dir=data_dir)
        if apply and cold_refs.has_unreadable:
            cold_refs.require_verified_for_gc('records gc-checkpoints')
        if apply:
            active = self.store.db.execute(
                "SELECT 1 FROM runs WHERE status IN ('running','waiting_user','waiting_approval','stopping') LIMIT 1"
            ).fetchone()
            if active is not None:
                raise ValueError('checkpoint_gc_active_run')
        referenced = set(cold_refs.checkpoint_objects)
        if caps.file_checkpoints:
            query = (
                'SELECT manifest_json FROM file_checkpoints WHERE released_at IS NULL'
                if caps.file_checkpoint_release else
                'SELECT manifest_json FROM file_checkpoints'
            )
            for row in self.store.db.execute(query):
                try:
                    manifest = json.loads(row[0])
                except (ValueError, TypeError):
                    continue
                if isinstance(manifest, dict):
                    for entry in manifest.values():
                        if isinstance(entry, dict) and isinstance(entry.get('hash'), str):
                            referenced.add(entry['hash'])
        if caps.file_restore_plans:
            for row in self.store.db.execute(
                "SELECT payload_json FROM file_restore_plans WHERE state IN ('preview','applying')"
            ):
                try:
                    payload = json.loads(row[0])
                except (ValueError, TypeError):
                    continue
                current = payload.get('current') if isinstance(payload, dict) else None
                if isinstance(current, dict):
                    for entry in current.values():
                        if isinstance(entry, dict) and isinstance(entry.get('hash'), str):
                            referenced.add(entry['hash'])
        total_objects = 0
        total_bytes = 0
        orphan_objects = 0
        orphan_bytes = 0
        removed_objects = 0
        removed_bytes = 0
        cutoff_mtime = time.time() - max(0, float(grace_seconds))
        blocked = cold_refs.has_unreadable
        if self.objects.is_dir():
            for entry in sorted(self.objects.iterdir()):
                name = entry.name
                if len(name) != 64 or any(c not in '0123456789abcdef' for c in name):
                    continue
                try:
                    st = entry.lstat()
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                total_objects += 1
                total_bytes += st.st_size
                if not blocked and name not in referenced and (grace_seconds <= 0 or st.st_mtime < cutoff_mtime):
                    orphan_objects += 1
                    orphan_bytes += st.st_size
                    if apply:
                        try:
                            entry.unlink()
                            removed_objects += 1
                            removed_bytes += st.st_size
                        except OSError:
                            pass
        return {
            'applied': bool(apply),
            'objects_dir': str(self.objects),
            'referenced_hashes': len(referenced),
            'total_objects': total_objects,
            'total_bytes': total_bytes,
            'orphan_objects': orphan_objects,
            'orphan_bytes': orphan_bytes,
            'removed_objects': removed_objects,
            'removed_bytes': removed_bytes,
            'protected_v1_archives': len(cold_refs.v1_bundles),
            'archive_protection_blocked': blocked,
            'unreadable_cold_archives': list(cold_refs.unreadable_bundles),
        }

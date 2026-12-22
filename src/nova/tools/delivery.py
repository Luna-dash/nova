"""Bounded read-only file observations, not task/content acceptance."""
import hashlib
import threading
import stat
from datetime import datetime, timezone

from nova.tools.workspace import Workspace, ReadError


def verify_files(paths, ctx, denied_paths=(), stopped=None):
    stopped = stopped or threading.Event()
    reader = None
    root_error = None
    if paths:
        try:
            reader = Workspace(ctx, denied_paths, stopped)
        except ReadError as exc:
            root_error = str(exc)
    rows = []
    remaining = 16 * 1024 * 1024
    for raw in paths:
        raw = raw.get('path', '') if isinstance(raw, dict) else raw
        row = {'path': raw}
        try:
            if root_error:
                raise ReadError(root_error)
            reader.check()
            path = reader.target(raw, allow_missing=True)
            before = path.stat()
            if not stat.S_ISREG(before.st_mode):
                raise ReadError('not_regular_file')
            if before.st_size > remaining:
                raise ReadError('byte_budget_exceeded')
            with path.open('rb') as stream:
                digest = hashlib.sha256()
                count = 0
                while True:
                    reader.check()
                    chunk = stream.read(min(65536, remaining + 1))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    if remaining < 0:
                        raise ReadError('byte_budget_exceeded')
                    count += len(chunk)
                    digest.update(chunk)
                after = path.stat()
                if (before.st_size, before.st_mtime_ns, before.st_ino) != (
                        after.st_size, after.st_mtime_ns, after.st_ino) or count != after.st_size:
                    raise ReadError('changed_during_read')
            row.update(status='observed', bytes=count, sha256=digest.hexdigest())
        except FileNotFoundError:
            row.update(status='missing')
        except (ReadError, OSError, ValueError) as exc:
            row.update(status='unverified', reason=str(exc) if isinstance(exc, ReadError) else 'io_error')
        rows.append(row)
    return {'status': ('files_observed' if rows and all(r['status'] == 'observed' for r in rows)
                       else 'incomplete' if rows else 'not_requested'),
            'observed_at': datetime.now(timezone.utc).isoformat(), 'files': rows,
            'scope': 'File existence and bytes at observation time only. Not content correctness, '
                     'test acceptance or task completion; later changes invalidate this observation.'}

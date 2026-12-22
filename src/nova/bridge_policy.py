"""Shared policy and delegation-routing helpers for DesktopBridge and Portal layers."""
from __future__ import annotations

from collections import OrderedDict
from pathlib import Path


def bridge_path_policy(args) -> tuple[tuple[Path, ...], list, str, tuple[str, ...]]:
    """Return (protected_paths, denied_paths, file_scope, trusted_paths) from bridge args."""
    from nova.capabilities import RuntimeCapabilities

    caps = RuntimeCapabilities.from_namespace(args)
    return caps.protected_paths, list(caps.denied_paths), caps.file_scope, caps.trusted_paths


class DelegationParentCache:
    """Bounded LRU cache resolving child delegation sessions to their parent session ID."""

    def __init__(self, store, *, max_entries: int = 2048):
        self._store = store
        self._max_entries = max(16, int(max_entries))
        self._cache: OrderedDict[str, str | None] = OrderedDict()

    def parent_for(self, session_id: str) -> str | None:
        if session_id in self._cache:
            self._cache.move_to_end(session_id)
            return self._cache[session_id]
        db = getattr(self._store, 'db', None)
        if db is None:
            return None
        row = db.execute(
            'SELECT r.session_id FROM delegations d JOIN runs r ON r.id=d.origin_run_id '
            'WHERE d.child_session_id=? LIMIT 1',
            (session_id,),
        ).fetchone()
        parent_id = row['session_id'] if row else None
        self._cache[session_id] = parent_id
        if len(self._cache) > self._max_entries:
            self._cache.popitem(last=False)
        return parent_id

    def is_child(self, session_id: str) -> bool:
        return self.parent_for(session_id) is not None

    def invalidate(self, session_id: str) -> None:
        self._cache.pop(session_id, None)

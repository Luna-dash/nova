"""SQL helpers for selecting the same session rows during export and purge."""
from __future__ import annotations


def _table_exists(db, name: str) -> bool:
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _table_columns(db, name: str) -> set[str]:
    return {row[1] for row in db.execute(f'PRAGMA table_info("{name}")')}


def _placeholders(items) -> str:
    return ','.join('?' for _ in items)


def _collect_run_ids(db, session_ids: list[str]) -> list[str]:
    if not session_ids:
        return []
    ph = _placeholders(session_ids)
    return [r[0] for r in db.execute(f'SELECT id FROM runs WHERE session_id IN ({ph})', tuple(session_ids))]


def _collect_step_ids(db, run_ids: list[str]) -> list[str]:
    if not run_ids:
        return []
    ph = _placeholders(run_ids)
    return [r[0] for r in db.execute(f'SELECT id FROM steps WHERE run_id IN ({ph})', tuple(run_ids))]


def _collect_delegation_ids(db, session_ids: list[str], run_ids: list[str]) -> list[str]:
    if not session_ids and not run_ids:
        return []
    found = set()
    if session_ids:
        ph = _placeholders(session_ids)
        for r in db.execute(f'SELECT id FROM delegations WHERE child_session_id IN ({ph})', tuple(session_ids)):
            found.add(r[0])
    if run_ids:
        ph = _placeholders(run_ids)
        for r in db.execute(
            f'SELECT id FROM delegations WHERE origin_run_id IN ({ph}) OR root_run_id IN ({ph})',
            (*run_ids, *run_ids),
        ):
            found.add(r[0])
    return sorted(found)

"""Reference solution for long-repo-refactor (final Turn-2 state)."""
from __future__ import annotations

import sys
from pathlib import Path

DEDUPE_PY = '''"""Canonical SHA-256 idempotency key derivation."""
from __future__ import annotations

from hashlib import sha256
import json
from typing import Any


def compute_dedupe_key(namespace: str, kind: str, payload: Any) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    raw = f"{namespace}:{kind}:{canonical}".encode("utf-8")
    return sha256(raw).hexdigest()[:24]
'''

BACKOFF_PY = '''"""Deterministic exponential backoff in milliseconds."""
from __future__ import annotations

from .config import DEFAULT_BASE_DELAY_MS, DEFAULT_MAX_DELAY_MS


def next_backoff_ms(attempt: int, base_delay_ms: int = DEFAULT_BASE_DELAY_MS,
                    max_delay_ms: int = DEFAULT_MAX_DELAY_MS) -> int:
    if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1:
        raise ValueError("attempt must be an integer >= 1")
    return min(max_delay_ms, base_delay_ms * (2 ** (attempt - 1)))
'''

SERIALIZER_PY = '''"""UTC ISO-8601 timestamp normalization helpers."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone


def normalize_utc(value: str | datetime | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def advance_utc(now_dt: datetime, delay_ms: int) -> str:
    base = now_dt if now_dt.tzinfo is not None else now_dt.replace(tzinfo=timezone.utc)
    target = base.astimezone(timezone.utc) + timedelta(milliseconds=delay_ms)
    if target.microsecond > 0:
        target = target.replace(microsecond=0) + timedelta(seconds=1)
    return target.strftime("%Y-%m-%dT%H:%M:%SZ")
'''

JOURNAL_PY = '''"""v2 persistent journal with v1 migration and compact() terminal idempotency retention."""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
import uuid

from .config import DEFAULT_MAX_ATTEMPTS, SCHEMA_VERSION_V2
from .dedupe import compute_dedupe_key
from .models import JobRecord
from .serializer import normalize_utc


class Journal:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.jobs: dict[str, JobRecord] = {}
        self.duplicates_rejected: int = 0

    @classmethod
    def load(cls, path: Path) -> "Journal":
        inst = cls(path)
        if not inst.path.is_file():
            return inst
        data = json.loads(inst.path.read_text(encoding="utf-8"))
        inst.duplicates_rejected = int(data.get("duplicates_rejected", 0) or 0)
        for raw in data.get("jobs", ()):
            payload = dict(raw.get("payload") or {})
            ns = str(raw["namespace"])
            kind = str(raw["kind"])
            dkey = str(raw.get("dedupe_key") or "").strip() or compute_dedupe_key(ns, kind, payload)
            attempts = int(raw.get("attempts", 0))
            max_attempts = int(raw.get("max_attempts", DEFAULT_MAX_ATTEMPTS))
            status = str(raw.get("status", "pending"))
            created_utc = normalize_utc(raw.get("created_utc") or raw.get("created_at")) or ""
            next_run_utc = normalize_utc(raw.get("next_run_utc") or raw.get("next_run_at"))
            last_err = raw.get("last_error_code")
            if last_err is None:
                last_err = raw.get("last_error")
            if status == "failed":
                if attempts >= max_attempts:
                    status = "dead_letter"
                    next_run_utc = None
                else:
                    status = "pending"
            elif status in ("completed", "dead_letter"):
                next_run_utc = None
            job = JobRecord(
                job_id=str(raw["job_id"]),
                namespace=ns,
                kind=kind,
                payload=payload,
                dedupe_key=dkey,
                status=status,
                attempts=attempts,
                max_attempts=max_attempts,
                created_utc=created_utc,
                next_run_utc=next_run_utc,
                last_error_code=str(last_err) if last_err is not None else None,
                meta=dict(raw.get("meta") or {}),
            )
            inst.jobs[job.job_id] = job
        return inst

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": SCHEMA_VERSION_V2,
            "duplicates_rejected": self.duplicates_rejected,
            "jobs": [asdict(j) for j in self.jobs.values()],
        }
        self.path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\\n", encoding="utf-8")

    def enqueue(self, namespace: str, kind: str, payload: dict, *,
                max_attempts: int = DEFAULT_MAX_ATTEMPTS,
                now: datetime | None = None,
                job_id: str | None = None) -> tuple[JobRecord, bool]:
        dkey = compute_dedupe_key(namespace, kind, payload)
        for existing in self.jobs.values():
            if existing.dedupe_key == dkey:
                self.duplicates_rejected += 1
                self.save()
                return existing, True
        now_dt = now if now is not None else datetime.now(timezone.utc)
        ts = normalize_utc(now_dt) or ""
        job = JobRecord(
            job_id=job_id or f"job-{uuid.uuid4().hex[:10]}",
            namespace=namespace,
            kind=kind,
            payload=dict(payload),
            dedupe_key=dkey,
            status="pending",
            attempts=0,
            max_attempts=max_attempts,
            created_utc=ts,
            next_run_utc=ts,
        )
        self.jobs[job.job_id] = job
        self.save()
        return job, False

    def compact(self) -> None:
        for job in self.jobs.values():
            if job.status in ("completed", "dead_letter"):
                job.meta = {}
                job.next_run_utc = None
        self.save()

    def stats(self) -> dict[str, int]:
        counts = {"pending": 0, "running": 0, "completed": 0, "dead_letter": 0}
        for job in self.jobs.values():
            if job.status in counts:
                counts[job.status] += 1
        return {
            "schema_version": SCHEMA_VERSION_V2,
            **counts,
            "duplicates_rejected": self.duplicates_rejected,
        }
'''

RUNNER_PY = '''"""v2 queue runner with exponential backoff and dead_letter transitions."""
from __future__ import annotations

from datetime import datetime, timezone

from .backoff import next_backoff_ms
from .config import DEFAULT_BASE_DELAY_MS, DEFAULT_MAX_DELAY_MS
from .journal import Journal
from .models import JobRecord
from .serializer import advance_utc, normalize_utc


class QueueRunner:
    def __init__(self, journal: Journal, *,
                 base_delay_ms: int = DEFAULT_BASE_DELAY_MS,
                 max_delay_ms: int = DEFAULT_MAX_DELAY_MS):
        self.journal = journal
        self.base_delay_ms = base_delay_ms
        self.max_delay_ms = max_delay_ms

    def run_next(self, handler, *, now: datetime | None = None) -> JobRecord | None:
        now_dt = now if now is not None else datetime.now(timezone.utc)
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=timezone.utc)
        now_str = normalize_utc(now_dt) or ""
        due = [
            j for j in self.journal.jobs.values()
            if j.status == "pending" and (j.next_run_utc is None or j.next_run_utc <= now_str)
        ]
        if not due:
            return None
        due.sort(key=lambda j: (j.next_run_utc or "", j.created_utc, j.job_id))
        job = due[0]
        job.status = "running"
        try:
            handler(job)
        except Exception as exc:
            job.attempts += 1
            code = getattr(exc, "code", None)
            job.last_error_code = str(code) if isinstance(code, str) and code else type(exc).__name__
            if job.attempts >= job.max_attempts:
                job.status = "dead_letter"
                job.next_run_utc = None
            else:
                job.status = "pending"
                delay = next_backoff_ms(job.attempts, self.base_delay_ms, self.max_delay_ms)
                job.next_run_utc = advance_utc(now_dt, delay)
            self.journal.save()
            return job
        job.attempts += 1
        job.status = "completed"
        job.next_run_utc = None
        job.last_error_code = None
        self.journal.save()
        return job
'''

CLI_PY = '''"""Command-line entrypoint for taskqueue (list + stats --json)."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .journal import Journal


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="taskqueue")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_ls = sub.add_parser("list")
    p_ls.add_argument("--journal", type=Path, required=True)
    p_st = sub.add_parser("stats")
    p_st.add_argument("--journal", type=Path, required=True)
    p_st.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    journal = Journal.load(args.journal)
    if args.cmd == "list":
        print(json.dumps([j.job_id for j in journal.jobs.values()]))
        return 0
    if args.cmd == "stats":
        print(json.dumps(journal.stats(), ensure_ascii=False))
        return 0
    return 1
'''


def main() -> None:
    ws = Path(sys.argv[1]).resolve()
    pkg = ws / "taskqueue"
    (pkg / "dedupe.py").write_text(DEDUPE_PY, encoding="utf-8")
    (pkg / "backoff.py").write_text(BACKOFF_PY, encoding="utf-8")
    (pkg / "serializer.py").write_text(SERIALIZER_PY, encoding="utf-8")
    (pkg / "journal.py").write_text(JOURNAL_PY, encoding="utf-8")
    (pkg / "runner.py").write_text(RUNNER_PY, encoding="utf-8")
    (pkg / "cli.py").write_text(CLI_PY, encoding="utf-8")


if __name__ == "__main__":
    main()

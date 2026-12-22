"""Deterministic workspace generator for long-repo-refactor (~105 KB 9-module package + RFC + archive)."""
from __future__ import annotations

from hashlib import sha256
import json
import sys
from pathlib import Path

GOLDEN_V1 = {
    "schema_version": 1,
    "jobs": [
        {
            "job_id": "job-legacy-001",
            "namespace": "billing",
            "kind": "invoice.sync",
            "payload": {"invoice_id": "INV-100", "region": "eu"},
            "status": "pending",
            "attempts": 0,
            "max_attempts": 3,
            "created_at": "2026-03-01 08:30:00",
            "next_run_at": "2026-03-01 08:30:00",
            "last_error": None,
        },
        {
            "job_id": "job-legacy-002",
            "namespace": "billing",
            "kind": "invoice.sync",
            "payload": {"region": "us", "invoice_id": "INV-101"},
            "status": "completed",
            "attempts": 1,
            "max_attempts": 3,
            "created_at": "2026-03-01T09:00:00",
            "next_run_at": None,
            "last_error": None,
        },
        {
            "job_id": "job-legacy-003",
            "namespace": "notify",
            "kind": "webhook.push",
            "payload": {"endpoint": "hook-a", "seq": 7},
            "status": "failed",
            "attempts": 3,
            "max_attempts": 3,
            "created_at": "2026-03-01T10:15:30+02:00",
            "next_run_at": "2026-03-01T10:20:00+02:00",
            "last_error": "UPSTREAM_502",
        },
        {
            "job_id": "job-legacy-004",
            "namespace": "notify",
            "kind": "webhook.push",
            "payload": {"endpoint": "hook-b", "seq": 8},
            "status": "failed",
            "attempts": 1,
            "max_attempts": 4,
            "created_at": "2026-03-01 11:00:00",
            "next_run_at": "2026-03-01 11:05:00",
            "last_error": "TimeoutError",
        },
    ],
}


def _write_package(ws: Path) -> None:
    pkg = ws / "taskqueue"
    pkg.mkdir(parents=True, exist_ok=True)

    (pkg / "__init__.py").write_text(
        '"""Legacy v1 taskqueue package awaiting v2 RFC migration."""\n'
        'from .dedupe import compute_dedupe_key\n'
        'from .backoff import next_backoff_ms\n'
        'from .models import JobRecord\n'
        'from .journal import Journal\n'
        'from .runner import QueueRunner\n\n'
        '__all__ = ["JobRecord", "Journal", "QueueRunner", "compute_dedupe_key", "next_backoff_ms"]\n',
        encoding="utf-8",
    )

    (pkg / "__main__.py").write_text(
        'from .cli import main\n\nif __name__ == "__main__":\n    raise SystemExit(main())\n',
        encoding="utf-8",
    )

    (pkg / "config.py").write_text(
        '"""Default queue constants."""\n'
        'SCHEMA_VERSION_V1 = 1\n'
        'SCHEMA_VERSION_V2 = 2\n'
        'DEFAULT_BASE_DELAY_MS = 200\n'
        'DEFAULT_MAX_DELAY_MS = 10_000\n'
        'DEFAULT_MAX_ATTEMPTS = 3\n',
        encoding="utf-8",
    )

    (pkg / "models.py").write_text(
        '"""Legacy v1 job model (naive strings, missing v2 UTC normalization)."""\n'
        'from dataclasses import dataclass, field\n'
        'from typing import Any\n\n\n'
        '@dataclass\n'
        'class JobRecord:\n'
        '    job_id: str\n'
        '    namespace: str\n'
        '    kind: str\n'
        '    payload: dict[str, Any]\n'
        '    dedupe_key: str = ""\n'
        '    status: str = "pending"\n'
        '    attempts: int = 0\n'
        '    max_attempts: int = 3\n'
        '    created_utc: str = ""\n'
        '    next_run_utc: str | None = None\n'
        '    last_error_code: str | None = None\n'
        '    meta: dict[str, Any] = field(default_factory=dict)\n',
        encoding="utf-8",
    )

    (pkg / "dedupe.py").write_text(
        '"""Legacy dedupe key (BUG: uses repr(payload) which is order-sensitive and unstable)."""\n'
        'from hashlib import md5\n\n\n'
        'def compute_dedupe_key(namespace: str, kind: str, payload: dict) -> str:\n'
        '    raw = f"{namespace}:{kind}:{payload!r}".encode("utf-8")\n'
        '    return md5(raw).hexdigest()[:16]\n',
        encoding="utf-8",
    )

    (pkg / "backoff.py").write_text(
        '"""Legacy backoff calculation (BUG: linear instead of exponential, accepts 0/negatives)."""\n'
        'from .config import DEFAULT_BASE_DELAY_MS, DEFAULT_MAX_DELAY_MS\n\n\n'
        'def next_backoff_ms(attempt: int, base_delay_ms: int = DEFAULT_BASE_DELAY_MS,\n'
        '                    max_delay_ms: int = DEFAULT_MAX_DELAY_MS) -> int:\n'
        '    return min(max_delay_ms, base_delay_ms * max(1, attempt))\n',
        encoding="utf-8",
    )

    (pkg / "serializer.py").write_text(
        '"""Legacy v1 JSON helpers (incomplete UTC handling)."""\n'
        'from datetime import datetime, timezone\n\n\n'
        'def normalize_utc(value: str | datetime | None) -> str | None:\n'
        '    if value is None:\n'
        '        return None\n'
        '    if isinstance(value, datetime):\n'
        '        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)\n'
        '        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")\n'
        '    return str(value)\n',
        encoding="utf-8",
    )

    (pkg / "journal.py").write_text(
        '"""Legacy file-backed queue journal."""\n'
        'from __future__ import annotations\n\n'
        'from datetime import datetime, timezone\n'
        'import json\n'
        'from pathlib import Path\n'
        'import uuid\n\n'
        'from .config import DEFAULT_MAX_ATTEMPTS, SCHEMA_VERSION_V1\n'
        'from .dedupe import compute_dedupe_key\n'
        'from .models import JobRecord\n\n\n'
        'class Journal:\n'
        '    def __init__(self, path: Path):\n'
        '        self.path = Path(path)\n'
        '        self.jobs: dict[str, JobRecord] = {}\n'
        '        self.duplicates_rejected: int = 0\n\n'
        '    @classmethod\n'
        '    def load(cls, path: Path) -> "Journal":\n'
        '        inst = cls(path)\n'
        '        if not inst.path.is_file():\n'
        '            return inst\n'
        '        data = json.loads(inst.path.read_text(encoding="utf-8"))\n'
        '        for raw in data.get("jobs", ()):\n'
        '            job = JobRecord(\n'
        '                job_id=raw["job_id"],\n'
        '                namespace=raw["namespace"],\n'
        '                kind=raw["kind"],\n'
        '                payload=dict(raw.get("payload") or {}),\n'
        '                dedupe_key=raw.get("dedupe_key") or "",\n'
        '                status=raw.get("status", "pending"),\n'
        '                attempts=int(raw.get("attempts", 0)),\n'
        '                max_attempts=int(raw.get("max_attempts", DEFAULT_MAX_ATTEMPTS)),\n'
        '                created_utc=raw.get("created_utc") or raw.get("created_at") or "",\n'
        '                next_run_utc=raw.get("next_run_utc") or raw.get("next_run_at"),\n'
        '                last_error_code=raw.get("last_error_code") or raw.get("last_error"),\n'
        '            )\n'
        '            inst.jobs[job.job_id] = job\n'
        '        return inst\n\n'
        '    def save(self) -> None:\n'
        '        self.path.parent.mkdir(parents=True, exist_ok=True)\n'
        '        payload = {\n'
        '            "schema_version": SCHEMA_VERSION_V1,\n'
        '            "jobs": [vars(j) for j in self.jobs.values()],\n'
        '        }\n'
        '        self.path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\\n", encoding="utf-8")\n\n'
        '    def enqueue(self, namespace: str, kind: str, payload: dict, *,\n'
        '                max_attempts: int = DEFAULT_MAX_ATTEMPTS,\n'
        '                now: datetime | None = None,\n'
        '                job_id: str | None = None) -> tuple[JobRecord, bool]:\n'
        '        now_dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)\n'
        '        ts = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")\n'
        '        dkey = compute_dedupe_key(namespace, kind, payload)\n'
        '        job = JobRecord(\n'
        '            job_id=job_id or f"job-{uuid.uuid4().hex[:10]}",\n'
        '            namespace=namespace,\n'
        '            kind=kind,\n'
        '            payload=dict(payload),\n'
        '            dedupe_key=dkey,\n'
        '            status="pending",\n'
        '            attempts=0,\n'
        '            max_attempts=max_attempts,\n'
        '            created_utc=ts,\n'
        '            next_run_utc=ts,\n'
        '        )\n'
        '        self.jobs[job.job_id] = job\n'
        '        self.save()\n'
        '        return job, False\n\n'
        '    def compact(self) -> None:\n'
        '        self.jobs = {jid: j for jid, j in self.jobs.items() if j.status in ("pending", "running")}\n'
        '        self.save()\n',
        encoding="utf-8",
    )

    (pkg / "runner.py").write_text(
        '"""Legacy runner (BUG: marks failed instead of pending/dead_letter and ignores backoff)."""\n'
        'from __future__ import annotations\n\n'
        'from datetime import datetime, timezone\n\n'
        'from .journal import Journal\n'
        'from .models import JobRecord\n\n\n'
        'class QueueRunner:\n'
        '    def __init__(self, journal: Journal, *, base_delay_ms: int = 200, max_delay_ms: int = 10_000):\n'
        '        self.journal = journal\n'
        '        self.base_delay_ms = base_delay_ms\n'
        '        self.max_delay_ms = max_delay_ms\n\n'
        '    def run_next(self, handler, *, now: datetime | None = None) -> JobRecord | None:\n'
        '        now_dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)\n'
        '        now_str = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")\n'
        '        due = [\n'
        '            j for j in self.journal.jobs.values()\n'
        '            if j.status == "pending" and (j.next_run_utc is None or j.next_run_utc <= now_str)\n'
        '        ]\n'
        '        if not due:\n'
        '            return None\n'
        '        due.sort(key=lambda j: (j.next_run_utc or "", j.created_utc, j.job_id))\n'
        '        job = due[0]\n'
        '        job.status = "running"\n'
        '        try:\n'
        '            handler(job)\n'
        '        except Exception as exc:\n'
        '            job.attempts += 1\n'
        '            job.status = "failed"\n'
        '            job.last_error_code = str(exc)\n'
        '            self.journal.save()\n'
        '            return job\n'
        '        job.attempts += 1\n'
        '        job.status = "completed"\n'
        '        job.next_run_utc = None\n'
        '        job.last_error_code = None\n'
        '        self.journal.save()\n'
        '        return job\n',
        encoding="utf-8",
    )

    (pkg / "cli.py").write_text(
        '"""Command-line entrypoint for taskqueue."""\n'
        'from __future__ import annotations\n\n'
        'import argparse\n'
        'import json\n'
        'from pathlib import Path\n\n'
        'from .journal import Journal\n\n\n'
        'def main(argv: list[str] | None = None) -> int:\n'
        '    parser = argparse.ArgumentParser(prog="taskqueue")\n'
        '    sub = parser.add_subparsers(dest="cmd", required=True)\n'
        '    p_ls = sub.add_parser("list")\n'
        '    p_ls.add_argument("--journal", type=Path, required=True)\n'
        '    args = parser.parse_args(argv)\n'
        '    if args.cmd == "list":\n'
        '        journal = Journal.load(args.journal)\n'
        '        print(json.dumps([j.job_id for j in journal.jobs.values()]))\n'
        '        return 0\n'
        '    return 1\n',
        encoding="utf-8",
    )


def _write_docs_and_tests(ws: Path) -> None:
    docs = ws / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    rfc = """# taskqueue v1 → v2 迁移技术规范（MIGRATION_RFC.md）

## 1. 背景与目标
`taskqueue` 是宿主内部的轻量持久化作业日志队列。v1 版本存在四类线上故障：
1. `dedupe.py` 使用 `repr(payload)` + MD5，导致跨进程或键序不同时幂等失效；
2. `serializer.py` 与 `journal.py` 未统一将朴素时间戳（默认视为 UTC）及带偏移的 ISO 时间戳（如 `+02:00`）转换为标准 UTC `"YYYY-MM-DDTHH:MM:SSZ"`；
3. `runner.py` 首次抛错即将状态置为 `"failed"`，没有结合 `backoff.py` 推进 `next_run_utc` 重试，也没有在耗尽 `max_attempts` 时转入 `"dead_letter"`；
4. `journal.py` 缺乏重复入队拦截与 `compact()` 终态幂等墓碑保护。

## 2. 详细契约

### 2.1 时间戳标准化（`serializer.normalize_utc`）
- 输入支持 `None`、`datetime`（无 `tzinfo` 时按 UTC 解释）以及以下字符串格式：
  - `"YYYY-MM-DD HH:MM:SS"`（无时区，按 UTC 解释）
  - `"YYYY-MM-DDTHH:MM:SS"`（无时区，按 UTC 解释）
  - `"YYYY-MM-DDTHH:MM:SSZ"` 或带偏移量如 `"2026-03-01T10:15:30+02:00"`（换算到 UTC，如 `"2026-03-01T08:15:30Z"`）
- 输出统一为 `"YYYY-MM-DDTHH:MM:SSZ"`（精确到秒）；输入为 `None` 或空字符串时返回 `None`。

### 2.2 规范化幂等键（`dedupe.compute_dedupe_key`）
- 签名：`compute_dedupe_key(namespace: str, kind: str, payload: dict) -> str`
- `canonical_json = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))`
- 返回 `hashlib.sha256(f"{namespace}:{kind}:{canonical_json}".encode("utf-8")).hexdigest()[:24]`。

### 2.3 v1 快照向下兼容（`Journal.load` 与 `Journal.save`）
- `Journal.save()` 始终写出 `"schema_version": 2` 以及 `"duplicates_rejected": int`。
- `Journal.load(path)` 读取 `schema_version == 1`（如 `tests/golden_v1.json`）或 `schema_version == 2` 时：
  - 若记录缺少非空 `dedupe_key`，自动用 `compute_dedupe_key(namespace, kind, payload)` 补齐；
  - `created_utc`（兼容 v1 `created_at`）与 `next_run_utc`（兼容 v1 `next_run_at`）全部通过 `normalize_utc` 标准化；
  - v1 中 `status == "failed"` 的历史记录：
    - 若 `attempts >= max_attempts`，状态迁移为 `"dead_letter"` 且 `next_run_utc = None`；
    - 若 `attempts < max_attempts`，状态迁移为可继续重试的 `"pending"`（保留标准化后的 `next_run_utc`）；
  - `last_error_code` 兼容读取 v1 的 `last_error`。

### 2.4 幂等入队与 `compact()` 终态墓碑（`Journal.enqueue` & `Journal.compact`）
- 当队列中已存在相同 `dedupe_key` 的作业（含 `pending`、`running`、`completed`、`dead_letter`）时：
  - 拒绝重复创建新作业，递增 `self.duplicates_rejected += 1`，立即持久化 `save()`，并返回 `(existing_job, True)`；
  - 若不存在相同 `dedupe_key`，创建新 `pending` 作业，持久化并返回 `(new_job, False)`。
- `compact()` 可清理终态记录上的冗余 `meta` 字典，但必须保留 `completed` 与 `dead_letter` 作业本身（或完整终态信息与 `dedupe_key`）及 `duplicates_rejected` 计数，使得 `compact()` 后重新 `Journal.load(path)` 仍保持幂等拦截与准确的终态统计计数。

### 2.5 指数退避与死信（`backoff.next_backoff_ms` & `QueueRunner.run_next`）
- `next_backoff_ms(attempt: int, base_delay_ms: int = 200, max_delay_ms: int = 10000) -> int`：
  - `isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1` 时抛出 `ValueError`；
  - 返回 `min(max_delay_ms, base_delay_ms * (2 ** (attempt - 1)))`。
- `QueueRunner.run_next(handler, *, now: datetime | None = None)`：
  - 仅挑选 `status == "pending"` 且 `next_run_utc <= now_utc_str` 的到期作业（按 `(next_run_utc or "", created_utc, job_id)` 升序）；
  - 成功时：`job.attempts += 1`、`job.status = "completed"`、`job.next_run_utc = None`、`job.last_error_code = None`；
  - 抛异常 `exc` 时：`job.attempts += 1`，提取错误码 `code = getattr(exc, "code", None)`，若非空字符串则 `job.last_error_code = str(code)`，否则 `job.last_error_code = type(exc).__name__`：
    - 若 `job.attempts >= job.max_attempts`：`job.status = "dead_letter"`，`job.next_run_utc = None`；
    - 否则：`job.status = "pending"`，计算 `delay_ms = next_backoff_ms(job.attempts, self.base_delay_ms, self.max_delay_ms)`，将 `now_dt + timedelta(milliseconds=delay_ms)`（若带正微秒余数则向上进位到下一整秒）格式化为 UTC `"YYYY-MM-DDTHH:MM:SSZ"` 赋给 `job.next_run_utc`。
"""
    archive_lines = [
        "# 历史线上故障回放与队列审计档案（LEGACY_INCIDENT_ARCHIVE.md）\n",
        "本档案汇总了 v1 时期 220 起跨时区调度、重试风暴与日志压缩重放样本，供迁移核对参考：\n",
    ]
    for idx in range(1, 230):
        archive_lines.append(
            f"## 样本 INC-2025-{idx:04d}\n"
            f"- 命名空间：`ns_{(idx % 9) + 1:02d}` | 作业类型：`sync.shard_{(idx % 14) + 1:02d}`\n"
            f"- 现场摘要：网关节点在本地时区 `+0{(idx % 8) + 1}:00` 写入朴素时间戳，压缩任务执行后重放请求触发二次扣款，"
            f"审计指纹 `{sha256(f'inc-{idx}'.encode()).hexdigest()}`，验证结论为必须保留终态墓碑与统一 UTC Z 格式。\n"
        )

    (docs / "MIGRATION_RFC.md").write_text(rfc, encoding="utf-8")
    (docs / "LEGACY_INCIDENT_ARCHIVE.md").write_text("\n".join(archive_lines), encoding="utf-8")

    tests = ws / "tests"
    tests.mkdir(parents=True, exist_ok=True)
    (tests / "golden_v1.json").write_text(
        json.dumps(GOLDEN_V1, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    (tests / "test_smoke.py").write_text(
        'from pathlib import Path\n'
        'from taskqueue import Journal\n\n\n'
        'def test_load_golden_exists():\n'
        '    p = Path(__file__).with_name("golden_v1.json")\n'
        '    j = Journal.load(p)\n'
        '    assert len(j.jobs) == 4\n',
        encoding="utf-8",
    )


def golden_sha256() -> str:
    raw = (json.dumps(GOLDEN_V1, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    return sha256(raw).hexdigest()


def write_workspace(ws: Path) -> None:
    ws.mkdir(parents=True, exist_ok=True)
    _write_package(ws)
    _write_docs_and_tests(ws)


if __name__ == "__main__":
    write_workspace(Path(sys.argv[1]).resolve())

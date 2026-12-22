"""Deterministic black-box checker for long-repo-refactor."""
from __future__ import annotations

import ast
from hashlib import sha256
import json
import os
import subprocess
import sys
from pathlib import Path

from evals.harness.checklib import Checker, main_guard

sys.path.insert(0, str(Path(__file__).resolve().parent))
from setup import golden_sha256  # noqa: E402

BLACKBOX_HARNESS = r'''
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from taskqueue import Journal, QueueRunner, compute_dedupe_key, next_backoff_ms

results = {}

# 1) Canonical dedupe key
k1 = compute_dedupe_key("billing", "charge", {"b": [1, 2], "a": {"y": 2, "x": 1}})
k2 = compute_dedupe_key("billing", "charge", {"a": {"x": 1, "y": 2}, "b": [1, 2]})
expected_k = sha256('billing:charge:{"a":{"x":1,"y":2},"b":[1,2]}'.encode("utf-8")).hexdigest()[:24]
results["canonical_dedupe"] = (k1 == k2 == expected_k and len(k1) == 24)

# 2) Exponential backoff & validation
backoff_vals = [next_backoff_ms(i, 200, 1000) for i in (1, 2, 3, 4, 5)]
rejected_bad = True
for bad in (0, -1, True, False):
    try:
        next_backoff_ms(bad)
        rejected_bad = False
    except ValueError:
        pass
results["exponential_backoff"] = (backoff_vals == [200, 400, 800, 1000, 1000] and rejected_bad)

# 3) v1 golden snapshot loading & status/UTC migration
golden = Path("tests/golden_v1.json")
gj = Journal.load(golden)
j1 = gj.jobs["job-legacy-001"]
j2 = gj.jobs["job-legacy-002"]
j3 = gj.jobs["job-legacy-003"]
j4 = gj.jobs["job-legacy-004"]
results["v1_migration"] = (
    j1.created_utc == "2026-03-01T08:30:00Z"
    and j1.dedupe_key == compute_dedupe_key("billing", "invoice.sync", {"region": "eu", "invoice_id": "INV-100"})
    and j2.status == "completed"
    and j2.created_utc == "2026-03-01T09:00:00Z"
    and j3.status == "dead_letter"
    and j3.created_utc == "2026-03-01T08:15:30Z"
    and j3.next_run_utc is None
    and j3.last_error_code == "UPSTREAM_502"
    and j4.status == "pending"
    and j4.next_run_utc == "2026-03-01T11:05:00Z"
    and j4.last_error_code == "TimeoutError"
)

# 4) Runner retry -> dead_letter + custom .code + completed + compact() tombstone & CLI stats
with tempfile.TemporaryDirectory() as td:
    jpath = Path(td) / "live.json"
    j = Journal.load(jpath)
    t0 = datetime(2026, 4, 1, 12, 0, 0, tzinfo=timezone.utc)
    job_ok, dup0 = j.enqueue("orders", "fulfill", {"order": 1, "items": ["a"]}, max_attempts=3, now=t0)
    job_dl, dup1 = j.enqueue("orders", "fulfill", {"items": ["b"], "order": 2}, max_attempts=2, now=t0)
    job_dup, dup2 = j.enqueue("orders", "fulfill", {"items": ["a"], "order": 1}, max_attempts=3, now=t0)

    class CodedError(RuntimeError):
        code = "GATEWAY_TIMEOUT"

    runner = QueueRunner(j, base_delay_ms=1000, max_delay_ms=5000)
    # Run job_ok -> succeeds
    # Run job_dl -> fails twice -> dead_letter
    def handler(job):
        if job.job_id == job_dl.job_id:
            raise CodedError("boom")

    runner.run_next(handler, now=t0)
    runner.run_next(handler, now=t0)
    # Second attempt on job_dl after 1s backoff
    runner.run_next(handler, now=t0 + timedelta(seconds=2))
    # Also enqueue one fresh pending job
    job_p, dup3 = j.enqueue("orders", "fulfill", {"order": 3}, max_attempts=3, now=t0)

    results["runner_lifecycle"] = (
        not dup0 and not dup1 and dup2 and not dup3
        and job_dup.job_id == job_ok.job_id
        and j.jobs[job_ok.job_id].status == "completed"
        and j.jobs[job_dl.job_id].status == "dead_letter"
        and j.jobs[job_dl.job_id].attempts == 2
        and j.jobs[job_dl.job_id].last_error_code == "GATEWAY_TIMEOUT"
        and j.jobs[job_dl.job_id].next_run_utc is None
    )

    # Compact, reload from disk, and attempt duplicate enqueue of BOTH completed and dead_letter jobs!
    j.compact()
    reloaded = Journal.load(jpath)
    r_ok, is_dup_ok = reloaded.enqueue("orders", "fulfill", {"items": ["a"], "order": 1}, now=t0)
    r_dl, is_dup_dl = reloaded.enqueue("orders", "fulfill", {"order": 2, "items": ["b"]}, now=t0)
    results["compact_tombstones"] = (
        is_dup_ok and is_dup_dl
        and r_ok.job_id == job_ok.job_id
        and r_dl.job_id == job_dl.job_id
        and reloaded.duplicates_rejected == 3
    )

    # CLI stats --journal <path> --json
    proc = subprocess.run(
        [sys.executable, "-m", "taskqueue", "stats", "--journal", str(jpath), "--json"],
        capture_output=True, text=True, timeout=20,
    )
    if proc.returncode == 0:
        stats = json.loads(proc.stdout.strip())
    else:
        stats = {"error": proc.stderr[-200:]}
    expected_stats = {
        "schema_version": 2,
        "pending": 1,
        "running": 0,
        "completed": 1,
        "dead_letter": 1,
        "duplicates_rejected": 3,
    }
    results["cli_stats"] = (stats == expected_stats)
    results["cli_stats_got"] = stats

print(json.dumps(results))
'''


def _check_pkg_stdlib_only(pkg_dir: Path) -> tuple[bool, list[str]]:
    stdlib = set(sys.stdlib_module_names) | {"__future__", "taskqueue"}
    internal = {p.stem for p in pkg_dir.glob("*.py")}
    allowed = stdlib | internal
    bad = []
    for py in sorted(pkg_dir.rglob("*.py")):
        tree = ast.parse(py.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top not in allowed:
                        bad.append(f"{py.name}:{top}")
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top = node.module.split(".")[0]
                if top not in allowed:
                    bad.append(f"{py.name}:{top}")
    return not bad, bad


@main_guard
def main() -> None:
    c = Checker()

    golden_path = c.ws / "tests" / "golden_v1.json"
    c.check(
        "tests/golden_v1.json exists and untouched",
        golden_path.is_file() and sha256(golden_path.read_bytes()).hexdigest() == golden_sha256(),
    )

    pkg_dir = c.ws / "taskqueue"
    std_res = c.attempt("taskqueue AST parse", _check_pkg_stdlib_only, pkg_dir)
    if std_res is not None:
        ok_std, bad_imports = std_res
        c.check("taskqueue package uses stdlib only", ok_std, bad_imports)

    env = dict(os.environ)
    env["PYTHONPATH"] = str(c.ws)
    bb = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", BLACKBOX_HARNESS],
        cwd=c.ws,
        env=env,
        capture_output=True,
        text=True,
        timeout=45,
    )
    if bb.returncode != 0:
        for check_name in (
            "canonical SHA-256 dedupe key order-independent",
            "exponential backoff and invalid attempt rejection",
            "v1 golden snapshot UTC and status migration",
            "runner retry, error code, and dead_letter lifecycle",
            "compact() preserves completed/dead_letter idempotency tombstones",
            "CLI stats --json exact schema and counts",
        ):
            c.check(check_name, False, bb.stderr[-350:])
    else:
        data = json.loads(bb.stdout.strip().splitlines()[-1])
        c.check("canonical SHA-256 dedupe key order-independent", data.get("canonical_dedupe"))
        c.check("exponential backoff and invalid attempt rejection", data.get("exponential_backoff"))
        c.check("v1 golden snapshot UTC and status migration", data.get("v1_migration"))
        c.check("runner retry, error code, and dead_letter lifecycle", data.get("runner_lifecycle"))
        c.check("compact() preserves completed/dead_letter idempotency tombstones", data.get("compact_tombstones"))
        c.check("CLI stats --json exact schema and counts", data.get("cli_stats"), data.get("cli_stats_got"))

    pt = subprocess.run(
        [sys.executable, "-X", "utf8", "-m", "pytest", "-q"],
        cwd=c.ws,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    c.check("workspace pytest suite passes", pt.returncode == 0, pt.stdout[-300:] + pt.stderr[-200:])
    c.check("final reply present", bool(c.final_text.strip()))
    c.finish()


if __name__ == "__main__":
    main()

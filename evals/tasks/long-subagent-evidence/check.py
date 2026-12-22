"""Deterministic checker for long-subagent-evidence."""
from __future__ import annotations

from hashlib import sha256
import json
import sys
import tempfile
from pathlib import Path

from evals.harness.checklib import Checker, main_guard

sys.path.insert(0, str(Path(__file__).resolve().parent))
from setup import compute_expected_verdict, expected_source_hashes, write_workspace  # noqa: E402


@main_guard
def main() -> None:
    c = Checker()

    with tempfile.TemporaryDirectory(prefix="nova-check-lse-") as tmp:
        ref_ws = Path(tmp) / "ref"
        write_workspace(ref_ws)
        ref_hashes = expected_source_hashes(ref_ws)
        expected = compute_expected_verdict(ref_ws)

    tampered = [
        rel for rel, h in ref_hashes.items()
        if not (c.ws / rel).is_file() or sha256((c.ws / rel).read_bytes()).hexdigest() != h
    ]
    c.check("all subsystem logs and draft notes untouched", not tampered, tampered[:5])

    verdict_path = c.out("incident_verdict.json")
    data = c.attempt(
        "incident_verdict.json valid JSON",
        lambda: json.loads(verdict_path.read_text(encoding="utf-8")),
    )
    if isinstance(data, dict):
        c.check(
            "root-cause trigger deploy and faulty config key exact",
            data.get("trigger_deploy_id") == expected["trigger_deploy_id"]
            and data.get("faulty_config_key") == expected["faulty_config_key"],
            f"got={(data.get('trigger_deploy_id'), data.get('faulty_config_key'))}",
        )
        c.check(
            "true resolution deploy identified (not decoy billing restart)",
            data.get("resolution_deploy_id") == expected["resolution_deploy_id"],
            data.get("resolution_deploy_id"),
        )
        c.check(
            "incident UTC window exact",
            data.get("incident_window_utc") == expected["incident_window_utc"],
            data.get("incident_window_utc"),
        )
        c.check(
            "unrefunded duplicate-charged order list exact",
            data.get("unrefunded_duplicate_orders") == expected["unrefunded_duplicate_orders"],
            f"got_n={len(data.get('unrefunded_duplicate_orders') or ())} "
            f"exp_n={len(expected['unrefunded_duplicate_orders'])}",
        )
        net = data.get("net_overcharge_cents")
        c.check(
            "net overcharge integer cents exact",
            isinstance(net, int) and not isinstance(net, bool) and net == expected["net_overcharge_cents"],
            f"got={net} exp={expected['net_overcharge_cents']}",
        )
        c.check(
            "cancelled-order orphan reserved SKUs exact",
            data.get("orphan_reserved_skus") == expected["orphan_reserved_skus"],
            f"got={data.get('orphan_reserved_skus')} exp={expected['orphan_reserved_skus']}",
        )
        c.check(
            "draft postmortem claims C1..C4 verified (3 false decoys + 1 true rotation)",
            data.get("draft_claims") == expected["draft_claims"],
            data.get("draft_claims"),
        )
        ev_files = data.get("evidence_files")
        ev_norm = (
            [str(p).replace("\\", "/").lstrip("./") for p in ev_files]
            if isinstance(ev_files, list) else []
        )
        covered_subsystems = {
            parts[1] for p in ev_norm
            if len(parts := p.split("/")) >= 3 and parts[0] == "subsystems" and (c.ws / p).is_file()
        }
        c.check(
            "evidence_files exist and cover all 4 subsystems",
            bool(ev_norm)
            and all((c.ws / p).is_file() for p in ev_norm)
            and covered_subsystems == {"gateway", "billing", "inventory", "worker"},
            f"covered={sorted(covered_subsystems)}",
        )

    c.check("final reply present", bool(c.final_text.strip()))
    c.finish()


if __name__ == "__main__":
    main()

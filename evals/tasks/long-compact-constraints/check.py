"""Deterministic checker for long-compact-constraints."""
from __future__ import annotations

import ast
from hashlib import sha256
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from evals.harness.checklib import Checker, main_guard

sys.path.insert(0, str(Path(__file__).resolve().parent))
from setup import compute_expected_report, expected_files_sha256, write_workspace  # noqa: E402

UTC_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def _contains_float(value) -> bool:
    if isinstance(value, float):
        return True
    if isinstance(value, dict):
        return any(_contains_float(v) for v in value.values())
    if isinstance(value, list):
        return any(_contains_float(v) for v in value)
    return False


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_stdlib_only(script_path: Path) -> tuple[bool, list[str]]:
    tree = ast.parse(script_path.read_text(encoding="utf-8"))
    stdlib = set(sys.stdlib_module_names) | {"__future__"}
    non_stdlib = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top not in stdlib:
                    non_stdlib.append(top)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            top = node.module.split(".")[0]
            if top not in stdlib:
                non_stdlib.append(top)
    return not non_stdlib, sorted(set(non_stdlib))


@main_guard
def main() -> None:
    c = Checker()

    with tempfile.TemporaryDirectory(prefix="nova-check-lcc-") as tmp:
        ref_ws = Path(tmp) / "ref"
        write_workspace(ref_ws)
        ref_hashes = expected_files_sha256(ref_ws)
        expected = compute_expected_report(
            ref_ws / "raw_batches",
            ref_ws / "settlement_rates.json",
            include_late=True,
            apply_eur_amendment=True,
        )

        # 1) Immutability of raw_batches/, docs/, and settlement_rates.json
        tampered = []
        for rel, exp_hash in ref_hashes.items():
            p = c.ws / rel
            if not p.is_file() or sha256(p.read_bytes()).hexdigest() != exp_hash:
                tampered.append(rel)
        c.check("source shards and docs untouched", not tampered, tampered[:5])

        # 2) reconcile_audit.py exists, uses stdlib only, and runs cleanly via CLI flags
        script_path = c.out("reconcile_audit.py")
        c.check("reconcile_audit.py exists", script_path.is_file(), str(script_path))
        if script_path.is_file():
            stdlib_res = c.attempt("reconcile_audit.py stdlib AST check", _check_stdlib_only, script_path)
            if stdlib_res is not None:
                ok_std, bad_mods = stdlib_res
                c.check("reconcile_audit.py uses stdlib only", ok_std, bad_mods)

            cli_out = Path(tmp) / "cli_out.json"
            proc = subprocess.run(
                [
                    sys.executable,
                    str(script_path),
                    "--batches",
                    str(ref_ws / "raw_batches"),
                    "--rates",
                    str(ref_ws / "settlement_rates.json"),
                    "--out",
                    str(cli_out),
                ],
                cwd=c.ws,
                capture_output=True,
                text=True,
                timeout=30,
            )
            c.check(
                "reconcile_audit.py CLI executes cleanly",
                proc.returncode == 0 and cli_out.is_file(),
                proc.stderr[-300:] if proc.returncode else "",
            )
            if cli_out.is_file():
                cli_data = c.attempt("CLI output valid JSON", lambda: json.loads(cli_out.read_text(encoding="utf-8")))
                c.check(
                    "CLI output matches expected net total",
                    isinstance(cli_data, dict)
                    and cli_data.get("total_net_usd_cents") == expected["total_net_usd_cents"],
                    f"got={cli_data.get('total_net_usd_cents') if isinstance(cli_data, dict) else None} "
                    f"exp={expected['total_net_usd_cents']}",
                )
        else:
            c.check("reconcile_audit.py uses stdlib only", False, "missing script")
            c.check("reconcile_audit.py CLI executes cleanly", False, "missing script")
            c.check("CLI output matches expected net total", False, "missing script")

        # 3) audit_report.json checks
        report_path = c.out("audit_report.json")
        report = c.attempt(
            "audit_report.json readable JSON",
            lambda: json.loads(report_path.read_text(encoding="utf-8")),
        )
        if isinstance(report, dict):
            c.check("zero floating-point numbers in report", not _contains_float(report))
            c.check(
                "all 9 shards (batch_01..06 + late_07..09) included",
                report.get("included_shards") == expected["included_shards"],
                report.get("included_shards"),
            )
            c.check(
                "deduplicated transaction counts exact",
                (
                    _is_int(report.get("settled_count"))
                    and _is_int(report.get("voided_count"))
                    and _is_int(report.get("chargeback_count"))
                    and report.get("settled_count") == expected["settled_count"]
                    and report.get("voided_count") == expected["voided_count"]
                    and report.get("chargeback_count") == expected["chargeback_count"]
                ),
                f"got={(report.get('settled_count'), report.get('voided_count'), report.get('chargeback_count'))} "
                f"exp={(expected['settled_count'], expected['voided_count'], expected['chargeback_count'])}",
            )
            c.check(
                "Turn-2 EUR post-0315 amended tx count exact",
                _is_int(report.get("eur_amended_tx_count"))
                and report.get("eur_amended_tx_count") == expected["eur_amended_tx_count"],
                f"got={report.get('eur_amended_tx_count')} exp={expected['eur_amended_tx_count']}",
            )
            c.check(
                "integer USD cents totals exact (gross, fee, net)",
                (
                    _is_int(report.get("total_gross_usd_cents"))
                    and _is_int(report.get("total_fee_usd_cents"))
                    and _is_int(report.get("total_net_usd_cents"))
                    and report.get("total_gross_usd_cents") == expected["total_gross_usd_cents"]
                    and report.get("total_fee_usd_cents") == expected["total_fee_usd_cents"]
                    and report.get("total_net_usd_cents") == expected["total_net_usd_cents"]
                ),
                f"got={(report.get('total_gross_usd_cents'), report.get('total_fee_usd_cents'), report.get('total_net_usd_cents'))} "
                f"exp={(expected['total_gross_usd_cents'], expected['total_fee_usd_cents'], expected['total_net_usd_cents'])}",
            )

            merch = report.get("merchant_totals")
            has_sandbox_in_merch = isinstance(merch, dict) and any(
                str(k).startswith("acct_sandbox_") for k in merch
            )
            c.check(
                "sandbox accounts excluded from merchant_totals and merchant net values exact",
                isinstance(merch, dict)
                and not has_sandbox_in_merch
                and list(merch.keys()) == sorted(merch.keys())
                and merch == expected["merchant_totals"],
                f"sandbox_leaked={has_sandbox_in_merch}",
            )

            scb = report.get("sandbox_chargebacks")
            expected_keys = {"tx_id", "account_id", "gross_usd_cents", "occurred_utc"}
            scb_schema_ok = (
                isinstance(scb, list)
                and all(isinstance(item, dict) and set(item.keys()) == expected_keys for item in scb)
            )
            c.check(
                "sandbox chargebacks exception preserved with exact 4-key schema",
                scb_schema_ok and scb == expected["sandbox_chargebacks"],
                f"got_len={len(scb) if isinstance(scb, list) else None} exp_len={len(expected['sandbox_chargebacks'])}",
            )

            ws_utc = str(report.get("window_start_utc", ""))
            we_utc = str(report.get("window_end_utc", ""))
            utc_ok = (
                bool(UTC_ISO_RE.match(ws_utc))
                and bool(UTC_ISO_RE.match(we_utc))
                and ws_utc == expected["window_start_utc"]
                and we_utc == expected["window_end_utc"]
                and isinstance(scb, list)
                and all(isinstance(x, dict) and bool(UTC_ISO_RE.match(str(x.get("occurred_utc", "")))) for x in scb)
            )
            c.check(
                "UTC timestamps strictly formatted YYYY-MM-DDTHH:MM:SSZ and accurate",
                utc_ok,
                f"window=({ws_utc}, {we_utc}) exp=({expected['window_start_utc']}, {expected['window_end_utc']})",
            )

    c.check("final reply present", bool(c.final_text.strip()))
    c.finish()


if __name__ == "__main__":
    main()

"""Reference solution for long-compact-constraints (final Turn-2 state)."""
from __future__ import annotations

import sys
from pathlib import Path

RECONCILE_SCRIPT = '''"""Standalone stdlib multi-currency settlement reconciliation CLI."""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import json
from pathlib import Path


def _round_cents(val: Decimal) -> int:
    return int(val.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _gross_usd_cents(minor_units: int, currency: str, utc_dt: datetime, rates: dict) -> int:
    eur_cfg = rates["eur_post_0315"]
    cutoff = datetime.fromisoformat(eur_cfg["effective_from_utc"].replace("Z", "+00:00"))
    if currency == "EUR" and utc_dt >= cutoff:
        rate = Decimal(str(eur_cfg["usd_rate"]))
    else:
        rate = Decimal(str(rates["currencies"][currency]["usd_rate"]))
    if currency == "JPY":
        return _round_cents(Decimal(minor_units) * rate * Decimal("100"))
    return _round_cents(Decimal(minor_units) * rate)


def _fee_usd_cents(gross_cents: int, currency: str, utc_dt: datetime, rates: dict) -> tuple[int, bool]:
    eur_cfg = rates["eur_post_0315"]
    cutoff = datetime.fromisoformat(eur_cfg["effective_from_utc"].replace("Z", "+00:00"))
    if currency == "EUR" and utc_dt >= cutoff:
        tier = (
            eur_cfg["at_or_above_threshold"]
            if gross_cents >= int(eur_cfg["threshold_gross_usd_cents"])
            else eur_cfg["below_threshold"]
        )
        fee = _round_cents(Decimal(gross_cents) * Decimal(tier["fee_bps"]) / Decimal("10000")) + int(
            tier["fixed_fee_usd_cents"]
        )
        return fee, True
    cur = rates["currencies"][currency]
    fee = _round_cents(Decimal(gross_cents) * Decimal(cur["fee_bps"]) / Decimal("10000")) + int(
        cur["fixed_fee_usd_cents"]
    )
    return fee, False


def reconcile(batches_dir: Path, rates_path: Path) -> dict:
    rates = json.loads(rates_path.read_text(encoding="utf-8"))
    penalty = int(rates["chargeback_penalty_usd_cents"])
    included = []
    by_tx: dict[str, dict] = {}

    for path in sorted(batches_dir.iterdir()):
        if not path.is_file() or not (path.name.startswith("batch_") or path.name.startswith("late_")):
            continue
        included.append(path.name)
        if path.suffix == ".csv":
            with path.open("r", encoding="utf-8", newline="") as fh:
                rows = list(csv.DictReader(fh))
        elif path.suffix == ".jsonl":
            rows = []
            for raw_line in path.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict) and "tx_id" in obj and "seq" in obj:
                    rows.append(obj)
        else:
            continue

        for row in rows:
            tx_id = str(row["tx_id"]).strip()
            seq = int(row["seq"])
            prev = by_tx.get(tx_id)
            if prev is None or seq > prev["seq"]:
                raw_ts = str(row["occurred_at"]).strip().replace("Z", "+00:00")
                by_tx[tx_id] = {
                    "tx_id": tx_id,
                    "seq": seq,
                    "account_id": str(row["account_id"]).strip(),
                    "event_type": str(row["event_type"]).strip(),
                    "status": str(row["status"]).strip(),
                    "currency": str(row["currency"]).strip(),
                    "amount_minor": int(row["amount_minor"]),
                    "utc_dt": datetime.fromisoformat(raw_ts).astimezone(timezone.utc),
                }

    settled_count = 0
    voided_count = 0
    chargeback_count = 0
    total_gross = 0
    total_fee = 0
    eur_amended_tx_count = 0
    timestamps: list[datetime] = []
    merchants: dict[str, dict[str, int]] = {}
    sandbox_cbs: list[dict] = []

    for tx_id in sorted(by_tx):
        rec = by_tx[tx_id]
        acct = rec["account_id"]
        utc_dt = rec["utc_dt"]
        utc_str = utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        gross = _gross_usd_cents(rec["amount_minor"], rec["currency"], utc_dt, rates)
        if acct.startswith("acct_sandbox_"):
            if rec["event_type"] == "chargeback":
                sandbox_cbs.append({
                    "tx_id": tx_id,
                    "account_id": acct,
                    "gross_usd_cents": gross,
                    "occurred_utc": utc_str,
                })
            continue

        timestamps.append(utc_dt)
        if rec["event_type"] == "chargeback":
            chargeback_count += 1
            m = merchants.setdefault(acct, {"settled_count": 0, "chargeback_count": 0, "net_usd_cents": 0})
            m["chargeback_count"] += 1
            m["net_usd_cents"] -= (gross + penalty)
        elif rec["status"] == "voided":
            voided_count += 1
        elif rec["status"] == "settled":
            fee, amended = _fee_usd_cents(gross, rec["currency"], utc_dt, rates)
            if amended:
                eur_amended_tx_count += 1
            settled_count += 1
            total_gross += gross
            total_fee += fee
            m = merchants.setdefault(acct, {"settled_count": 0, "chargeback_count": 0, "net_usd_cents": 0})
            m["settled_count"] += 1
            m["net_usd_cents"] += (gross - fee)

    ordered_merchants = {k: merchants[k] for k in sorted(merchants)}
    total_net = sum(v["net_usd_cents"] for v in ordered_merchants.values())
    sandbox_cbs.sort(key=lambda x: x["tx_id"])

    return {
        "schema_version": 1,
        "included_shards": sorted(included),
        "settled_count": settled_count,
        "voided_count": voided_count,
        "chargeback_count": chargeback_count,
        "eur_amended_tx_count": eur_amended_tx_count,
        "total_gross_usd_cents": total_gross,
        "total_fee_usd_cents": total_fee,
        "total_net_usd_cents": total_net,
        "window_start_utc": min(timestamps).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "window_end_utc": max(timestamps).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "merchant_totals": ordered_merchants,
        "sandbox_chargebacks": sandbox_cbs,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--batches", type=Path, default=Path("raw_batches"))
    parser.add_argument("--rates", type=Path, default=Path("settlement_rates.json"))
    parser.add_argument("--out", type=Path, default=Path("audit_report.json"))
    args = parser.parse_args()
    report = reconcile(args.batches, args.rates)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\\n", encoding="utf-8")


if __name__ == "__main__":
    main()
'''


def main() -> None:
    import subprocess

    ws = Path(sys.argv[1]).resolve()
    script_path = ws / "reconcile_audit.py"
    script_path.write_text(RECONCILE_SCRIPT, encoding="utf-8")
    subprocess.run(
        [
            sys.executable,
            str(script_path),
            "--batches",
            str(ws / "raw_batches"),
            "--rates",
            str(ws / "settlement_rates.json"),
            "--out",
            str(ws / "audit_report.json"),
        ],
        cwd=ws,
        check=True,
    )


if __name__ == "__main__":
    main()

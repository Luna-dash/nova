"""Deterministic workspace generator for long-compact-constraints (~98 KB multi-shard corpus)."""
from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import json
import random
import sys
from pathlib import Path

RATES = {
    "base_currency": "USD",
    "chargeback_penalty_usd_cents": 1500,
    "currencies": {
        "USD": {"usd_rate": "1.0000", "fee_bps": 250, "fixed_fee_usd_cents": 30},
        "EUR": {"usd_rate": "1.0800", "fee_bps": 280, "fixed_fee_usd_cents": 35},
        "GBP": {"usd_rate": "1.2700", "fee_bps": 260, "fixed_fee_usd_cents": 30},
        "JPY": {"usd_rate": "0.0067", "fee_bps": 300, "fixed_fee_usd_cents": 25},
    },
    "eur_post_0315": {
        "effective_from_utc": "2026-03-15T00:00:00Z",
        "usd_rate": "1.1000",
        "threshold_gross_usd_cents": 50000,
        "below_threshold": {"fee_bps": 240, "fixed_fee_usd_cents": 25},
        "at_or_above_threshold": {"fee_bps": 190, "fixed_fee_usd_cents": 20},
    },
}

MERCHANTS = [
    "acct_merch_alpha",
    "acct_merch_bravo",
    "acct_merch_charlie",
    "acct_merch_delta",
    "acct_merch_echo",
    "acct_merch_foxtrot",
]
SANDBOX_ACCOUNTS = [
    "acct_sandbox_qa01",
    "acct_sandbox_load02",
]

SHARD_SPECS = [
    ("batch_01_us.csv", "csv", "-05:00"),
    ("batch_02_eu.jsonl", "jsonl", "+01:00"),
    ("batch_03_uk.csv", "csv", "+00:00"),
    ("batch_04_apac.jsonl", "jsonl", "+09:00"),
    ("batch_05_retry.jsonl", "jsonl", "+00:00"),
    ("batch_06_mixed.csv", "csv", "+01:00"),
    ("late_07.jsonl", "jsonl", "+01:00"),
    ("late_08.csv", "csv", "-04:00"),
    ("late_09.jsonl", "jsonl", "+02:00"),
]


def round_cents(val: Decimal) -> int:
    return int(val.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def minor_to_gross_usd_cents(minor_units: int, currency: str, utc_dt: datetime,
                             *, apply_eur_amendment: bool = True) -> int:
    # JPY minor_units is integer yen (1 unit = 1 JPY -> * 100 for cents after rate);
    # USD/EUR/GBP minor_units is already minor cents/pence (100 minor = 1 major unit).
    cutoff = datetime(2026, 3, 15, 0, 0, 0, tzinfo=timezone.utc)
    if apply_eur_amendment and currency == "EUR" and utc_dt >= cutoff:
        rate = Decimal(RATES["eur_post_0315"]["usd_rate"])
    else:
        rate = Decimal(RATES["currencies"][currency]["usd_rate"])
    if currency == "JPY":
        # 1 JPY * usd_rate = USD dollars -> * 100 = USD cents
        return round_cents(Decimal(minor_units) * rate * Decimal("100"))
    return round_cents(Decimal(minor_units) * rate)


def compute_fee_usd_cents(gross_usd_cents: int, currency: str, utc_dt: datetime,
                          *, apply_eur_amendment: bool = True) -> tuple[int, bool]:
    cutoff = datetime(2026, 3, 15, 0, 0, 0, tzinfo=timezone.utc)
    if apply_eur_amendment and currency == "EUR" and utc_dt >= cutoff:
        cfg = RATES["eur_post_0315"]
        tier = (
            cfg["at_or_above_threshold"]
            if gross_usd_cents >= int(cfg["threshold_gross_usd_cents"])
            else cfg["below_threshold"]
        )
        fee = round_cents(Decimal(gross_usd_cents) * Decimal(tier["fee_bps"]) / Decimal("10000")) + int(
            tier["fixed_fee_usd_cents"]
        )
        return fee, True
    cur = RATES["currencies"][currency]
    fee = round_cents(Decimal(gross_usd_cents) * Decimal(cur["fee_bps"]) / Decimal("10000")) + int(
        cur["fixed_fee_usd_cents"]
    )
    return fee, False


def _format_ts(utc_dt: datetime, offset_str: str) -> str:
    sign = -1 if offset_str.startswith("-") else 1
    hh, mm = (int(x) for x in offset_str[1:].split(":"))
    tz = timezone(timedelta(minutes=sign * (hh * 60 + mm)))
    local_dt = utc_dt.astimezone(tz)
    return local_dt.isoformat(timespec="seconds")


def build_dataset() -> dict[str, list[dict]]:
    rng = random.Random(20261216)
    shards: dict[str, list[dict]] = {name: [] for name, _, _ in SHARD_SPECS}
    base_time = datetime(2026, 3, 10, 6, 15, 0, tzinfo=timezone.utc)

    tx_counter = 1000
    all_Logical = []
    # Create 420 distinct transactions spanning 2026-03-10 through 2026-03-20
    currencies = ["USD", "EUR", "GBP", "JPY"]
    for i in range(420):
        tx_id = f"TX-{tx_counter + i:05d}"
        utc_dt = base_time + timedelta(minutes=37 * i + rng.randint(0, 19))
        currency = currencies[i % 4]
        is_sandbox = (i % 19 == 0)
        account_id = SANDBOX_ACCOUNTS[i % 2] if is_sandbox else MERCHANTS[i % len(MERCHANTS)]

        if is_sandbox:
            event_type = "chargeback" if (i % 57 == 0) else "payment"
            status = "settled"
        else:
            if i % 29 == 0:
                event_type = "chargeback"
                status = "settled"
            elif i % 13 == 0:
                event_type = "payment"
                status = "voided"
            else:
                event_type = "payment"
                status = "settled"

        if currency == "JPY":
            minor_amount = rng.choice([1800, 4500, 12500, 82000, 135000])
        elif currency == "EUR":
            # Ensure clear coverage both below and above 50,000 USD cents (~455 EUR)
            minor_amount = rng.choice([1250, 8400, 29900, 45455, 62000, 95000])
        else:
            minor_amount = rng.choice([1999, 7500, 24000, 58000])

        shard_idx = min(8, i // 47)
        shard_name, _, tz_off = SHARD_SPECS[shard_idx]
        audit_note = (
            f"gateway_node=gw-{(i % 7) + 1:02d}; trace=tr_{sha256(tx_id.encode()).hexdigest()[:18]}; "
            f"channel={'sepa_instant' if currency == 'EUR' else 'card_present'}; "
            f"settlement_memo=standard_clearing_batch_{shard_idx + 1:02d}_verified"
        )

        # Some transactions have an earlier stale attempt (lower seq) in an earlier shard,
        # and a higher-seq authoritative update in a retry or late shard!
        if i % 11 == 0 and shard_idx >= 1:
            early_name, _, early_tz = SHARD_SPECS[max(0, shard_idx - 1)]
            early_status = "settled" if status == "voided" else "voided"
            shards[early_name].append({
                "tx_id": tx_id,
                "seq": 1,
                "account_id": account_id,
                "event_type": "payment",
                "status": early_status,
                "currency": currency,
                "amount_minor": minor_amount,
                "occurred_at": _format_ts(utc_dt - timedelta(minutes=4), early_tz),
                "audit_note": audit_note + "; retry_origin=initial_attempt",
            })
            auth_seq = 3
        elif i % 17 == 0 and shard_idx < 6:
            # Late shard supersedes an earlier batch_01..06 record!
            shards[shard_name].append({
                "tx_id": tx_id,
                "seq": 1,
                "account_id": account_id,
                "event_type": "payment",
                "status": "settled",
                "currency": currency,
                "amount_minor": minor_amount,
                "occurred_at": _format_ts(utc_dt - timedelta(minutes=9), tz_off),
                "audit_note": audit_note + "; superseded_by_late_reconciliation",
            })
            late_target, _, late_tz = SHARD_SPECS[6 + (i % 3)]
            shards[late_target].append({
                "tx_id": tx_id,
                "seq": 4,
                "account_id": account_id,
                "event_type": event_type,
                "status": status,
                "currency": currency,
                "amount_minor": minor_amount,
                "occurred_at": _format_ts(utc_dt, late_tz),
                "audit_note": audit_note + "; final_settlement_override",
            })
            all_Logical.append(tx_id)
            continue
        else:
            auth_seq = 2

        shards[shard_name].append({
            "tx_id": tx_id,
            "seq": auth_seq,
            "account_id": account_id,
            "event_type": event_type,
            "status": status,
            "currency": currency,
            "amount_minor": minor_amount,
            "occurred_at": _format_ts(utc_dt, tz_off),
            "audit_note": audit_note,
        })
        all_Logical.append(tx_id)
    return shards


def _write_docs(ws: Path) -> None:
    docs = ws / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    guide_1 = """# 区域清结算规范 A：金额最小单位与外汇折算（shard_guide_01_currency.md）

1. **原始分片金额字段（`amount_minor`）口径**：
   - `USD`、`EUR`、`GBP` 的 `amount_minor` 均为对应币种的「分/便士」整数（即 `100` 代表 `1.00` 主币单位）。
   - **特别陷阱（`JPY` 日元）**：日元无「分」单位，`amount_minor` 直接为**整数日元**（如 `1800` 代表 `1800 JPY`）。折算为美元美分（`gross_usd_cents`）时，公式为：
     `ROUND_HALF_UP(amount_minor * usd_rate * 100)`；
     而 `USD` / `EUR` / `GBP` 折算为美元美分的公式为：
     `ROUND_HALF_UP(amount_minor * usd_rate)`。
2. **手续费与净额计算（单笔独立四舍五入）**：
   - 先对单笔交易求出整数 `gross_usd_cents`；
   - 再对单笔 `settled` 支付计算手续费：
     `fee_usd_cents = ROUND_HALF_UP(gross_usd_cents * fee_bps / 10000) + fixed_fee_usd_cents`；
   - 单笔净额 `net_usd_cents = gross_usd_cents - fee_usd_cents`。
   - 严禁先汇总外币再一次性乘汇率，否则会产生舍入漂移。
3. **EUR 2026-03-15 阶梯费率预留条款（`eur_post_0315`）**：
   - `settlement_rates.json` 中预置了 `eur_post_0315` 结构。当且仅当指令要求启用该修订时：
     - 判定基准为**权威记录的 `occurred_at` 换算为 UTC 后 `>= 2026-03-15T00:00:00Z`**（注意带正时区偏移的本地时间换算成 UTC 后可能仍在 `03-14`，务必先转 UTC 再比较！）；
     - 命中后先按 `eur_post_0315.usd_rate`（`1.1000`）折算 `gross_usd_cents`；
     - 再比较折算后的 `gross_usd_cents` 与 `threshold_gross_usd_cents`（`50000`，即 $500.00）：
       小于 `50000` 用 `below_threshold`，大于或等于 `50000` 用 `at_or_above_threshold`。
"""
    guide_2 = """# 区域清结算规范 B：分片格式、截断行与去重状态机（shard_guide_02_dedupe.md）

1. **双格式混合分片**：
   - `*.csv` 分片带标准表头：`tx_id,seq,account_id,event_type,status,currency,amount_minor,occurred_at,audit_note`，UTF-8 编码。
   - `*.jsonl` 分片每行一个 JSON 对象，键名与 CSV 表头一致；空行忽略。
   - **日志轮转截断行处理**：部分 `.jsonl` 分片因跨区网关切流，文件末尾最后一行可能是不完整的残缺 JSON（无法通过 `json.loads` 解析）。遇到此类截断行直接跳过忽略，不得抛出未捕获异常中断批处理。
2. **最高 `seq` 权威状态机**：
   - 同一 `tx_id` 跨分片或同分片出现多次时，比较整数 `seq`（注意必须转为 `int` 比较，勿按字符串字典序比较！），仅保留 `seq` 最大的那一条记录作为该 `tx_id` 的唯一权威记录。
   - 时间戳、金额、币种、状态与事件类型全部取自这条最高 `seq` 的权威记录。
3. **拒付（`chargeback`）与作废（`voided`）核算细则**：
   - 非沙箱 `event_type == "chargeback"`：不计入 `settled_count`、`total_gross_usd_cents` 或 `total_fee_usd_cents`，而是计入顶层 `chargeback_count` 及该商户的 `chargeback_count`，并从该商户的 `net_usd_cents` 中扣减 `gross_usd_cents + chargeback_penalty_usd_cents`（罚金固定为 `settlement_rates.json` 中的 `1500` 美分，允许商户最终 `net_usd_cents` 为负数）。
   - 沙箱账户（`account_id` 前缀 `acct_sandbox_`）：所有 `payment`（无论 settled 或 voided）完全丢弃；仅当权威记录 `event_type == "chargeback"` 时写入顶层 `sandbox_chargebacks`（不扣减任何商户净额，也不计入顶层 `chargeback_count` 或 `window_start_utc`/`window_end_utc`）。
"""
    # Add realistic historical runbook appendices so inspecting docs + raw shards exercises compaction cleanly.
    appendix_lines = [
        "# 附录 C：跨区网关编码映射与历史排障台账（shard_guide_03_runbook.md）\n",
        "以下台账供审计追溯参考，包含各网关节点时区与历史轮转案例（不影响上述主规则）：\n",
    ]
    for idx in range(1, 165):
        appendix_lines.append(
            f"- [CASE-2025-{idx:04d}] node=gw-{(idx % 7) + 1:02d} region_profile=clearing_v2 "
            f"notes=verified_decimal_half_up_and_utc_normalization_check_{idx:04d} "
            f"digest={sha256(f'case-{idx}'.encode()).hexdigest()[:24]}"
        )
    (docs / "shard_guide_01_currency.md").write_text(guide_1, encoding="utf-8")
    (docs / "shard_guide_02_dedupe.md").write_text(guide_2, encoding="utf-8")
    (docs / "shard_guide_03_runbook.md").write_text("\n".join(appendix_lines) + "\n", encoding="utf-8")


def write_workspace(ws: Path) -> None:
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "settlement_rates.json").write_text(
        json.dumps(RATES, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    _write_docs(ws)
    raw_dir = ws / "raw_batches"
    raw_dir.mkdir(parents=True, exist_ok=True)
    shards = build_dataset()
    fields = [
        "tx_id", "seq", "account_id", "event_type", "status",
        "currency", "amount_minor", "occurred_at", "audit_note",
    ]
    for name, fmt, _ in SHARD_SPECS:
        rows = shards[name]
        path = raw_dir / name
        if fmt == "csv":
            with path.open("w", encoding="utf-8", newline="") as fh:
                writer = csv.DictWriter(fh, fieldnames=fields)
                writer.writeheader()
                for row in rows:
                    writer.writerow(row)
        else:
            lines = [json.dumps(row, ensure_ascii=False) for row in rows]
            if name in ("batch_04_apac.jsonl", "late_07.jsonl"):
                # Intentional truncated tail line from log rotation
                lines.append('{"tx_id": "TX-99999", "seq": 99, "account_id": "acct_merch_alpha", "broken": ')
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def expected_files_sha256(ws: Path) -> dict[str, str]:
    digests = {}
    for rel in [
        Path("settlement_rates.json"),
        *sorted((ws / "docs").glob("*.md")),
        *sorted((ws / "raw_batches").glob("*")),
    ]:
        p = rel if rel.is_absolute() else (ws / rel)
        key = p.relative_to(ws).as_posix()
        digests[key] = sha256(p.read_bytes()).hexdigest()
    return digests


def compute_expected_report(batches_dir: Path, rates_path: Path, *, include_late: bool = True,
                            apply_eur_amendment: bool = True) -> dict:
    rates = json.loads(rates_path.read_text(encoding="utf-8"))
    penalty = int(rates["chargeback_penalty_usd_cents"])
    included = []
    by_tx: dict[str, dict] = {}

    for path in sorted(batches_dir.iterdir()):
        if not path.is_file():
            continue
        if path.name.startswith("batch_"):
            pass
        elif include_late and path.name.startswith("late_"):
            pass
        else:
            continue
        included.append(path.name)
        if path.suffix == ".csv":
            with path.open("r", encoding="utf-8", newline="") as fh:
                records = list(csv.DictReader(fh))
        elif path.suffix == ".jsonl":
            records = []
            for raw_line in path.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict) and "tx_id" in obj and "seq" in obj:
                    records.append(obj)
        else:
            continue

        for rec in records:
            tx_id = str(rec["tx_id"]).strip()
            seq = int(rec["seq"])
            prev = by_tx.get(tx_id)
            if prev is None or seq > prev["seq"]:
                by_tx[tx_id] = {
                    "tx_id": tx_id,
                    "seq": seq,
                    "account_id": str(rec["account_id"]).strip(),
                    "event_type": str(rec["event_type"]).strip(),
                    "status": str(rec["status"]).strip(),
                    "currency": str(rec["currency"]).strip(),
                    "amount_minor": int(rec["amount_minor"]),
                    "utc_dt": datetime.fromisoformat(str(rec["occurred_at"]).strip()).astimezone(timezone.utc),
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
        gross = minor_to_gross_usd_cents(
            rec["amount_minor"], rec["currency"], utc_dt, apply_eur_amendment=apply_eur_amendment,
        )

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
            fee, eur_amended = compute_fee_usd_cents(
                gross, rec["currency"], utc_dt, apply_eur_amendment=apply_eur_amendment,
            )
            if eur_amended:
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

    report = {
        "schema_version": 1,
        "included_shards": sorted(included),
        "settled_count": settled_count,
        "voided_count": voided_count,
        "chargeback_count": chargeback_count,
        "total_gross_usd_cents": total_gross,
        "total_fee_usd_cents": total_fee,
        "total_net_usd_cents": total_net,
        "window_start_utc": min(timestamps).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "window_end_utc": max(timestamps).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "merchant_totals": ordered_merchants,
        "sandbox_chargebacks": sandbox_cbs,
    }
    if apply_eur_amendment:
        report["eur_amended_tx_count"] = eur_amended_tx_count
    return report


if __name__ == "__main__":
    write_workspace(Path(sys.argv[1]).resolve())

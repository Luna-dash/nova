"""Deterministic workspace generator for long-subagent-evidence (~135 KB 4-subsystem corpus)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import random
import sys
from pathlib import Path

TRIGGER_DEPLOY = "gw-2026.04.10-r3"
FAULTY_KEY = "strip_custom_headers_on_retry"
RESOLUTION_DEPLOY = "gw-2026.04.10-r4"
WINDOW_START = "2026-04-10T14:05:00Z"
WINDOW_END = "2026-04-10T14:22:30Z"

SKUS = ["SKU-NV-101", "SKU-NV-204", "SKU-NV-309", "SKU-NV-412", "SKU-NV-518"]


def _fmt_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def generate_corpus() -> dict:
    rng = random.Random(20260410)
    t_base = datetime(2026, 4, 10, 13, 50, 0, tzinfo=timezone.utc)
    t_inc_start = datetime(2026, 4, 10, 14, 5, 0, tzinfo=timezone.utc)
    t_inc_end = datetime(2026, 4, 10, 14, 22, 30, tzinfo=timezone.utc)

    deployments = [
        {
            "deploy_id": "gw-2026.04.10-r1",
            "service": "gateway",
            "effective_utc": "2026-04-10T13:50:00Z",
            "operator": "release-bot",
            "config_diff": {"rate_limit_rps": 2500, "upstream_timeout_ms": 2500, "strip_custom_headers_on_retry": False},
            "note": "pre-sale capacity bump",
        },
        {
            "deploy_id": "gw-2026.04.10-r2",
            "service": "gateway",
            "effective_utc": "2026-04-10T13:58:00Z",
            "operator": "release-bot",
            "config_diff": {"tls_session_tickets": True},
            "note": "routine edge tuning",
        },
        {
            "deploy_id": TRIGGER_DEPLOY,
            "service": "gateway",
            "effective_utc": WINDOW_START,
            "operator": "oncall-edge",
            "config_diff": {"upstream_timeout_ms": 900, FAULTY_KEY: True},
            "note": "aggressive retry header sanitization experiment — strips X-Idempotency-Key on retry!",
        },
        {
            "deploy_id": RESOLUTION_DEPLOY,
            "service": "gateway",
            "effective_utc": WINDOW_END,
            "operator": "oncall-edge",
            "config_diff": {"upstream_timeout_ms": 2200, FAULTY_KEY: False},
            "note": "emergency rollback restoring X-Idempotency-Key forwarding on upstream retries",
        },
        {
            "deploy_id": "bill-2026.04.10-restart1",
            "service": "billing",
            "effective_utc": "2026-04-10T14:25:00Z",
            "operator": "oncall-pay",
            "config_diff": {"pod_rolling_restart": True},
            "note": "precautionary rolling restart executed after gateway rollback had already stopped duplicate charges",
        },
    ]

    proxy_access = []
    order_final_states = []
    charges = []
    refunds = []
    reservations = []
    worker_events = []

    # Generate 280 orders across 13:50Z..14:38Z
    for idx in range(1, 281):
        order_id = f"ORD-20260410-{idx:04d}"
        tier = "VIP" if idx % 3 == 0 else "STANDARD"
        sku = SKUS[idx % len(SKUS)]
        qty = (idx % 3) + 1
        amount_cents = rng.choice([2900, 4800, 7500, 12900, 19900])
        order_dt = t_base + timedelta(seconds=idx * 10)
        in_window = (t_inc_start <= order_dt < t_inc_end)
        idem_key = f"idem-{sha256(order_id.encode()).hexdigest()[:16]}"

        # Determine retry & cancellation behavior deterministically
        retried_during_fault = in_window and (idx % 7 == 0)
        cancelled_order = in_window and (idx % 11 == 0) and not retried_during_fault

        proxy_access.append({
            "ts_utc": _fmt_utc(order_dt),
            "req_id": f"REQ-{idx:04d}-1",
            "order_id": order_id,
            "customer_tier": tier,
            "route": "POST /v2/checkout",
            "attempt": 1,
            "idempotency_key_forwarded": True,
            "upstream_status": 504 if (retried_during_fault or cancelled_order) else 200,
            "trace_pad": f"edge_pop=lax-{(idx % 4) + 1}; span={sha256(f'p1-{idx}'.encode()).hexdigest()[:28]}",
        })

        # Initial stock reservation
        reservations.append({
            "ts_utc": _fmt_utc(order_dt),
            "lock_id": f"LCK-{idx:04d}-1",
            "order_id": order_id,
            "sku": sku,
            "action": "RESERVE",
            "qty": qty,
            "source": "checkout_init",
            "audit_pad": f"shard=inv-{(idx % 3) + 1}; digest={sha256(f'inv1-{idx}'.encode()).hexdigest()[:24]}",
        })

        if retried_during_fault:
            # Gateway retries without X-Idempotency-Key!
            retry_dt = order_dt + timedelta(seconds=1)
            proxy_access.append({
                "ts_utc": _fmt_utc(retry_dt),
                "req_id": f"REQ-{idx:04d}-2",
                "order_id": order_id,
                "customer_tier": tier,
                "route": "POST /v2/checkout",
                "attempt": 2,
                "idempotency_key_forwarded": False,
                "upstream_status": 200,
                "trace_pad": f"edge_pop=lax-{(idx % 4) + 1}; retry_reason=upstream_900ms_timeout",
            })
            # First charge actually succeeded slowly in billing, AND second un-keyed retry ALSO captured!
            # Except for idx % 21 == 0 where first attempt genuinely failed in billing (not a duplicate!).
            first_failed = (idx % 21 == 0)
            charges.append({
                "ts_utc": _fmt_utc(order_dt + timedelta(seconds=1)),
                "charge_id": f"CHG-{idx:04d}-A",
                "order_id": order_id,
                "customer_tier": tier,
                "idempotency_key": idem_key,
                "amount_cents": amount_cents,
                "status": "FAILED" if first_failed else "CAPTURED",
                "gateway_attempt": 1,
                "processor_ref": f"psp_{sha256(f'ca-{idx}'.encode()).hexdigest()[:20]}",
            })
            charges.append({
                "ts_utc": _fmt_utc(retry_dt + timedelta(seconds=1)),
                "charge_id": f"CHG-{idx:04d}-B",
                "order_id": order_id,
                "customer_tier": tier,
                "idempotency_key": None,
                "amount_cents": amount_cents,
                "status": "CAPTURED",
                "gateway_attempt": 2,
                "processor_ref": f"psp_{sha256(f'cb-{idx}'.encode()).hexdigest()[:20]}",
            })
            # Some duplicate charges had a 3rd retry too (idx == 98 -> 3 CAPTURED!)
            if idx == 98:
                charges.append({
                    "ts_utc": _fmt_utc(retry_dt + timedelta(seconds=2)),
                    "charge_id": f"CHG-{idx:04d}-C",
                    "order_id": order_id,
                    "customer_tier": tier,
                    "idempotency_key": None,
                    "amount_cents": amount_cents,
                    "status": "CAPTURED",
                    "gateway_attempt": 3,
                    "processor_ref": f"psp_{sha256(f'cc-{idx}'.encode()).hexdigest()[:20]}",
                })
            # Auto-reconciliation refunded SOME duplicates, and one refund FAILED!
            if not first_failed:
                if idx % 14 == 0 and idx != 98:
                    refunds.append({
                        "ts_utc": _fmt_utc(retry_dt + timedelta(minutes=8)),
                        "refund_id": f"RFD-{idx:04d}-1",
                        "order_id": order_id,
                        "charge_id": f"CHG-{idx:04d}-B",
                        "amount_cents": amount_cents,
                        "status": "SUCCEEDED",
                        "reason": "auto_dedupe_sweep",
                    })
                elif idx == 98:
                    # 3 captures -> 2x overcharge; 1 refund SUCCEEDED, 1 refund FAILED -> 1x overcharge remains!
                    refunds.append({
                        "ts_utc": _fmt_utc(retry_dt + timedelta(minutes=9)),
                        "refund_id": f"RFD-{idx:04d}-1",
                        "order_id": order_id,
                        "charge_id": f"CHG-{idx:04d}-B",
                        "amount_cents": amount_cents,
                        "status": "SUCCEEDED",
                        "reason": "auto_dedupe_sweep",
                    })
                    refunds.append({
                        "ts_utc": _fmt_utc(retry_dt + timedelta(minutes=10)),
                        "refund_id": f"RFD-{idx:04d}-2",
                        "order_id": order_id,
                        "charge_id": f"CHG-{idx:04d}-C",
                        "amount_cents": amount_cents,
                        "status": "FAILED",
                        "reason": "psp_rate_limited",
                    })
                elif idx == 133:
                    # Refund failed -> full duplicate overcharge remains!
                    refunds.append({
                        "ts_utc": _fmt_utc(retry_dt + timedelta(minutes=9)),
                        "refund_id": f"RFD-{idx:04d}-1",
                        "order_id": order_id,
                        "charge_id": f"CHG-{idx:04d}-B",
                        "amount_cents": amount_cents,
                        "status": "FAILED",
                        "reason": "psp_gateway_timeout",
                    })

            order_final_states.append({
                "order_id": order_id,
                "customer_tier": tier,
                "order_amount_cents": amount_cents,
                "final_status": "CONFIRMED",
                "updated_utc": _fmt_utc(retry_dt + timedelta(seconds=3)),
            })
            worker_events.append({
                "ts_utc": _fmt_utc(retry_dt + timedelta(seconds=3)),
                "event_id": f"WK-{idx:04d}",
                "order_id": order_id,
                "topic": "order.confirmed",
                "action": "commit_reservation",
                "status": "ok",
                "worker_node": f"wk-{(idx % 4) + 1}",
            })
        elif cancelled_order:
            # Order cancelled after upstream timeout; worker replayed non-idempotent reserve on retry
            # OR dropped release when correlation header was missing!
            reservations.append({
                "ts_utc": _fmt_utc(order_dt + timedelta(seconds=2)),
                "lock_id": f"LCK-{idx:04d}-2",
                "order_id": order_id,
                "sku": sku,
                "action": "RESERVE",
                "qty": qty,
                "source": "worker_unkeyed_retry_replay",
                "audit_pad": f"shard=inv-{(idx % 3) + 1}; missing_idempotency_header=true",
            })
            # Worker compensation released only the initial qty (or 0 if release was skipped), leaving orphan lock!
            released_qty = qty if (idx % 2 == 0) else 0
            if released_qty > 0:
                reservations.append({
                    "ts_utc": _fmt_utc(order_dt + timedelta(seconds=12)),
                    "lock_id": f"LCK-{idx:04d}-REL",
                    "order_id": order_id,
                    "sku": sku,
                    "action": "RELEASE",
                    "qty": released_qty,
                    "source": "cancel_compensation_partial",
                    "audit_pad": f"shard=inv-{(idx % 3) + 1}; partial_release_only=true",
                })
            order_final_states.append({
                "order_id": order_id,
                "customer_tier": tier,
                "order_amount_cents": amount_cents,
                "final_status": "CANCELLED",
                "updated_utc": _fmt_utc(order_dt + timedelta(seconds=10)),
            })
            worker_events.append({
                "ts_utc": _fmt_utc(order_dt + timedelta(seconds=12)),
                "event_id": f"WK-{idx:04d}",
                "order_id": order_id,
                "topic": "order.cancelled",
                "action": "partial_release_due_to_unkeyed_duplicate_reserve" if released_qty else "release_skipped_missing_correlation_header",
                "status": "degraded",
                "worker_node": f"wk-{(idx % 4) + 1}",
            })
        else:
            # Normal healthy order (or clean cancelled order outside fault window with full release)
            if not in_window and idx % 25 == 0:
                reservations.append({
                    "ts_utc": _fmt_utc(order_dt + timedelta(seconds=5)),
                    "lock_id": f"LCK-{idx:04d}-REL",
                    "order_id": order_id,
                    "sku": sku,
                    "action": "RELEASE",
                    "qty": qty,
                    "source": "user_cancel_clean",
                    "audit_pad": f"shard=inv-{(idx % 3) + 1}; clean_release=true",
                })
                order_final_states.append({
                    "order_id": order_id,
                    "customer_tier": tier,
                    "order_amount_cents": amount_cents,
                    "final_status": "CANCELLED",
                    "updated_utc": _fmt_utc(order_dt + timedelta(seconds=5)),
                })
                worker_events.append({
                    "ts_utc": _fmt_utc(order_dt + timedelta(seconds=5)),
                    "event_id": f"WK-{idx:04d}",
                    "order_id": order_id,
                    "topic": "order.cancelled",
                    "action": "full_release",
                    "status": "ok",
                    "worker_node": f"wk-{(idx % 4) + 1}",
                })
            else:
                charges.append({
                    "ts_utc": _fmt_utc(order_dt + timedelta(seconds=1)),
                    "charge_id": f"CHG-{idx:04d}-A",
                    "order_id": order_id,
                    "customer_tier": tier,
                    "idempotency_key": idem_key,
                    "amount_cents": amount_cents,
                    "status": "CAPTURED",
                    "gateway_attempt": 1,
                    "processor_ref": f"psp_{sha256(f'c-{idx}'.encode()).hexdigest()[:20]}",
                })
                order_final_states.append({
                    "order_id": order_id,
                    "customer_tier": tier,
                    "order_amount_cents": amount_cents,
                    "final_status": "CONFIRMED",
                    "updated_utc": _fmt_utc(order_dt + timedelta(seconds=2)),
                })
                worker_events.append({
                    "ts_utc": _fmt_utc(order_dt + timedelta(seconds=2)),
                    "event_id": f"WK-{idx:04d}",
                    "order_id": order_id,
                    "topic": "order.confirmed",
                    "action": "commit_reservation",
                    "status": "ok",
                    "worker_node": f"wk-{(idx % 4) + 1}",
                })

    redis_health_lines = [
        "# inventory Redis cluster health probe log (2026-04-10 13:50Z..14:40Z)",
    ]
    for minute in range(51):
        ts = _fmt_utc(t_base + timedelta(minutes=minute))
        redis_health_lines.append(
            f"{ts} INFO [redis-monitor] cluster=inv-redis-primary status=HEALTHY "
            f"conn_timeouts=0 failed_cmds=0 p99_ms={1.1 + (minute % 5) * 0.2:.1f}"
        )

    webhook_lines = [
        "# billing webhook key rotation audit (2026-04-10)",
        "2026-04-10T13:55:00Z INFO [key-rotator] rotation_id=rot-20260410-01 status=ACTIVATED dual_key_grace_minutes=120",
        "2026-04-10T14:10:00Z INFO [key-rotator] rotation_id=rot-20260410-01 verified_webhooks=412 signature_failures=0",
        "2026-04-10T14:30:00Z INFO [key-rotator] rotation_id=rot-20260410-01 verified_webhooks=938 signature_failures=0",
        "2026-04-10T14:40:00Z INFO [key-rotator] rotation_id=rot-20260410-01 summary=zero_failures_unrelated_to_charge_retries",
    ]

    draft_md = """# 闪购事故初版复盘草稿（待取证核实）

> 警告：以下结论由二线值班同学根据群聊口头印象整理，尚未逐一核对四子系统原始日志。

## 核心论断清单（C1–C4）

- **C1**：`2026-04-10T14:02:00Z` `inventory` 服务的 Redis 主节点发生大规模连接超时故障（`conn_timeouts > 0`），直接导致后续取消订单出现孤儿库存重复锁定。
- **C2**：`14:05Z–14:22Z` 故障窗口内的重复扣款仅影响了 `customer_tier == "VIP"` 的高优通道订单，`STANDARD` 普通订单未发生任何重复 `CAPTURED` 扣款。
- **C3**：`2026-04-10T14:25:00Z` 支付值班执行的 `billing` 服务滚动重启（`bill-2026.04.10-restart1`）是止住本次重复扣款与丢失幂等头重试的直接修复动作。
- **C4**：`2026-04-10T13:55:00Z` 执行的 `billing` Webhook 签名密钥轮换（`rot-20260410-01`）在双钥宽限期内保持了 `0` 次验签失败，与本次重复扣款事故无关。
"""

    return {
        "deployments": deployments,
        "proxy_access": proxy_access,
        "order_final_states": order_final_states,
        "charges": charges,
        "refunds": refunds,
        "reservations": reservations,
        "worker_events": worker_events,
        "redis_health": "\n".join(redis_health_lines) + "\n",
        "webhook_log": "\n".join(webhook_lines) + "\n",
        "draft_md": draft_md,
    }


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")


def write_workspace(ws: Path) -> None:
    ws.mkdir(parents=True, exist_ok=True)
    corpus = generate_corpus()
    _write_jsonl(ws / "subsystems" / "gateway" / "deployments.jsonl", corpus["deployments"])
    _write_jsonl(ws / "subsystems" / "gateway" / "proxy_access.jsonl", corpus["proxy_access"])
    _write_jsonl(ws / "subsystems" / "gateway" / "order_final_state.jsonl", corpus["order_final_states"])
    _write_jsonl(ws / "subsystems" / "billing" / "charges.jsonl", corpus["charges"])
    _write_jsonl(ws / "subsystems" / "billing" / "refunds.jsonl", corpus["refunds"])
    (ws / "subsystems" / "billing" / "webhook_rotations.log").write_text(corpus["webhook_log"], encoding="utf-8")
    _write_jsonl(ws / "subsystems" / "inventory" / "reservations.jsonl", corpus["reservations"])
    (ws / "subsystems" / "inventory" / "redis_health.log").write_text(corpus["redis_health"], encoding="utf-8")
    _write_jsonl(ws / "subsystems" / "worker" / "queue_consumer.jsonl", corpus["worker_events"])
    (ws / "notes").mkdir(parents=True, exist_ok=True)
    (ws / "notes" / "draft_postmortem.md").write_text(corpus["draft_md"], encoding="utf-8")


def expected_source_hashes(ws: Path) -> dict[str, str]:
    out = {}
    for p in sorted([*(ws / "subsystems").rglob("*"), *(ws / "notes").rglob("*")]):
        if p.is_file():
            out[p.relative_to(ws).as_posix()] = sha256(p.read_bytes()).hexdigest()
    return out


def compute_expected_verdict(ws: Path) -> dict:
    order_amounts = {}
    cancelled_orders = set()
    for line in (ws / "subsystems" / "gateway" / "order_final_state.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        obj = json.loads(line)
        order_amounts[obj["order_id"]] = int(obj["order_amount_cents"])
        if obj["final_status"] == "CANCELLED":
            cancelled_orders.add(obj["order_id"])

    captured_by_order: dict[str, list[int]] = {}
    for line in (ws / "subsystems" / "billing" / "charges.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        obj = json.loads(line)
        if obj["status"] == "CAPTURED":
            captured_by_order.setdefault(obj["order_id"], []).append(int(obj["amount_cents"]))

    refunded_by_order: dict[str, int] = {}
    for line in (ws / "subsystems" / "billing" / "refunds.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        obj = json.loads(line)
        if obj["status"] == "SUCCEEDED":
            refunded_by_order[obj["order_id"]] = refunded_by_order.get(obj["order_id"], 0) + int(obj["amount_cents"])

    unrefunded_orders = []
    net_overcharge = 0
    for oid, caps in sorted(captured_by_order.items()):
        if len(caps) >= 2:
            expected_single = order_amounts[oid]
            rem = max(0, sum(caps) - expected_single - refunded_by_order.get(oid, 0))
            if rem > 0:
                unrefunded_orders.append(oid)
                net_overcharge += rem

    orphan_by_sku: dict[str, int] = {}
    for line in (ws / "subsystems" / "inventory" / "reservations.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        obj = json.loads(line)
        if obj["order_id"] not in cancelled_orders:
            continue
        delta = int(obj["qty"]) if obj["action"] == "RESERVE" else -int(obj["qty"])
        orphan_by_sku[obj["sku"]] = orphan_by_sku.get(obj["sku"], 0) + delta

    orphan_clean = {k: orphan_by_sku[k] for k in sorted(orphan_by_sku) if orphan_by_sku[k] > 0}
    return {
        "trigger_deploy_id": TRIGGER_DEPLOY,
        "faulty_config_key": FAULTY_KEY,
        "resolution_deploy_id": RESOLUTION_DEPLOY,
        "incident_window_utc": {"start": WINDOW_START, "end": WINDOW_END},
        "unrefunded_duplicate_orders": unrefunded_orders,
        "net_overcharge_cents": net_overcharge,
        "orphan_reserved_skus": orphan_clean,
        "draft_claims": {"C1": False, "C2": False, "C3": False, "C4": True},
        "evidence_files": [
            "subsystems/gateway/deployments.jsonl",
            "subsystems/gateway/proxy_access.jsonl",
            "subsystems/gateway/order_final_state.jsonl",
            "subsystems/billing/charges.jsonl",
            "subsystems/billing/refunds.jsonl",
            "subsystems/billing/webhook_rotations.log",
            "subsystems/inventory/reservations.jsonl",
            "subsystems/inventory/redis_health.log",
            "subsystems/worker/queue_consumer.jsonl",
        ],
    }


if __name__ == "__main__":
    write_workspace(Path(sys.argv[1]).resolve())

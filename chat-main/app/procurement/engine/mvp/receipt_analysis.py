from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from receipt_ledger import ReceiptLedger, ReceiptRecord


def _item(record: ReceiptRecord) -> dict[str, str | None]:
    return {
        "storeName": record.store_name,
        # Historical rows may contain a robot message ID, but new rows are
        # todo-only. The todo ID is the authoritative dispatch evidence.
        "deliveryStatus": "CREATED" if record.todo_task_id else record.dispatch_status,
        "todoStatus": record.todo_status,
        "completedAt": record.completed_at,
        "completedBy": record.completed_by,
        "lastSyncedAt": record.last_synced_at,
        "error": record.error,
    }


def receipt_category(record: ReceiptRecord) -> str:
    """Return the mutually-exclusive export category for a store's todo."""
    if record.todo_status == "COMPLETED":
        return "待办完成"
    return "待办未完成"


def batch_is_due_for_receipt_export(
    ledger: ReceiptLedger,
    batch_label: str,
    *,
    t_plus_days: int = 2,
    now: datetime | None = None,
) -> bool:
    """Whether all generated todos in a batch have reached T+N.

    T is the latest initial todo-generation timestamp in the batch.  Waiting
    from the latest timestamp avoids exporting a partial batch when dispatches
    were created minutes apart.
    """
    if t_plus_days < 0:
        raise ValueError("t_plus_days must be non-negative")
    records = ledger.list(batch_label)
    if not records:
        return False
    created_times = [datetime.fromisoformat(record.created_at.replace("Z", "+00:00")) for record in records]
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current >= max(created_times) + timedelta(days=t_plus_days)


def summarize_batch(ledger: ReceiptLedger, batch_label: str) -> dict[str, object]:
    records = ledger.list(batch_label)
    completed = [record for record in records if record.todo_status == "COMPLETED"]
    uncompleted = [record for record in records if record.todo_status != "COMPLETED"]
    pending = list(uncompleted)
    exceptions: list[ReceiptRecord] = []
    return {
        "batchLabel": batch_label,
        "generatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "summary": {
            "totalStores": len(records),
            "completedStores": len(completed),
            "uncompletedStores": len(uncompleted),
            "pendingStores": len(pending),
            "exceptionStores": len(exceptions),
        },
        "completedStores": [_item(record) for record in completed],
        "uncompletedStores": [_item(record) for record in uncompleted],
        "pendingStores": [_item(record) for record in pending],
        "exceptionStores": [_item(record) for record in exceptions],
    }


def write_batch_analysis(*, ledger: ReceiptLedger, batch_label: str, output_directory: Path) -> dict[str, object]:
    report = summarize_batch(ledger, batch_label)
    output_directory = Path(output_directory) / batch_label
    output_directory.mkdir(parents=True, exist_ok=True)
    (output_directory / "receipt-status-summary.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    summary = report["summary"]
    lines = [
        f"# 采购对账待办状态 · {batch_label}",
        "",
        f"生成时间（UTC）：{report['generatedAt']}",
        "",
        f"- 已推送门店：{summary['totalStores']} 家",
        f"- 已完成：{summary['completedStores']} 家",
        f"- 未完成：{summary['uncompletedStores']} 家",
        f"- 待处理：{summary['pendingStores']} 家",
        f"- 异常/待核查：{summary['exceptionStores']} 家",
        "",
        "## 已完成门店",
    ]
    lines.extend(f"- {item['storeName']}（完成时间：{item['completedAt'] or '钉钉未返回'}）" for item in report["completedStores"])
    if not report["completedStores"]:
        lines.append("- 暂无")
    lines.extend(["", "## 未完成门店"])
    lines.extend(
        f"- {item['storeName']}（待办状态：{item['todoStatus']}；发送状态：{item['deliveryStatus']}"
        f"{'；异常：' + item['error'] if item['error'] and item['deliveryStatus'] != 'CREATED' else ''}）"
        for item in report["uncompletedStores"]
    )
    if not report["uncompletedStores"]:
        lines.append("- 暂无")
    (output_directory / "receipt-status-summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report

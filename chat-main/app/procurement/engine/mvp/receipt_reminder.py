from __future__ import annotations

"""T+2 回执产物生成后提醒对账负责人。

约定：

* 只在该批次的 T+2 最终产物生成后提醒一次，重复运行不会重复发送；
* 提醒对象是对账负责人（receiptOwnerUserIds），不是门店负责人；
* 默认 dry-run：只生成消息指纹与内容，不调用钉钉接口。
"""

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol, Sequence

from dingtalk_adapter import DingTalkApiError
from receipt_ledger import ReceiptLedger, ReceiptRecord


MAX_RECIPIENTS = 20
MAX_LISTED_STORES = 15


class Notifier(Protocol):
    def send_markdown(self, recipient_user_ids: Sequence[str], *, title: str, text: str) -> str: ...


@dataclass(frozen=True)
class ReminderResult:
    batch_label: str
    recipients: tuple[str, ...]
    mode: str
    sent: bool
    skipped: bool
    message_keys: tuple[str, ...]
    text: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "batchLabel": self.batch_label,
            "recipients": list(self.recipients),
            "mode": self.mode,
            "sent": self.sent,
            "skipped": self.skipped,
            "messageKeys": list(self.message_keys),
            "text": self.text,
        }


class ReminderLog:
    """记录每个批次是否已提醒，保证最多发送一次。"""

    def __init__(self, database_path: Path):
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS receipt_notifications (
                    batch_label TEXT PRIMARY KEY,
                    sent_at TEXT NOT NULL,
                    recipients TEXT NOT NULL,
                    message_keys TEXT NOT NULL
                )"""
            )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.database_path, timeout=30)

    def already_sent(self, batch_label: str) -> bool:
        with self._connect() as db:
            row = db.execute(
                "SELECT 1 FROM receipt_notifications WHERE batch_label=?", (batch_label,)
            ).fetchone()
        return row is not None

    def record(self, batch_label: str, recipients: Sequence[str], message_keys: Sequence[str]) -> None:
        with self._connect() as db:
            db.execute(
                """INSERT INTO receipt_notifications (batch_label, sent_at, recipients, message_keys)
                   VALUES (?,?,?,?)
                   ON CONFLICT(batch_label) DO UPDATE SET
                       sent_at=excluded.sent_at,
                       recipients=excluded.recipients,
                       message_keys=excluded.message_keys""",
                (
                    batch_label,
                    datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    json.dumps(list(recipients), ensure_ascii=False),
                    json.dumps(list(message_keys), ensure_ascii=False),
                ),
            )


def build_reminder_text(
    *,
    ledger: ReceiptLedger,
    batch_label: str,
    share_url: str | None = None,
) -> str:
    records = ledger.list(batch_label)
    completed = [record for record in records if record.todo_status == "COMPLETED"]
    pending = [record for record in records if _category(record) == "待办未完成"]

    lines = [
        f"### 采购对账 T+2 回执结果 · {batch_label}",
        "",
        f"- 门店总数：{len(records)}",
        f"- 待办完成：{len(completed)}",
        f"- 待办未完成：{len(pending)}",
    ]
    outstanding = pending
    if outstanding:
        listed = outstanding[:MAX_LISTED_STORES]
        names = "、".join(record.store_name for record in listed)
        suffix = f" 等 {len(outstanding)} 家" if len(outstanding) > len(listed) else ""
        lines.extend(["", f"**待处理门店**：{names}{suffix}"])
    else:
        lines.extend(["", "全部门店均已完成待办。"])
    if share_url:
        lines.extend(["", f"[查看 AI 表格]({share_url})"])
    lines.extend(["", "本条提醒由采购对账系统在 T+2 最终产物生成后自动发送。"])
    return "\n".join(lines)


def notify_receipt_owners(
    *,
    ledger: ReceiptLedger,
    batch_label: str,
    recipients: Sequence[str],
    notifier: Notifier | None = None,
    share_url: str | None = None,
    dry_run: bool = True,
    log: ReminderLog | None = None,
) -> ReminderResult:
    cleaned = tuple(dict.fromkeys(str(value).strip() for value in recipients if str(value).strip()))
    if not cleaned:
        raise ValueError("未配置对账负责人 userId")
    if len(cleaned) > MAX_RECIPIENTS:
        raise ValueError(f"对账负责人数量超过 {MAX_RECIPIENTS} 人限制")

    if log is not None and log.already_sent(batch_label):
        text = build_reminder_text(ledger=ledger, batch_label=batch_label, share_url=share_url)
        return ReminderResult(
            batch_label=batch_label,
            recipients=cleaned,
            mode="dry-run" if dry_run else "live",
            sent=False,
            skipped=True,
            message_keys=(),
            text=text,
        )

    text = build_reminder_text(ledger=ledger, batch_label=batch_label, share_url=share_url)
    if dry_run:
        return ReminderResult(
            batch_label=batch_label,
            recipients=cleaned,
            mode="dry-run",
            sent=False,
            skipped=False,
            message_keys=("dry-run-reminder",),
            text=text,
        )

    if notifier is None:
        raise ValueError("真实提醒需要钉钉客户端")
    message_keys: list[str] = []
    try:
        message_keys.append(
            notifier.send_markdown(list(cleaned), title="采购对账 T+2 回执结果", text=text)
        )
    except DingTalkApiError:
        raise
    if log is not None and message_keys:
        log.record(batch_label, cleaned, message_keys)
    return ReminderResult(
        batch_label=batch_label,
        recipients=cleaned,
        mode="live",
        sent=bool(message_keys),
        skipped=False,
        message_keys=tuple(message_keys),
        text=text,
    )


def _category(record: ReceiptRecord) -> str:
    if record.todo_status == "COMPLETED":
        return "待办完成"
    return "待办未完成"

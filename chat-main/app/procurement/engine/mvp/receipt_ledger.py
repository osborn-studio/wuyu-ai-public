from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import Any, Protocol, Sequence


class TodoReceiptClient(Protocol):
    def get_todo_task(self, *, owner_user_id: str, todo_task_id: str) -> dict[str, Any]: ...

    def list_todo_tasks(self, *, owner_user_id: str, page_size: int = 100) -> list[dict[str, Any]]: ...


TODO_REF_PATTERN = re.compile(r"\[ref:([0-9a-f]{10})\]")


def todo_ref_for_source_id(source_id: str) -> str:
    """Title marker embedded when a todo is created through the DingTalk CLI."""
    return sha256(str(source_id).encode("utf-8")).hexdigest()[:10]


def todo_ref_from_subject(subject: str) -> str | None:
    match = TODO_REF_PATTERN.search(str(subject or ""))
    return match.group(1) if match else None


@dataclass(frozen=True)
class ReceiptRecord:
    batch_label: str
    store_name: str
    recipient_user_id: str
    todo_owner_user_id: str
    file_name: str
    source_id: str
    message_process_key: str | None
    todo_task_id: str | None
    dispatch_status: str
    todo_status: str
    completed_at: str | None
    completed_by: str | None
    provider_updated_at: str | None
    last_synced_at: str | None
    error: str | None
    created_at: str
    updated_at: str


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ReceiptLedger:
    def __init__(self, database_path: Path):
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @contextmanager
    def _connection(self):
        connection = sqlite3.connect(self.database_path)
        connection.row_factory = sqlite3.Row
        try:
            yield connection
            connection.commit()
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connection() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS dingtalk_receipts (
                    source_id TEXT PRIMARY KEY,
                    batch_label TEXT NOT NULL,
                    store_name TEXT NOT NULL,
                    recipient_user_id TEXT NOT NULL,
                    todo_owner_user_id TEXT NOT NULL,
                    file_name TEXT NOT NULL,
                    message_process_key TEXT,
                    todo_task_id TEXT,
                    dispatch_status TEXT NOT NULL,
                    todo_status TEXT NOT NULL,
                    completed_at TEXT,
                    completed_by TEXT,
                    provider_updated_at TEXT,
                    last_synced_at TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )

    def register_dispatch(
        self,
        *,
        batch_label: str,
        store_name: str,
        recipient_user_id: str,
        todo_owner_user_id: str,
        file_name: str,
        source_id: str,
        message_process_key: str | None,
        todo_task_id: str | None,
        error: str | None = None,
        allow_missing_message: bool = True,
    ) -> ReceiptRecord:
        now = utc_now()
        # The receipt lifecycle is keyed by the DingTalk todo.  The old
        # robot-message ID remains nullable for compatibility with existing
        # SQLite rows, but it is no longer required for a successful dispatch.
        is_complete = bool(todo_task_id and not error)
        dispatch_status = "CREATED" if is_complete else "FAILED"
        todo_status = "PENDING" if is_complete else "UNKNOWN"
        with self._connection() as connection:
            connection.execute(
                """
                INSERT INTO dingtalk_receipts (
                    source_id, batch_label, store_name, recipient_user_id, todo_owner_user_id, file_name,
                    message_process_key, todo_task_id, dispatch_status, todo_status, error, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source_id) DO UPDATE SET
                    batch_label=excluded.batch_label, store_name=excluded.store_name,
                    recipient_user_id=excluded.recipient_user_id, todo_owner_user_id=excluded.todo_owner_user_id,
                    file_name=excluded.file_name, message_process_key=COALESCE(excluded.message_process_key, dingtalk_receipts.message_process_key),
                    todo_task_id=COALESCE(excluded.todo_task_id, dingtalk_receipts.todo_task_id),
                    dispatch_status=excluded.dispatch_status, todo_status=CASE WHEN excluded.todo_task_id IS NULL THEN dingtalk_receipts.todo_status ELSE excluded.todo_status END,
                    error=excluded.error, updated_at=excluded.updated_at
                """,
                (source_id, batch_label, store_name, recipient_user_id, todo_owner_user_id, file_name,
                 message_process_key, todo_task_id, dispatch_status, todo_status, error, now, now),
            )
        return self.get(source_id)

    def get(self, source_id: str) -> ReceiptRecord:
        with self._connection() as connection:
            row = connection.execute("SELECT * FROM dingtalk_receipts WHERE source_id = ?", (source_id,)).fetchone()
        if row is None:
            raise KeyError(f"receipt not found: {source_id}")
        return self._row_to_record(row)

    def list(self, batch_label: str | None = None) -> list[ReceiptRecord]:
        with self._connection() as connection:
            if batch_label:
                rows = connection.execute("SELECT * FROM dingtalk_receipts WHERE batch_label = ? ORDER BY store_name", (batch_label,)).fetchall()
            else:
                rows = connection.execute("SELECT * FROM dingtalk_receipts ORDER BY batch_label DESC, store_name").fetchall()
        return [self._row_to_record(row) for row in rows]

    def apply_provider_state(self, source_id: str, task: dict[str, Any]) -> ReceiptRecord:
        status, completed_at, completed_by, provider_updated_at = _task_state(task)
        now = utc_now()
        with self._connection() as connection:
            connection.execute(
                """
                UPDATE dingtalk_receipts
                SET todo_status=?, completed_at=COALESCE(?, completed_at), completed_by=COALESCE(?, completed_by),
                    provider_updated_at=COALESCE(?, provider_updated_at), last_synced_at=?, error=NULL, updated_at=?
                WHERE source_id=?
                """,
                (status, completed_at, completed_by, provider_updated_at, now, now, source_id),
            )
        return self.get(source_id)

    def record_sync_error(self, source_id: str, error: Exception) -> ReceiptRecord:
        now = utc_now()
        safe_error = f"{type(error).__name__}: {str(error)[:500]}"
        with self._connection() as connection:
            connection.execute(
                "UPDATE dingtalk_receipts SET last_synced_at=?, error=?, updated_at=? WHERE source_id=?",
                (now, safe_error, now, source_id),
            )
        return self.get(source_id)

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> ReceiptRecord:
        return ReceiptRecord(**dict(row))


def sync_receipts(ledger: ReceiptLedger, client: TodoReceiptClient, *, batch_label: str | None = None) -> list[ReceiptRecord]:
    updated: list[ReceiptRecord] = []
    for record in ledger.list(batch_label):
        if record.dispatch_status != "CREATED" or not record.todo_task_id:
            continue
        try:
            task = client.get_todo_task(owner_user_id=record.todo_owner_user_id, todo_task_id=record.todo_task_id)
            updated.append(ledger.apply_provider_state(record.source_id, task))
        except Exception as error:
            updated.append(ledger.record_sync_error(record.source_id, error))
    return updated


def backfill_manifest(ledger: ReceiptLedger, client: TodoReceiptClient, *, manifest_path: Path, batch_label: str) -> list[ReceiptRecord]:
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    entries = manifest.get("entries")
    if not isinstance(entries, list):
        raise ValueError("manifest must contain entries")
    owners: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("excluded") or not entry.get("active") or not entry.get("routeFound"):
            continue
        user_id = str(entry.get("storeUserId", "")).strip()
        file_name = str(entry.get("fileName", "")).strip()
        if user_id and file_name:
            owners.setdefault(user_id, []).append(entry)
    recovered: list[ReceiptRecord] = []
    for owner_user_id, owner_entries in owners.items():
        try:
            tasks = client.list_todo_tasks(owner_user_id=owner_user_id)
            tasks_by_source = {
                str(task.get("sourceId")): task for task in tasks if task.get("sourceId")
            }
            # Todos created through the DingTalk CLI carry no sourceId, so the
            # title marker written at creation time is the fallback match key.
            tasks_by_ref: dict[str, dict[str, Any]] = {}
            for task in tasks:
                ref = todo_ref_from_subject(str(task.get("subject", "")))
                if ref:
                    tasks_by_ref.setdefault(ref, task)
            list_error: Exception | None = None
        except Exception as error:
            tasks_by_source, tasks_by_ref, list_error = {}, {}, error
        for entry in owner_entries:
            file_name = str(entry["fileName"])
            source_id = "purchase-reconciliation:store-file:" + sha256(f"{owner_user_id}|{file_name}".encode("utf-8")).hexdigest()
            task = tasks_by_source.get(source_id) or tasks_by_ref.get(
                todo_ref_for_source_id(source_id)
            )
            task_id = str(task.get("id", "")).strip() if task else None
            error = None if task_id else (f"{type(list_error).__name__}: {list_error}" if list_error else "历史待办未找到")
            record = ledger.register_dispatch(
                batch_label=batch_label, store_name=str(entry.get("sourceStoreName", "")), recipient_user_id=owner_user_id,
                todo_owner_user_id=owner_user_id, file_name=file_name, source_id=source_id,
                message_process_key=None, todo_task_id=task_id, error=error,
                allow_missing_message=True,
            )
            recovered.append(ledger.apply_provider_state(source_id, task) if task else record)
    return recovered


def write_receipt_report(*, ledger: ReceiptLedger, batch_label: str, output_path: Path) -> None:
    """Write the portable T+2 Excel export with no filled data cells."""
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
        from openpyxl.utils import get_column_letter
    except ImportError as error:
        raise RuntimeError("openpyxl is required to generate 待办回执明细.xlsx") from error

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    workbook.remove(workbook.active)
    categories = ("待办完成", "待办未完成")
    headers = (
        "门店名称", "批次", "待办创建时间", "待办状态", "完成时间",
        "完成执行人", "最后同步时间", "文件名", "异常原因",
    )
    widths = (24, 16, 22, 14, 22, 22, 22, 42, 36)
    header_fill = PatternFill(fill_type="solid", fgColor="4472C4")
    header_font = Font(bold=True, color="FFFFFF")
    title_font = Font(bold=True, color="FFFFFF", size=14)
    border = Border(
        left=Side(style="thin", color="D9E2F3"), right=Side(style="thin", color="D9E2F3"),
        top=Side(style="thin", color="D9E2F3"), bottom=Side(style="thin", color="D9E2F3"),
    )

    def category(record: ReceiptRecord) -> str:
        if record.todo_status == "COMPLETED":
            return "待办完成"
        return "待办未完成"

    records = ledger.list(batch_label)
    for category_name in categories:
        sheet = workbook.create_sheet(category_name)
        sheet.sheet_view.showGridLines = False
        sheet.merge_cells("A1:I1")
        title = sheet["A1"]
        title.value = f"采购对账待办回执明细 · {batch_label} · {category_name}"
        title.fill, title.font = header_fill, title_font
        title.alignment = Alignment(horizontal="center", vertical="center")
        sheet.row_dimensions[1].height = 26
        for column, header in enumerate(headers, 1):
            cell = sheet.cell(3, column, header)
            cell.fill, cell.font, cell.border = header_fill, header_font, border
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            sheet.column_dimensions[get_column_letter(column)].width = widths[column - 1]
        row_number = 4
        for record in records:
            if category(record) != category_name:
                continue
            values = (
                record.store_name, record.batch_label, record.created_at, record.todo_status,
                record.completed_at, record.completed_by, record.last_synced_at,
                record.file_name, record.error,
            )
            for column, value in enumerate(values, 1):
                cell = sheet.cell(row_number, column, value)
                # Deliberately do not set a fill on data cells.
                cell.border = border
                cell.alignment = Alignment(vertical="center", wrap_text=True)
            row_number += 1
        sheet.freeze_panes = "A4"
        sheet.auto_filter.ref = f"A3:I{max(3, row_number - 1)}"
    workbook.save(output_path)


def _task_state(task: dict[str, Any]) -> tuple[str, str | None, str | None, str | None]:
    completed = task.get("isDone") is True or task.get("done") is True or str(task.get("status", "")).upper() in {"DONE", "COMPLETED"}
    completed_at = _first_text(task, "completedTime", "completedAt", "finishTime", "doneTime")
    completed_by = _first_text(task, "completedBy", "executorId", "doneBy", "modifierId")
    provider_updated_at = _first_text(task, "modifiedTime", "updatedTime", "updateTime")
    return ("COMPLETED" if completed else "PENDING", completed_at, completed_by, provider_updated_at)


def _first_text(data: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = data.get(key)
        if value is None or isinstance(value, bool):
            continue
        if isinstance(value, (int, float)) and value == 0:
            continue
        text = str(value).strip()
        if text and text != "0":
            return text
    return None

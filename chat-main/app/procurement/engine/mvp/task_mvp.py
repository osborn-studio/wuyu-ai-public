from __future__ import annotations

import hashlib
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol


class TaskStatus(StrEnum):
    PENDING = "PENDING"
    SENT = "SENT"
    ACKNOWLEDGED = "ACKNOWLEDGED"
    UNMAPPED = "UNMAPPED"


@dataclass(frozen=True)
class Anomaly:
    store_name: str
    date: str
    system_amount: float | None
    supplier_amount: float | None
    difference: float
    system_product: str = ""
    supplier_product: str = ""


@dataclass(frozen=True)
class DailyDetail:
    """One store-day reconciliation row for the per-store notification file."""

    store_name: str
    date: str
    system_amount: float
    supplier_amount: float
    difference: float


@dataclass(frozen=True)
class Task:
    id: str
    run_id: str
    store_name: str
    department_id: str | None
    recipient_user_id: str | None
    anomaly_count: int
    net_difference: float
    status: TaskStatus
    acknowledged_by: str | None = None
    acknowledged_at: str | None = None
    sent_at: str | None = None
    provider_message_id: str | None = None


class DingTalkNotifier(Protocol):
    def send(self, task: Task) -> str: ...


class MockDingTalkNotifier:
    """用于本地验收的安全通知出口，不会调用外部钉钉接口。"""

    def __init__(self):
        self.messages: list[dict[str, str]] = []

    def send(self, task: Task) -> str:
        content = (
            "【供应商甲异常待办】\n"
            f"门店：{task.store_name}\n"
            f"异常条数：{task.anomaly_count}\n"
            f"净差异：{task.net_difference:,.2f}\n"
            f"待办编号：{task.id}"
        )
        self.messages.append(
            {
                "taskId": task.id,
                "recipientUserId": task.recipient_user_id or "",
                "content": content,
            }
        )
        return f"mock-{task.id}"


def normalize_store(value: str) -> str:
    text = str(value or "").strip()
    text = text.replace("（", "(").replace("）", ")")
    text = text.replace("·", ".").replace("・", ".").replace("•", ".")
    text = re.sub(r"\s+", "", text)
    return text


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_anomalies_from_workbook(workbook_path: Path) -> list[Anomaly]:
    return _load_item_detail_rows_from_workbook(workbook_path, "异常差异明细")


def load_unreconciled_item_details_from_workbook(workbook_path: Path) -> list[Anomaly]:
    """Read the pre-offset item-level differences for the store notification file."""
    try:
        return _load_item_detail_rows_from_workbook(workbook_path, "未进行平账的物品级细节差异")
    except ValueError as error:
        # The current reconciliation workbook exposes the same rows as
        # "异常差异明细"; keep dispatch compatible with both formats.
        if "工作簿缺少 '未进行平账的物品级细节差异' sheet" not in str(error):
            raise
        return _load_item_detail_rows_from_workbook(workbook_path, "异常差异明细")


def _load_item_detail_rows_from_workbook(workbook_path: Path, sheet_name: str) -> list[Anomaly]:
    from openpyxl import load_workbook
    workbook_path = Path(workbook_path)
    if workbook_path.suffix.lower() != ".xlsx":
        raise ValueError("仅支持 .xlsx 对账结果工作簿")
    if not workbook_path.is_file():
        raise FileNotFoundError(f"未找到工作簿: {workbook_path}")

    workbook = load_workbook(workbook_path, read_only=True, data_only=True)
    try:
        if sheet_name not in workbook.sheetnames:
            raise ValueError(f"工作簿缺少 '{sheet_name}' sheet")
        sheet = workbook[sheet_name]
        rows = sheet.iter_rows(values_only=True)
        header = next(rows, None)
        if header is None:
            return []
        indexes = {str(value).strip(): index for index, value in enumerate(header) if value is not None}
        push_layout = [
            "门店名称",
            "日期",
            "商品名",
            "入库金额",
            "供应商送货金额",
            "差异",
        ]
        required = [
            "门店名称",
            "日期",
            "美团系统商品",
            "美团未平金额",
            "供应商商品",
            "供应商未平金额",
            "金额差异(美团-供应商)",
        ]
        if all(name in indexes for name in push_layout):
            indexes.update(
                {
                    "美团系统商品": indexes["商品名"],
                    "供应商商品": indexes["商品名"],
                    "美团未平金额": indexes["入库金额"],
                    "供应商未平金额": indexes["供应商送货金额"],
                    "金额差异(美团-供应商)": indexes["差异"],
                }
            )
        else:
            missing = [name for name in required if name not in indexes]
            if missing:
                raise ValueError(f"{sheet_name} 缺少必要列: {', '.join(missing)}")

        anomalies: list[Anomaly] = []
        for row in rows:
            store_name = str(row[indexes["门店名称"]] or "").strip()
            difference = _as_float(row[indexes["金额差异(美团-供应商)"]])
            if not store_name or abs(difference) < 0.005:
                continue
            anomalies.append(
                Anomaly(
                    store_name=store_name,
                    date=str(row[indexes["日期"]] or "").strip(),
                    system_amount=_as_optional_float(row[indexes["美团未平金额"]]),
                    supplier_amount=_as_optional_float(row[indexes["供应商未平金额"]]),
                    difference=round(difference, 2),
                    system_product=str(row[indexes["美团系统商品"]] or "").strip(),
                    supplier_product=str(row[indexes["供应商商品"]] or "").strip(),
                )
            )
        return anomalies
    finally:
        workbook.close()


def load_daily_details_from_workbook(workbook_path: Path) -> list[DailyDetail]:
    """Read the final daily-detail sheet without inferring rows from anomalies."""
    from openpyxl import load_workbook
    workbook_path = Path(workbook_path)
    if workbook_path.suffix.lower() != ".xlsx":
        raise ValueError("仅支持 .xlsx 对账结果工作簿")
    if not workbook_path.is_file():
        raise FileNotFoundError(f"未找到工作簿: {workbook_path}")

    workbook = load_workbook(workbook_path, read_only=True, data_only=True)
    try:
        if "每日明细" not in workbook.sheetnames:
            raise ValueError("工作簿缺少 '每日明细' sheet")
        sheet = workbook["每日明细"]
        rows = sheet.iter_rows(values_only=True)
        header = next(rows, None)
        if header is None:
            return []
        indexes = {str(value).strip(): index for index, value in enumerate(header) if value is not None}
        required = ["门店名称", "日期", "入库金额", "供应商送货金额", "差异"]
        legacy = ["门店名称", "日期", "美团系统金额", "供应商信息金额", "差异"]
        if all(name in indexes for name in legacy) and not all(name in indexes for name in required):
            indexes.update({
                "入库金额": indexes["美团系统金额"],
                "供应商送货金额": indexes["供应商信息金额"],
            })
        missing = [name for name in required if name not in indexes]
        if missing:
            raise ValueError(f"每日明细缺少必要列: {', '.join(missing)}")

        details: list[DailyDetail] = []
        for row in rows:
            store_name = str(row[indexes["门店名称"]] or "").strip()
            if not store_name:
                continue
            details.append(
                DailyDetail(
                    store_name=store_name,
                    date=str(row[indexes["日期"]] or "").strip(),
                    system_amount=_as_float(row[indexes["入库金额"]]),
                    supplier_amount=_as_float(row[indexes["供应商送货金额"]]),
                    difference=round(_as_float(row[indexes["差异"]]), 2),
                )
            )
        return details
    finally:
        workbook.close()


def build_route_template(anomalies: list[Anomaly]) -> dict[str, dict[str, str]]:
    stores = {str(anomaly.store_name).strip() for anomaly in anomalies if normalize_store(anomaly.store_name)}
    return {
        store_name: {"departmentId": "", "storeUserId": ""}
        for store_name in sorted(stores)
    }


def _as_optional_float(value: Any) -> float | None:
    if value is None or str(value).strip() == "":
        return None
    return _as_float(value)


def _as_float(value: Any) -> float:
    try:
        return float(str(value).replace(",", "").replace("￥", "").replace("¥", "").strip())
    except (TypeError, ValueError) as error:
        raise ValueError(f"无法解析金额: {value!r}") from error


class TaskRepository:
    def __init__(self, database_path: Path):
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path)
        connection.row_factory = sqlite3.Row
        return connection

    @contextmanager
    def _connection(self):
        connection = self._connect()
        try:
            yield connection
            connection.commit()
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connection() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    store_key TEXT NOT NULL,
                    store_name TEXT NOT NULL,
                    department_id TEXT,
                    recipient_user_id TEXT,
                    anomaly_count INTEGER NOT NULL,
                    net_difference REAL NOT NULL,
                    status TEXT NOT NULL,
                    acknowledged_by TEXT,
                    acknowledged_at TEXT,
                    sent_at TEXT,
                    provider_message_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(run_id, store_key)
                )
                """
            )

    def upsert_task(self, task: Task) -> Task:
        now = utc_now()
        with self._connection() as connection:
            connection.execute(
                """
                INSERT INTO tasks (
                    id, run_id, store_key, store_name, department_id,
                    recipient_user_id, anomaly_count, net_difference, status,
                    acknowledged_by, acknowledged_at, sent_at, provider_message_id,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id, store_key) DO UPDATE SET
                    store_name = excluded.store_name,
                    department_id = excluded.department_id,
                    recipient_user_id = excluded.recipient_user_id,
                    anomaly_count = excluded.anomaly_count,
                    net_difference = excluded.net_difference,
                    status = CASE
                        WHEN tasks.status IN ('SENT', 'ACKNOWLEDGED') THEN tasks.status
                        ELSE excluded.status
                    END,
                    updated_at = excluded.updated_at
                """,
                (
                    task.id,
                    task.run_id,
                    normalize_store(task.store_name),
                    task.store_name,
                    task.department_id,
                    task.recipient_user_id,
                    task.anomaly_count,
                    task.net_difference,
                    task.status.value,
                    task.acknowledged_by,
                    task.acknowledged_at,
                    task.sent_at,
                    task.provider_message_id,
                    now,
                    now,
                ),
            )
        return self.get_task_by_run_and_store(task.run_id, task.store_name)

    def get_task(self, task_id: str) -> Task:
        with self._connection() as connection:
            row = connection.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            raise KeyError(f"任务不存在: {task_id}")
        return self._row_to_task(row)

    def get_task_by_run_and_store(self, run_id: str, store_name: str) -> Task:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM tasks WHERE run_id = ? AND store_key = ?",
                (run_id, normalize_store(store_name)),
            ).fetchone()
        if row is None:
            raise KeyError(f"任务不存在: {run_id}/{store_name}")
        return self._row_to_task(row)

    def list_tasks(self, status: TaskStatus | None = None) -> list[Task]:
        query = "SELECT * FROM tasks"
        values: tuple[Any, ...] = ()
        if status is not None:
            query += " WHERE status = ?"
            values = (status.value,)
        query += " ORDER BY created_at DESC, store_name ASC"
        with self._connection() as connection:
            rows = connection.execute(query, values).fetchall()
        return [self._row_to_task(row) for row in rows]

    def acknowledge(self, task_id: str, actor_user_id: str) -> Task:
        task = self.get_task(task_id)
        if task.recipient_user_id != actor_user_id:
            raise PermissionError("只有该待办的钉钉负责人可以确认")
        if task.status == TaskStatus.UNMAPPED:
            raise ValueError("未映射待办不能确认")
        with self._connection() as connection:
            connection.execute(
                """
                UPDATE tasks
                SET status = ?, acknowledged_by = ?, acknowledged_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (TaskStatus.ACKNOWLEDGED.value, actor_user_id, utc_now(), utc_now(), task_id),
            )
        return self.get_task(task_id)

    def mark_sent(self, task_id: str, provider_message_id: str) -> Task:
        task = self.get_task(task_id)
        if task.status != TaskStatus.PENDING:
            raise ValueError("只有待发送任务可以标记为已发送")
        with self._connection() as connection:
            connection.execute(
                """
                UPDATE tasks
                SET status = ?, sent_at = ?, provider_message_id = ?, updated_at = ?
                WHERE id = ?
                """,
                (TaskStatus.SENT.value, utc_now(), provider_message_id, utc_now(), task_id),
            )
        return self.get_task(task_id)

    @staticmethod
    def _row_to_task(row: sqlite3.Row) -> Task:
        return Task(
            id=row["id"],
            run_id=row["run_id"],
            store_name=row["store_name"],
            department_id=row["department_id"],
            recipient_user_id=row["recipient_user_id"],
            anomaly_count=row["anomaly_count"],
            net_difference=row["net_difference"],
            status=TaskStatus(row["status"]),
            acknowledged_by=row["acknowledged_by"],
            acknowledged_at=row["acknowledged_at"],
            sent_at=row["sent_at"],
            provider_message_id=row["provider_message_id"],
        )


class TaskService:
    def __init__(
        self,
        repository: TaskRepository,
        routes: dict[str, dict[str, str]],
        departments: dict[str, dict[str, str]],
    ):
        self.repository = repository
        self.routes = {normalize_store(store): route for store, route in routes.items()}
        self.departments = departments

    def create_tasks(self, run_id: str, anomalies: list[Anomaly]) -> list[Task]:
        grouped: dict[str, list[Anomaly]] = {}
        names: dict[str, str] = {}
        for anomaly in anomalies:
            store_key = normalize_store(anomaly.store_name)
            if not store_key:
                continue
            grouped.setdefault(store_key, []).append(anomaly)
            names.setdefault(store_key, anomaly.store_name)

        return [
            self.repository.upsert_task(self._build_task(run_id, names[store_key], rows))
            for store_key, rows in sorted(grouped.items())
        ]

    def acknowledge(self, task_id: str, actor_user_id: str) -> Task:
        return self.repository.acknowledge(task_id, actor_user_id)

    def dispatch_pending(self, notifier: DingTalkNotifier) -> list[Task]:
        sent: list[Task] = []
        for task in self.repository.list_tasks(TaskStatus.PENDING):
            if not task.recipient_user_id:
                continue
            provider_message_id = notifier.send(task)
            sent.append(self.repository.mark_sent(task.id, provider_message_id))
        return sent

    def _build_task(self, run_id: str, store_name: str, anomalies: list[Anomaly]) -> Task:
        route = self.routes.get(normalize_store(store_name), {})
        department_id = route.get("departmentId") or None
        # 推送对象以钉钉“门店手机”成员为准，不再使用店长或部门负责人回退。
        recipient_user_id = route.get("storeUserId") or None
        if department_id and department_id not in self.departments:
            recipient_user_id = None
        status = TaskStatus.PENDING if recipient_user_id else TaskStatus.UNMAPPED
        digest = hashlib.sha256(f"{run_id}|{normalize_store(store_name)}".encode("utf-8")).hexdigest()[:16]
        return Task(
            id=f"task-{digest}",
            run_id=run_id,
            store_name=store_name,
            department_id=department_id,
            recipient_user_id=recipient_user_id,
            anomaly_count=len(anomalies),
            net_difference=round(sum(item.difference for item in anomalies), 2),
            status=status,
        )

from __future__ import annotations

import hashlib
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path

from openpyxl import load_workbook


SYSTEM_HEADERS = {"往来单位", "采购机构", "出入库单据日期", "物品名称", "结算金额"}
SUPPLIER_HEADERS = {"客户名称", "商品名称", "金额小计", "审核日期", "单据备注"}


class JobStatus(StrEnum):
    DISCOVERED = "DISCOVERED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


@dataclass(frozen=True)
class SourceFiles:
    supplier_file: Path
    system_file: Path


@dataclass(frozen=True)
class AutomationJob:
    id: str
    batch_id: str
    fingerprint: str
    source_directory: Path
    status: JobStatus
    result_path: Path | None = None
    error: str | None = None


def discover_source_files(batch_directory: Path) -> SourceFiles:
    batch_directory = Path(batch_directory)
    if not batch_directory.is_dir():
        raise FileNotFoundError(f"批次目录不存在: {batch_directory}")

    supplier_file: Path | None = None
    system_file: Path | None = None
    for path in sorted(batch_directory.glob("*.xlsx")):
        if path.name.startswith("~$"):
            continue
        headers = _read_headers(path)
        if SUPPLIER_HEADERS.issubset(headers):
            if supplier_file is not None:
                raise ValueError("一个批次内识别到多份供应商送货明细")
            supplier_file = path
        elif SYSTEM_HEADERS.issubset(headers):
            if system_file is not None:
                raise ValueError("一个批次内识别到多份系统应付明细")
            system_file = path

    if supplier_file is None or system_file is None:
        raise ValueError("批次必须包含一份供应商送货明细和一份系统应付明细")
    return SourceFiles(supplier_file=supplier_file, system_file=system_file)


def batch_fingerprint(source_files: SourceFiles) -> str:
    digest = hashlib.sha256()
    for path in (source_files.supplier_file, source_files.system_file):
        digest.update(path.name.encode("utf-8"))
        with path.open("rb") as file:
            while chunk := file.read(1024 * 1024):
                digest.update(chunk)
    return digest.hexdigest()


def build_store_master_template(workbook_path: Path) -> dict[str, object]:
    workbook_path = Path(workbook_path)
    if not workbook_path.is_file():
        raise FileNotFoundError(f"未找到对账结果: {workbook_path}")
    workbook = load_workbook(workbook_path, read_only=True, data_only=True)
    try:
        if "月度汇总" not in workbook.sheetnames:
            raise ValueError("工作簿缺少 '月度汇总' sheet")
        sheet = workbook["月度汇总"]
        rows = sheet.iter_rows(values_only=True)
        headers = next(rows, None)
        if headers is None:
            raise ValueError("月度汇总为空")
        try:
            store_index = [str(value).strip() if value is not None else "" for value in headers].index("门店名称")
        except ValueError as error:
            raise ValueError("月度汇总缺少 '门店名称' 列") from error
        stores = sorted({str(row[store_index]).strip() for row in rows if row[store_index]})
    finally:
        workbook.close()

    return {
        "version": 1,
        "stores": {
            store_name: {
                "departmentId": "",
                "storeUserId": "",
                "backupUserId": "",
                "active": True,
            }
            for store_name in stores
        },
    }


class AutomationRepository:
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
                CREATE TABLE IF NOT EXISTS automation_jobs (
                    id TEXT PRIMARY KEY,
                    batch_id TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    source_directory TEXT NOT NULL,
                    status TEXT NOT NULL,
                    result_path TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(batch_id, fingerprint)
                )
                """
            )

    def register_job(self, batch_id: str, fingerprint: str, source_directory: Path) -> AutomationJob:
        job_id = f"job-{hashlib.sha256(f'{batch_id}|{fingerprint}'.encode('utf-8')).hexdigest()[:16]}"
        now = _utc_now()
        with self._connection() as connection:
            connection.execute(
                """
                INSERT INTO automation_jobs (
                    id, batch_id, fingerprint, source_directory, status,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(batch_id, fingerprint) DO NOTHING
                """,
                (job_id, batch_id, fingerprint, str(source_directory), JobStatus.DISCOVERED.value, now, now),
            )
        return self.get_job(job_id)

    def get_job(self, job_id: str) -> AutomationJob:
        with self._connection() as connection:
            row = connection.execute("SELECT * FROM automation_jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            raise KeyError(f"作业不存在: {job_id}")
        return self._row_to_job(row)

    def list_jobs(self) -> list[AutomationJob]:
        with self._connection() as connection:
            rows = connection.execute("SELECT * FROM automation_jobs ORDER BY created_at DESC").fetchall()
        return [self._row_to_job(row) for row in rows]

    def claim_job(self, job_id: str) -> AutomationJob:
        with self._connection() as connection:
            updated = connection.execute(
                """
                UPDATE automation_jobs
                SET status = ?, error = NULL, updated_at = ?
                WHERE id = ? AND status IN (?, ?)
                """,
                (JobStatus.RUNNING.value, _utc_now(), job_id, JobStatus.DISCOVERED.value, JobStatus.FAILED.value),
            ).rowcount
        if updated != 1:
            raise ValueError("作业不能被领取：状态不是 DISCOVERED 或 FAILED")
        return self.get_job(job_id)

    def complete_job(self, job_id: str, result_path: Path) -> AutomationJob:
        with self._connection() as connection:
            updated = connection.execute(
                """
                UPDATE automation_jobs
                SET status = ?, result_path = ?, error = NULL, updated_at = ?
                WHERE id = ? AND status = ?
                """,
                (JobStatus.COMPLETED.value, str(result_path), _utc_now(), job_id, JobStatus.RUNNING.value),
            ).rowcount
        if updated != 1:
            raise ValueError("作业不能完成：状态不是 RUNNING")
        return self.get_job(job_id)

    def fail_job(self, job_id: str, error: str) -> AutomationJob:
        safe_error = str(error).replace("\x00", "")[:1000]
        with self._connection() as connection:
            connection.execute(
                """
                UPDATE automation_jobs
                SET status = ?, error = ?, updated_at = ?
                WHERE id = ?
                """,
                (JobStatus.FAILED.value, safe_error, _utc_now(), job_id),
            )
        return self.get_job(job_id)

    @staticmethod
    def _row_to_job(row: sqlite3.Row) -> AutomationJob:
        return AutomationJob(
            id=row["id"],
            batch_id=row["batch_id"],
            fingerprint=row["fingerprint"],
            source_directory=Path(row["source_directory"]),
            status=JobStatus(row["status"]),
            result_path=Path(row["result_path"]) if row["result_path"] else None,
            error=row["error"],
        )


def _read_headers(path: Path) -> set[str]:
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = workbook.active
        rows = sheet.iter_rows(min_row=1, max_row=1, values_only=True)
        try:
            header = next(rows, ())
            next(rows, None)
        finally:
            rows.close()
        return {str(value).strip() for value in header if value is not None}
    finally:
        workbook.close()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

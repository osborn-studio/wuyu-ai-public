from __future__ import annotations

import hashlib
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Iterable


class BatchStatus(str, Enum):
    UPLOADED = "UPLOADED"
    VALIDATING = "VALIDATING"
    RECONCILING = "RECONCILING"
    RECONCILED = "RECONCILED"
    AUDIT_PENDING = "AUDIT_PENDING"
    AUDIT_APPROVED = "AUDIT_APPROVED"
    DISPATCHING = "DISPATCHING"
    DISPATCHED = "DISPATCHED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


TERMINAL = {BatchStatus.DISPATCHED, BatchStatus.CANCELLED}


@dataclass(frozen=True)
class Batch:
    id: str
    supplier: str
    start_date: str
    end_date: str
    operator_user_id: str
    status: BatchStatus
    input_fingerprint: str
    result_path: str | None = None
    error_message: str | None = None
    created_at: str = ""
    updated_at: str = ""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def fingerprint(parts: Iterable[bytes | str]) -> str:
    digest = hashlib.sha256()
    for part in parts:
        value = part.encode("utf-8") if isinstance(part, str) else part
        digest.update(len(value).to_bytes(8, "big"))
        digest.update(value)
    return digest.hexdigest()


def validate_period(start_date: str, end_date: str) -> None:
    try:
        start = datetime.strptime(start_date, "%Y-%m-%d").date()
        end = datetime.strptime(end_date, "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError("日期必须使用 YYYY-MM-DD") from exc
    if start > end:
        raise ValueError("起始日期不能晚于结束日期")


class BatchRepository:
    """Small SQLite repository; worker and API can safely share the same file."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS procurement_batches (
                id TEXT PRIMARY KEY, supplier TEXT NOT NULL, start_date TEXT NOT NULL,
                end_date TEXT NOT NULL, operator_user_id TEXT NOT NULL,
                status TEXT NOT NULL, input_fingerprint TEXT NOT NULL,
                result_path TEXT, error_message TEXT, created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL, UNIQUE(supplier, start_date, end_date, input_fingerprint)
            )""")

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def create(self, batch: Batch) -> Batch:
        with self._connect() as db:
            db.execute("""INSERT INTO procurement_batches
                (id,supplier,start_date,end_date,operator_user_id,status,input_fingerprint,
                 result_path,error_message,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)""", (batch.id, batch.supplier, batch.start_date,
                batch.end_date, batch.operator_user_id, batch.status.value, batch.input_fingerprint,
                batch.result_path, batch.error_message, batch.created_at, batch.updated_at))
        return batch

    def find_by_identity(self, supplier: str, start_date: str, end_date: str,
                         input_fingerprint: str) -> Batch | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM procurement_batches WHERE supplier=? AND start_date=? AND end_date=? AND input_fingerprint=?",
                (supplier, start_date, end_date, input_fingerprint),
            ).fetchone()
        if row is None:
            return None
        return Batch(**{**dict(row), "status": BatchStatus(row["status"])})

    def get(self, batch_id: str) -> Batch:
        with self._connect() as db:
            row = db.execute("SELECT * FROM procurement_batches WHERE id=?", (batch_id,)).fetchone()
        if row is None:
            raise KeyError(batch_id)
        return Batch(**{**dict(row), "status": BatchStatus(row["status"])})

    def transition(self, batch_id: str, status: BatchStatus, *, result_path: str | None = None,
                   error_message: str | None = None) -> Batch:
        current = self.get(batch_id)
        allowed = {
            BatchStatus.UPLOADED: {BatchStatus.VALIDATING, BatchStatus.CANCELLED},
            BatchStatus.VALIDATING: {BatchStatus.RECONCILING, BatchStatus.FAILED},
            BatchStatus.RECONCILING: {BatchStatus.RECONCILED, BatchStatus.FAILED},
            BatchStatus.RECONCILED: {BatchStatus.AUDIT_PENDING, BatchStatus.DISPATCHING},
            BatchStatus.AUDIT_PENDING: {BatchStatus.AUDIT_APPROVED, BatchStatus.CANCELLED},
            BatchStatus.AUDIT_APPROVED: {BatchStatus.DISPATCHING, BatchStatus.CANCELLED},
            BatchStatus.DISPATCHING: {BatchStatus.DISPATCHED, BatchStatus.FAILED},
            BatchStatus.FAILED: {BatchStatus.VALIDATING, BatchStatus.RECONCILING, BatchStatus.DISPATCHING},
        }
        if status not in allowed.get(current.status, set()):
            raise ValueError(f"非法状态转换: {current.status} -> {status}")
        now = utc_now()
        with self._connect() as db:
            db.execute(
                """UPDATE procurement_batches
                   SET status=?, result_path=COALESCE(?,result_path),
                       error_message=?, updated_at=? WHERE id=?""",
                (status.value, result_path, error_message, now, batch_id),
            )
        return self.get(batch_id)

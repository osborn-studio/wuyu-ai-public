from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


UNSET_REGION = "未设置"


def normalize_store(value: str) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    text = text.replace("（", "(").replace("）", ")")
    text = text.replace("·", ".").replace("・", ".").replace("•", ".")
    return re.sub(r"\s+", "", text)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class StoreMasterRepository:
    """Persistent runtime overlay for store responsibility and region data."""

    def __init__(self, database_path: Path, seed_routes: Path, seed_regions: Path):
        self.database_path = Path(database_path)
        self.seed_routes = Path(seed_routes)
        self.seed_regions = Path(seed_regions)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()
        self._seed()

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            yield db
            db.commit()
        finally:
            db.close()

    def _initialize(self) -> None:
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS procurement_store_master (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    store_name TEXT NOT NULL,
                    normalized_name TEXT NOT NULL UNIQUE,
                    reconciliation_name TEXT,
                    normalized_reconciliation_name TEXT,
                    region TEXT,
                    dingtalk_user_id TEXT NOT NULL,
                    dingtalk_mobile TEXT NOT NULL DEFAULT '',
                    active INTEGER NOT NULL DEFAULT 1,
                    source TEXT NOT NULL DEFAULT 'runtime',
                    created_by TEXT NOT NULL DEFAULT '',
                    updated_by TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            columns = {row[1] for row in db.execute("PRAGMA table_info(procurement_store_master)")}
            if "reconciliation_name" not in columns:
                db.execute("ALTER TABLE procurement_store_master ADD COLUMN reconciliation_name TEXT")
            if "normalized_reconciliation_name" not in columns:
                db.execute("ALTER TABLE procurement_store_master ADD COLUMN normalized_reconciliation_name TEXT")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS procurement_store_reconciliation_name_unique ON procurement_store_master(normalized_reconciliation_name) WHERE normalized_reconciliation_name IS NOT NULL")
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS procurement_store_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    store_id INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    before_data TEXT,
                    after_data TEXT,
                    operator_user_id TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )

    def _seed(self) -> None:
        if not self.seed_routes.is_file():
            return
        routes = json.loads(self.seed_routes.read_text(encoding="utf-8"))
        raw_stores = routes.get("stores", routes)
        regions = {}
        if self.seed_regions.is_file():
            regions = json.loads(self.seed_regions.read_text(encoding="utf-8"))
        now = _now()
        with self._connect() as db:
            for name, route in raw_stores.items():
                if not isinstance(name, str) or not isinstance(route, dict):
                    continue
                key = normalize_store(name)
                if not key:
                    continue
                db.execute(
                    """
                    INSERT INTO procurement_store_master
                        (store_name, normalized_name, region, dingtalk_user_id,
                         dingtalk_mobile, active, source, created_at, updated_at)
                    VALUES (?, ?, ?, ?, '', ?, 'seed', ?, ?)
                    ON CONFLICT(normalized_name) DO NOTHING
                    """,
                    (
                        name.strip(),
                        key,
                        regions.get(name),
                        str(route.get("storeUserId") or "").strip(),
                        1 if route.get("active", True) else 0,
                        now,
                        now,
                    ),
                )
                # Refresh only seed rows so operator-maintained runtime overrides survive releases.
                db.execute(
                    """
                    UPDATE procurement_store_master
                    SET region = ?, dingtalk_user_id = ?, active = ?, updated_at = ?
                    WHERE normalized_name = ? AND source = 'seed'
                    """,
                    (
                        regions.get(name),
                        str(route.get("storeUserId") or "").strip(),
                        1 if route.get("active", True) else 0,
                        now,
                        key,
                    ),
                )

    @staticmethod
    def _row(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["active"] = bool(item["active"])
        return item

    def list(self, *, include_inactive: bool = False) -> list[dict[str, Any]]:
        with self._connect() as db:
            query = "SELECT * FROM procurement_store_master"
            if not include_inactive:
                query += " WHERE active = 1"
            query += " ORDER BY store_name COLLATE NOCASE"
            return [self._row(row) for row in db.execute(query).fetchall()]

    def regions(self) -> list[str]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT DISTINCT region FROM procurement_store_master WHERE region IS NOT NULL AND trim(region) <> '' ORDER BY region"
            ).fetchall()
        return [str(row[0]) for row in rows]

    def _audit(self, db: sqlite3.Connection, store_id: int, action: str,
               before: dict[str, Any] | None, after: dict[str, Any] | None, actor: str) -> None:
        db.execute(
            "INSERT INTO procurement_store_audit (store_id, action, before_data, after_data, operator_user_id, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (store_id, action, json.dumps(before, ensure_ascii=False) if before else None,
             json.dumps(after, ensure_ascii=False) if after else None, actor, _now()),
        )

    @staticmethod
    def _validate(store_name: str, user_id: str, region: str | None, mobile: str) -> tuple[str, str, str | None, str]:
        name = str(store_name or "").strip()
        user = str(user_id or "").strip()
        if not name or len(name) > 120:
            raise ValueError("门店名称不能为空且不能超过 120 个字符")
        if any(ord(char) < 32 for char in name):
            raise ValueError("门店名称不能包含控制字符")
        if not user or len(user) > 128 or any(char.isspace() or ord(char) < 32 for char in user):
            raise ValueError("钉钉 UserId 不能为空，且不能包含空格")
        clean_region = str(region).strip() if region is not None else None
        if clean_region == UNSET_REGION:
            clean_region = None
        clean_region = clean_region or None
        if not clean_region:
            raise ValueError("请选择门店所属区域")
        clean_mobile = str(mobile or "").strip()
        return name, user, clean_region, clean_mobile

    @staticmethod
    def _validate_reconciliation_name(value: str | None) -> tuple[str | None, str | None]:
        name = str(value or "").strip() or None
        if name and (len(name) > 120 or any(ord(char) < 32 for char in name)):
            raise ValueError("对账表门店名不能超过 120 个字符或包含控制字符")
        return name, normalize_store(name) if name else None

    @staticmethod
    def _check_name_conflict(db: sqlite3.Connection, name_key: str, alias_key: str | None, store_id: int | None = None) -> None:
        for key in {name_key, alias_key} - {None}:
            row = db.execute(
                "SELECT id FROM procurement_store_master WHERE (normalized_name = ? OR normalized_reconciliation_name = ?) AND id != ?",
                (key, key, store_id or -1),
            ).fetchone()
            if row:
                raise ValueError("门店名称或对账表门店名已被其他记录使用")

    def create(self, *, store_name: str, region: str | None, user_id: str,
               mobile: str = "", reconciliation_name: str | None = None, actor: str = "portal") -> dict[str, Any]:
        name, user, clean_region, clean_mobile = self._validate(store_name, user_id, region, mobile)
        key = normalize_store(name)
        alias, alias_key = self._validate_reconciliation_name(reconciliation_name)
        now = _now()
        with self._connect() as db:
            self._check_name_conflict(db, key, alias_key)
            try:
                cursor = db.execute(
                    "INSERT INTO procurement_store_master (store_name, normalized_name, reconciliation_name, normalized_reconciliation_name, region, dingtalk_user_id, dingtalk_mobile, active, source, created_by, updated_by, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 1, 'runtime', ?, ?, ?, ?)",
                    (name, key, alias, alias_key, clean_region, user, clean_mobile, actor, actor, now, now),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError("该门店已存在") from exc
            item = self._row(db.execute("SELECT * FROM procurement_store_master WHERE id = ?", (cursor.lastrowid,)).fetchone())
            self._audit(db, cursor.lastrowid, "create", None, item, actor)
            return item

    def update(self, store_id: int, *, store_name: str, region: str | None,
               user_id: str, mobile: str = "", reconciliation_name: str | None = None, actor: str = "portal") -> dict[str, Any]:
        name, user, clean_region, clean_mobile = self._validate(store_name, user_id, region, mobile)
        key = normalize_store(name)
        alias, alias_key = self._validate_reconciliation_name(reconciliation_name)
        now = _now()
        with self._connect() as db:
            row = db.execute("SELECT * FROM procurement_store_master WHERE id = ?", (store_id,)).fetchone()
            if row is None:
                raise KeyError(store_id)
            before = self._row(row)
            self._check_name_conflict(db, key, alias_key, store_id)
            try:
                db.execute(
                    "UPDATE procurement_store_master SET store_name = ?, normalized_name = ?, reconciliation_name = ?, normalized_reconciliation_name = ?, region = ?, dingtalk_user_id = ?, dingtalk_mobile = ?, source = 'runtime', updated_by = ?, updated_at = ? WHERE id = ?",
                    (name, key, alias, alias_key, clean_region, user, clean_mobile, actor, now, store_id),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError("该门店名称已被其他记录使用") from exc
            item = self._row(db.execute("SELECT * FROM procurement_store_master WHERE id = ?", (store_id,)).fetchone())
            self._audit(db, store_id, "update", before, item, actor)
            return item

    def set_active(self, store_id: int, active: bool, actor: str = "portal") -> dict[str, Any]:
        with self._connect() as db:
            row = db.execute("SELECT * FROM procurement_store_master WHERE id = ?", (store_id,)).fetchone()
            if row is None:
                raise KeyError(store_id)
            before = self._row(row)
            db.execute("UPDATE procurement_store_master SET active = ?, updated_by = ?, updated_at = ? WHERE id = ?", (1 if active else 0, actor, _now(), store_id))
            item = self._row(db.execute("SELECT * FROM procurement_store_master WHERE id = ?", (store_id,)).fetchone())
            self._audit(db, store_id, "enable" if active else "disable", before, item, actor)
            return item

    def routes(self, *, include_inactive: bool = False) -> dict[str, dict[str, str]]:
        result: dict[str, dict[str, str]] = {}
        for item in self.list(include_inactive=include_inactive):
            route = {
                "departmentId": "",
                "storeUserId": item["dingtalk_user_id"],
                "active": item["active"],
            }
            result[item["store_name"]] = route
            if item["reconciliation_name"]:
                result[item["reconciliation_name"]] = route
        return result

    def region_map(self, *, include_inactive: bool = True) -> dict[str, str]:
        result = {
            item["store_name"]: (item["region"] or UNSET_REGION)
            for item in self.list(include_inactive=include_inactive)
            if item["region"] is not None or item["source"] == "runtime"
        }
        for item in self.list(include_inactive=include_inactive):
            if item["reconciliation_name"]:
                result[item["reconciliation_name"]] = item["region"] or UNSET_REGION
        if self.seed_routes.is_file():
            raw = json.loads(self.seed_routes.read_text(encoding="utf-8"))
            for alias, canonical in (raw.get("routingAliases", {}) or {}).items():
                if canonical in result:
                    result[alias] = result[canonical]
        return result

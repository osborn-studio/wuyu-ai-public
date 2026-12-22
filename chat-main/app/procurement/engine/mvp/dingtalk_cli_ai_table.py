from __future__ import annotations

"""钉钉 AI 表格增量同步（dws CLI transport）。

实现口径与交接包 references/待办回执.md 一致：

* 明细表以 sourceId 作为唯一键，有则更新、无则创建；新批次先清理表格里批次不等于当前批次的旧记录；
* 汇总表每次同步后按批次重算，不保留历史快照；
* 字段名到 fieldId 的映射来自服务器受保护配置，运行时不猜字段；
* 只有配置中 enabled 为真时才产生写入，默认关闭。

本模块只依赖 dws 二进制，不需要钉钉应用密钥；鉴权由 dws auth login 的登录态提供。
"""

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import re
import time
if os.name == "nt":
    import msvcrt
else:
    import fcntl
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from receipt_ledger import ReceiptLedger, ReceiptRecord


MAX_CONFIG_BYTES = 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 90
UPSERT_COMMAND = "+record-upsert-by-key"
QUERY_COMMAND = "+record-query"
DELETE_COMMAND = "+record-delete"
QUERY_PAGE_SIZE = 100
READBACK_RETRY_SECONDS = 4
TRANSIENT_ATTEMPTS = 3
TRANSIENT_RETRY_SECONDS = 6
TRANSIENT_ERROR_MARKERS = (
    "downstream service invocation",
    "retryable\":true",
    "retryable\": true",
    "SYSTEM_ERROR",
)

DETAIL_FIELDS = (
    "区域",
    "门店名称",
    "批次",
    "回执分类",
    "文件发送状态",
    "待办状态",
    "待办创建时间",
    "完成时间",
    "完成执行人",
    "最后同步时间",
    "文件名",
    "异常原因",
)

# 现有表格最少必须具备的列；其余列存在才写入，缺少时跳过而不是报错。
REQUIRED_DETAIL_FIELDS = ("门店名称", "批次")

SUMMARY_FIELDS = (
    "批次",
    "区域",
    "回执状态",
    "门店数",
    "区域内回执占比",
)


class DwsError(RuntimeError):
    """dws 调用失败；消息不包含 token 或密钥。"""


@dataclass(frozen=True)
class TableBinding:
    base_id: str
    table_id: str
    key_field_id: str
    fields: dict[str, str] = field(default_factory=dict)
    field_types: dict[str, str] = field(default_factory=dict)
    table_name: str = ""

    def field_type(self, logical_name: str) -> str:
        return self.field_types.get(logical_name, "text")

    def field_id(self, logical_name: str) -> str | None:
        return self.fields.get(logical_name)

    def missing(self, required: Sequence[str]) -> list[str]:
        return [name for name in required if not self.fields.get(name)]


@dataclass(frozen=True)
class AiTableConfig:
    enabled: bool
    executable: str
    assume_yes: bool
    detail: TableBinding
    summary: TableBinding | None = None
    share_url: str | None = None
    owner_user_ids: tuple[str, ...] = ()
    profile: str | None = None
    t_plus_days: int = 2
    dry_run: bool = False
    store_regions: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class AiTableSyncResult:
    batch_label: str
    inserted: int
    updated: int
    skipped: int
    summary_written: bool
    share_url: str | None
    synthetic_skipped: int = 0
    summary_rows: int = 0
    summary_error: str | None = None
    cleared: int = 0
    lock_busy: bool = False
    unmapped_regions: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "batchLabel": self.batch_label,
            "inserted": self.inserted,
            "updated": self.updated,
            "skipped": self.skipped,
            "summaryWritten": self.summary_written,
            "summaryRows": self.summary_rows,
            "summaryError": self.summary_error,
            "shareUrl": self.share_url,
            "syntheticSkipped": self.synthetic_skipped,
            "cleared": self.cleared,
            "lockBusy": self.lock_busy,
            "unmappedRegions": list(self.unmapped_regions),
        }


SYNTHETIC_PREFIX = "dry-run-"


def is_synthetic(record: ReceiptRecord) -> bool:
    """dry-run 生成的模拟待办绝不能写进真实 AI 表格。"""
    values = (record.message_process_key or "", record.todo_task_id or "")
    return any(value.startswith(SYNTHETIC_PREFIX) for value in values)


def load_ai_table_config(config_path: Path) -> AiTableConfig:
    path = Path(config_path)
    if not path.is_file():
        raise FileNotFoundError(f"未找到钉钉 AI 表格配置: {path}")
    if path.stat().st_size > MAX_CONFIG_BYTES:
        raise ValueError("钉钉 AI 表格配置超过 1 MB 限制")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError("钉钉 AI 表格配置不是有效 JSON") from error
    if not isinstance(raw, dict):
        raise ValueError("钉钉 AI 表格配置必须是 JSON 对象")

    transport = _text(raw.get("transport")) or "dws"
    if transport != "dws":
        raise ValueError(f"不支持的钉钉 AI 表格 transport: {transport}")

    executable = _text(raw.get("dwsExecutable")) or "dws"
    detail = _binding(raw.get("detail"), "detail", required_fields=REQUIRED_DETAIL_FIELDS)
    summary_raw = raw.get("summary")
    summary = _binding(summary_raw, "summary", required_fields=()) if isinstance(summary_raw, dict) else None
    owners = tuple(
        value for value in (_text(item) for item in (raw.get("receiptOwnerUserIds") or [])) if value
    )
    dry_run = bool(raw.get("dryRun", False))
    env_dry_run = os.getenv("DINGTALK_AI_TABLE_DRY_RUN", "").strip().lower()
    if env_dry_run in {"1", "true", "yes", "on"}:
        dry_run = True
    elif env_dry_run in {"0", "false", "no", "off"}:
        dry_run = False
    return AiTableConfig(
        enabled=bool(raw.get("enabled", False)),
        executable=executable,
        assume_yes=bool(raw.get("assumeYes", True)),
        detail=detail,
        summary=summary,
        share_url=_text(raw.get("shareUrl")),
        owner_user_ids=owners,
        profile=_text(raw.get("profile")),
        t_plus_days=_int(raw.get("tPlusDays"), 2),
        dry_run=dry_run,
        store_regions={
            str(store).strip(): str(region).strip()
            for store, region in (raw.get("storeRegions") or {}).items()
            if str(store).strip() and str(region).strip()
        },
    )


def _binding(raw: Any, label: str, *, required_fields: Sequence[str]) -> TableBinding:
    if not isinstance(raw, dict):
        raise ValueError(f"钉钉 AI 表格配置缺少 {label} 对象")
    base_id = _required(raw.get("baseId"), f"{label}.baseId")
    table_id = _required(raw.get("tableId"), f"{label}.tableId")
    key_field_id = _required(raw.get("keyFieldId"), f"{label}.keyFieldId")
    fields_raw = raw.get("fields")
    if not isinstance(fields_raw, dict):
        raise ValueError(f"钉钉 AI 表格配置缺少 {label}.fields 映射")
    fields: dict[str, str] = {}
    field_types: dict[str, str] = {}
    for name, value in fields_raw.items():
        if isinstance(value, dict):
            field_id = _text(value.get("id"))
            field_type = _text(value.get("type")) or "text"
        else:
            field_id = _text(value)
            field_type = "text"
        if not field_id:
            continue
        fields[str(name)] = field_id
        field_types[str(name)] = field_type
    binding = TableBinding(
        base_id=base_id,
        table_id=table_id,
        key_field_id=key_field_id,
        fields=fields,
        field_types=field_types,
        table_name=_text(raw.get("tableName")) or "",
    )
    missing = binding.missing(required_fields)
    if missing:
        raise ValueError(f"钉钉 AI 表格 {label}.fields 缺少字段映射: {', '.join(missing)}")
    return binding


def resolve_executable(config: AiTableConfig) -> str:
    candidate = Path(config.executable)
    if candidate.is_absolute():
        if candidate.is_file():
            return str(candidate)
        raise FileNotFoundError(f"未找到 dws 可执行文件: {candidate}")
    found = shutil.which(config.executable)
    if not found:
        raise FileNotFoundError(f"PATH 中未找到 dws 可执行文件: {config.executable}")
    return found


def run_dws(
    config: AiTableConfig,
    args: Sequence[str],
    *,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    transient_attempts = 1 if _is_create_call(args) else TRANSIENT_ATTEMPTS
    last_error: DwsError | None = None
    for attempt in range(transient_attempts):
        if attempt:
            time.sleep(TRANSIENT_RETRY_SECONDS)
        try:
            return _run_dws_once(config, args, timeout=timeout)
        except DwsError as error:
            if not _is_transient_error(str(error)):
                raise
            last_error = error
    assert last_error is not None
    raise last_error


def _run_dws_once(
    config: AiTableConfig,
    args: Sequence[str],
    *,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    executable = resolve_executable(config)
    command = [executable, *args]
    if config.profile:
        command.extend(["--profile", config.profile])
    command.extend(["--format", "json"])
    completed = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    stdout = (completed.stdout or "").strip()
    stderr = (completed.stderr or "").strip()
    payload: Any = None
    if stdout:
        try:
            payload = json.loads(stdout)
        except json.JSONDecodeError:
            payload = None
    if payload is None:
        detail = _redact(stderr or stdout or "无输出")
        raise DwsError(f"dws 调用失败（exit={completed.returncode}）: {detail[:400]}")
    failure = _envelope_error(payload)
    if failure:
        raise DwsError(f"dws 调用失败: {_redact(failure)[:400]}")
    if completed.returncode not in {0, 7}:
        raise DwsError(f"dws 调用返回异常退出码 {completed.returncode}")
    returned = _unwrap(payload)
    if not isinstance(returned, dict):
        raise DwsError("dws 返回了无法解析的结果结构")
    return returned


def _is_create_call(args: Sequence[str]) -> bool:
    """新增类命令不做整体重试，避免隐藏成功后重放造成重复记录。"""
    return "create" in args


def _is_transient_error(message: str) -> bool:
    """钉钉 AI 表格偶发 downstream 800 / SYSTEM_ERROR，官方标注可重试。"""
    return any(marker in message for marker in TRANSIENT_ERROR_MARKERS)


def upsert_record(
    config: AiTableConfig,
    binding: TableBinding,
    *,
    key_value: str,
    cells: Mapping[str, Any],
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> str | None:
    """按键值创建或更新一条记录，返回 recordId（若返回体包含）。"""
    if not cells:
        raise ValueError("AI 表格写入需要至少一个字段值")
    args = [
        "aitable",
        UPSERT_COMMAND,
        "--base-id",
        binding.base_id,
        "--table-id",
        binding.table_id,
        "--key-field-id",
        binding.key_field_id,
        "--key-value",
        key_value,
        "--cells",
        json.dumps(dict(cells), ensure_ascii=False),
    ]
    if config.assume_yes and not config.dry_run:
        args.append("--yes")
    if config.dry_run:
        args.append("--dry-run")
    try:
        result = run_dws(config, args, timeout=timeout)
    except DwsError as error:
        # 新建记录后上游读回存在延迟，CLI 会把已成功的写入报成
        # "read-back found no record for the unique key"。该记录此时其实
        # 已存在，重试一次会走更新分支并通过校验。
        if "read-back" not in str(error):
            raise
        time.sleep(READBACK_RETRY_SECONDS)
        result = run_dws(config, args, timeout=timeout)
    return _first_string(result, ("recordId", "record_id"))


def query_records(
    config: AiTableConfig,
    binding: TableBinding,
    *,
    field_ids: Sequence[str] = (),
    page_size: int = QUERY_PAGE_SIZE,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> list[dict[str, Any]]:
    """只读查询表格记录，返回 [{recordId, cells}]，按游标翻页取全量。"""
    records: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        args = [
            "aitable",
            QUERY_COMMAND,
            "--base-id",
            binding.base_id,
            "--table-id",
            binding.table_id,
            "--limit",
            str(page_size),
        ]
        if field_ids:
            args.extend(["--field-ids", ",".join(field_ids)])
        if cursor:
            args.extend(["--cursor", cursor])
        result = run_dws(config, args, timeout=timeout)
        page = result.get("records") or result.get("items") or []
        if isinstance(page, list):
            records.extend(item for item in page if isinstance(item, dict))
        next_cursor = _text(result.get("nextCursor"))
        if not result.get("hasMore") or not next_cursor:
            break
        cursor = next_cursor
    return records


def _record_index(
    config: AiTableConfig,
    binding: TableBinding,
    *,
    key_fields: Sequence[str],
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, str]:
    """把表格现有记录按业务键索引成 {业务键: recordId}。"""
    field_ids = [binding.field_id(name) or "" for name in key_fields]
    if not all(field_ids):
        return {}
    index: dict[str, str] = {}
    for record in query_records(config, binding, field_ids=field_ids, timeout=timeout):
        record_id = _text(record.get("recordId"))
        if not record_id:
            continue
        cells = record.get("cells") or {}
        key = "|".join(_cell_text(cells.get(field_id)) for field_id in field_ids)
        index.setdefault(key, record_id)
    return index


def _dedupe_records(
    config: AiTableConfig,
    binding: TableBinding,
    *,
    key_fields: Sequence[str],
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, str]:
    """按业务键建立索引，并删除同一业务键下多余的历史行（保留最早一条）。

    并发或重试可能让同一业务键出现多行；每次同步先自愈，避免表格里出现重复门店。
    """
    field_ids = [binding.field_id(name) or "" for name in key_fields]
    if not all(field_ids):
        return {}
    grouped: dict[str, list[str]] = {}
    for record in query_records(config, binding, field_ids=field_ids, timeout=timeout):
        record_id = _text(record.get("recordId"))
        if not record_id:
            continue
        cells = record.get("cells") or {}
        parts = [_cell_text(cells.get(field_id)) for field_id in field_ids]
        if not any(part.strip() for part in parts):
            # 业务键全空的行无法归属，保留不动，避免误删。
            continue
        key = "|".join(parts)
        grouped.setdefault(key, []).append(record_id)

    duplicates = [
        record_id
        for record_ids in grouped.values()
        for record_id in record_ids[1:]
    ]
    if duplicates:
        delete_records(config, binding, record_ids=duplicates, timeout=timeout)

    return {
        key: record_ids[0]
        for key, record_ids in grouped.items()
        if record_ids
    }


def create_records(
    config: AiTableConfig,
    binding: TableBinding,
    *,
    rows: Sequence[Mapping[str, Any]],
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> list[str]:
    """原子新增记录，不做 CLI 的复合读回校验，返回新建的 recordId。"""
    payload = [{"cells": dict(cells)} for cells in rows if cells]
    if not payload:
        return []
    args = [
        "aitable",
        "record",
        "create",
        "--base-id",
        binding.base_id,
        "--table-id",
        binding.table_id,
        "--records",
        json.dumps(payload, ensure_ascii=False),
    ]
    if config.assume_yes and not config.dry_run:
        args.append("--yes")
    if config.dry_run:
        args.append("--dry-run")
    result = run_dws(config, args, timeout=timeout)
    return _collect_record_ids(result)


def update_records(
    config: AiTableConfig,
    binding: TableBinding,
    *,
    rows: Sequence[tuple[str, Mapping[str, Any]]],
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> int:
    """原子更新记录（只写传入字段），返回提交条数。"""
    payload = [
        {"recordId": record_id, "cells": dict(cells)}
        for record_id, cells in rows
        if record_id and cells
    ]
    if not payload:
        return 0
    args = [
        "aitable",
        "record",
        "update",
        "--base-id",
        binding.base_id,
        "--table-id",
        binding.table_id,
        "--records",
        json.dumps(payload, ensure_ascii=False),
    ]
    if config.assume_yes and not config.dry_run:
        args.append("--yes")
    if config.dry_run:
        args.append("--dry-run")
    run_dws(config, args, timeout=timeout)
    return len(payload)


def _upsert_atomic(
    config: AiTableConfig,
    binding: TableBinding,
    *,
    key_fields: Sequence[str],
    key: str,
    cells: Mapping[str, Any],
    index: dict[str, str],
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    attempts: int = 3,
) -> str | None:
    """有则原子更新、无则原子新增，并对上游抖动做确认后重试。

    钉钉 AI 表格写入后存在读回延迟，服务端也会偶发 downstream 800；
    因此失败时先重新查询一次，确认确实没写进去才重试，避免重复建行。
    """
    record_id = index.get(key)
    if record_id:
        update_records(config, binding, rows=[(record_id, cells)], timeout=timeout)
        return record_id
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            created = create_records(config, binding, rows=[cells], timeout=timeout)
            if created:
                index[key] = created[0]
                return created[0]
        except DwsError as error:
            last_error = error
        time.sleep(READBACK_RETRY_SECONDS)
        refreshed = _record_index(config, binding, key_fields=key_fields, timeout=timeout)
        if key in refreshed:
            index[key] = refreshed[key]
            return refreshed[key]
        index.update(refreshed)
        if attempt + 1 >= attempts and last_error is not None:
            raise last_error
    return None


def _collect_record_ids(payload: Any) -> list[str]:
    ids: list[str] = []
    if isinstance(payload, dict):
        value = payload.get("recordId") or payload.get("record_id")
        if isinstance(value, str) and value:
            ids.append(value)
        for item in payload.values():
            ids.extend(_collect_record_ids(item))
    elif isinstance(payload, list):
        for item in payload:
            ids.extend(_collect_record_ids(item))
    return list(dict.fromkeys(ids))


def delete_records(
    config: AiTableConfig,
    binding: TableBinding,
    *,
    record_ids: Sequence[str],
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> int:
    """按 recordId 批量删除记录（不可逆），返回提交的删除条数。"""
    unique_ids = [value for value in dict.fromkeys(record_ids) if value]
    if not unique_ids:
        return 0
    args = [
        "aitable",
        DELETE_COMMAND,
        "--base-id",
        binding.base_id,
        "--table-id",
        binding.table_id,
        "--record-ids",
        ",".join(unique_ids),
    ]
    if config.assume_yes and not config.dry_run:
        args.append("--yes")
    if config.dry_run:
        args.append("--dry-run")
    run_dws(config, args, timeout=timeout)
    return len(unique_ids)


def clear_stale_batches(
    config: AiTableConfig,
    binding: TableBinding,
    *,
    batch_label: str,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> int:
    """清空表格里批次不等于当前批次的旧记录，只按『批次』字段判定。"""
    batch_field_id = binding.field_id("批次")
    if not batch_field_id:
        return 0
    stale_ids = [
        _text(record.get("recordId")) or ""
        for record in query_records(config, binding, field_ids=[batch_field_id], timeout=timeout)
        if _cell_text((record.get("cells") or {}).get(batch_field_id)) != batch_label
    ]
    return delete_records(config, binding, record_ids=stale_ids, timeout=timeout)


@contextmanager
def _sync_lock(database_path: Path):
    """进程间互斥锁：同一时刻只允许一个 AI 表格同步，避免并发写入产生重复行。"""
    lock_path = Path(database_path).with_name(Path(database_path).name + ".ai-table-sync.lock")
    handle = open(lock_path, "a+b")
    try:
        try:
            if os.name == "nt":
                if handle.seek(0, os.SEEK_END) == 0:
                    handle.write(b"\0")
                    handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


def sync_batch_to_ai_table(
    *,
    ledger: ReceiptLedger,
    batch_label: str,
    config: AiTableConfig,
    state: "AiTableSyncState",
    now: datetime | None = None,
) -> AiTableSyncResult:
    with _sync_lock(state.database_path) as acquired:
        if not acquired:
            # 已有同步在跑（例如推送后的自动刷新还没结束），本次直接跳过，
            # 避免并发写入产生重复行；下一轮会照常同步。
            return AiTableSyncResult(
                batch_label=batch_label,
                inserted=0,
                updated=0,
                skipped=0,
                summary_written=False,
                share_url=config.share_url,
                lock_busy=True,
            )
        return _sync_batch_locked(
            ledger=ledger,
            batch_label=batch_label,
            config=config,
            state=state,
            now=now,
        )


def _sync_batch_locked(
    *,
    ledger: ReceiptLedger,
    batch_label: str,
    config: AiTableConfig,
    state: "AiTableSyncState",
    now: datetime | None = None,
) -> AiTableSyncResult:
    all_records = ledger.list(batch_label)
    if not all_records:
        raise ValueError(f"批次没有回执记录: {batch_label}")
    records = [record for record in all_records if not is_synthetic(record)]
    synthetic_skipped = len(all_records) - len(records)
    if not records:
        return AiTableSyncResult(
            batch_label=batch_label,
            inserted=0,
            updated=0,
            skipped=0,
            summary_written=False,
            share_url=config.share_url,
            synthetic_skipped=synthetic_skipped,
        )
    current = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")

    # 批次切换时清空表格里的旧批次记录，再写入本批次；同批次重试不会删除任何记录。
    cleared = clear_stale_batches(config, config.detail, batch_label=batch_label)
    if config.summary is not None:
        cleared += clear_stale_batches(config, config.summary, batch_label=batch_label)

    detail_index = _dedupe_records(config, config.detail, key_fields=("sourceId",))

    inserted = updated = skipped = 0
    unmapped_regions: list[str] = []
    region_field = config.detail.field_id("区域")
    for record in records:
        cells = _detail_cells(config, config.detail, record)
        if (
            region_field
            and str(cells.get(region_field, "")) == record.store_name.strip()
            and record.store_name not in unmapped_regions
        ):
            # 区域未配置时会写入原门店名，这里记录下来供日志/报表核对。
            unmapped_regions.append(record.store_name)
        signature = state.signature(cells)
        known = state.existed_before(batch_label, record.source_id)
        if (
            known
            and record.source_id in detail_index
            and state.matches(batch_label, record.source_id, signature)
        ):
            skipped += 1
            continue
        record_id = _upsert_atomic(
            config,
            config.detail,
            key_fields=("sourceId",),
            key=record.source_id,
            cells=cells,
            index=detail_index,
        )
        state.remember(batch_label, record.source_id, signature, record_id, current)
        if known:
            updated += 1
        else:
            inserted += 1

    summary_written = False
    summary_rows = 0
    summary_error: str | None = None
    if config.summary is not None:
        missing_summary = config.summary.missing(("批次", "区域", "回执状态", "门店数", "区域内回执占比"))
        if missing_summary:
            summary_error = f"区域回执汇总缺少字段映射: {', '.join(missing_summary)}"
        else:
            summary_index = _dedupe_records(
                config,
                config.summary,
                key_fields=("批次", "区域", "回执状态"),
            )
            desired_summary_rows = _summary_rows(config, records, batch_label)
            desired_summary_keys = {key_value for key_value, _cells in desired_summary_rows}
            obsolete_summary_keys = [
                key_value for key_value in summary_index if key_value not in desired_summary_keys
            ]
            if obsolete_summary_keys:
                cleared += delete_records(
                    config,
                    config.summary,
                    record_ids=[summary_index[key_value] for key_value in obsolete_summary_keys],
                )
                for key_value in obsolete_summary_keys:
                    summary_index.pop(key_value, None)
            for key_value, cells in desired_summary_rows:
                if not cells:
                    continue
                summary_signature = state.signature(cells)
                marker = f"__summary__:{key_value}"
                if not (
                    key_value in summary_index
                    and state.matches(batch_label, marker, summary_signature)
                ):
                    _upsert_atomic(
                        config,
                        config.summary,
                        key_fields=("批次", "区域", "回执状态"),
                        key=key_value,
                        cells=cells,
                        index=summary_index,
                    )
                    state.remember(batch_label, marker, summary_signature, None, current)
                summary_rows += 1
            summary_written = summary_rows > 0

    return AiTableSyncResult(
        batch_label=batch_label,
        inserted=inserted,
        updated=updated,
        skipped=skipped,
        summary_written=summary_written,
        share_url=config.share_url,
        synthetic_skipped=synthetic_skipped,
        summary_rows=summary_rows,
        summary_error=summary_error,
        cleared=cleared,
        unmapped_regions=tuple(unmapped_regions),
    )


def _detail_cells(config: AiTableConfig, binding: TableBinding, record: ReceiptRecord) -> dict[str, str]:
    values = {
        "区域": _region_for_store(config.store_regions, record.store_name),
        "门店名称": record.store_name,
        "批次": record.batch_label,
        "回执分类": receipt_category(record),
        "文件发送状态": record.dispatch_status,
        "待办状态": record.todo_status,
        "待办创建时间": _display_time(record.created_at),
        "完成时间": _display_time(record.completed_at),
        "完成执行人": record.completed_by or "",
        "最后同步时间": _display_time(record.last_synced_at),
        "文件名": record.file_name,
        "异常原因": record.error or "",
        "sourceId": record.source_id,
    }
    cells: dict[str, str] = {}
    for name, value in values.items():
        field_id = binding.field_id(name)
        # 空字符串不会被 CLI 的读回校验认出（读回为 nil），因此空值不写入，
        # 让单元格保持空白而不是触发 "read-back mismatch" 误报。
        if field_id and str(value) != "":
            cells[field_id] = value
    return cells


def _summary_rows(
    config: AiTableConfig,
    records: Iterable[ReceiptRecord],
    batch_label: str,
) -> list[tuple[str, dict[str, Any]]]:
    """区域汇总表按『区域 + 回执状态』生成两行状态记录。"""
    assert config.summary is not None
    binding = config.summary
    records = list(records)
    grouped: dict[str, dict[str, int]] = {}
    for record in records:
        region = _region_for_store(config.store_regions, record.store_name)
        status = "待办完成" if record.todo_status == "COMPLETED" else "待办未完成"
        grouped.setdefault(region, {"待办完成": 0, "待办未完成": 0})[status] += 1

    rows: list[tuple[str, dict[str, Any]]] = []
    for region in sorted(grouped):
        total = sum(grouped[region].values())
        for name in ("待办完成", "待办未完成"):
            count = grouped[region][name]
            values: dict[str, Any] = {
                "批次": batch_label,
                "区域": region,
                "回执状态": name,
                "门店数": count,
                "区域内回执占比": _ratio(count, total),
            }
            cells: dict[str, Any] = {}
            for logical, value in values.items():
                field_id = binding.field_id(logical)
                if not field_id:
                    continue
                if binding.field_type(logical) == "number" and isinstance(value, (int, float)):
                    cells[field_id] = value
                else:
                    cells[field_id] = str(value)
            rows.append((f"{batch_label}|{region}|{name}", cells))
    return rows


def _region_for_store(store_regions: Mapping[str, str], store_name: str) -> str:
    """解析门店区域：只接受显式配置或等价的写法差异，绝不做跨门店猜测。

    1. 门店名称在区域映射里 → 直接用；
    2. 忽略括号/空格/连接符后完全同名 → 视为同一门店；
    3. 其余一律返回原门店名称，让缺失映射在表格里可见，而不是猜一个区域。
    """
    direct = store_regions.get(store_name)
    if direct:
        return direct

    def normalized(value: str) -> str:
        return re.sub(r"[()（）\s·・•._-]", "", value).lower()

    target = normalized(store_name)
    for candidate, region in store_regions.items():
        if normalized(candidate) == target:
            return region

    # 未配置区域的门店直接显示原门店名称，不做品牌/商场后缀的近似猜测。
    return store_name.strip() or "待确认"


def _ratio(count: int, total: int) -> float:
    if total <= 0:
        return 0.0
    return round(count / total, 4)


def receipt_category(record: ReceiptRecord) -> str:
    if record.todo_status == "COMPLETED":
        return "待办完成"
    return "待办未完成"


class AiTableSyncState:
    """记录已同步的字段签名，避免每轮重复写入未变化的记录。"""

    def __init__(self, database_path: Path):
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS ai_table_sync_state (
                    batch_label TEXT NOT NULL,
                    source_id TEXT NOT NULL,
                    signature TEXT NOT NULL,
                    record_id TEXT,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (batch_label, source_id)
                )"""
            )

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=30)
        try:
            with db:
                yield db
        finally:
            db.close()

    def signature(self, cells: Mapping[str, str]) -> str:
        payload = json.dumps({key: cells[key] for key in sorted(cells)}, ensure_ascii=False)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def matches(self, batch_label: str, source_id: str, signature: str) -> bool:
        with self._connect() as db:
            row = db.execute(
                "SELECT signature FROM ai_table_sync_state WHERE batch_label=? AND source_id=?",
                (batch_label, source_id),
            ).fetchone()
        return bool(row) and row[0] == signature

    def existed_before(self, batch_label: str, source_id: str) -> bool:
        with self._connect() as db:
            row = db.execute(
                "SELECT 1 FROM ai_table_sync_state WHERE batch_label=? AND source_id=?",
                (batch_label, source_id),
            ).fetchone()
        return row is not None

    def remember(
        self,
        batch_label: str,
        source_id: str,
        signature: str,
        record_id: str | None,
        updated_at: str,
    ) -> None:
        with self._connect() as db:
            db.execute(
                """INSERT INTO ai_table_sync_state (batch_label, source_id, signature, record_id, updated_at)
                   VALUES (?,?,?,?,?)
                   ON CONFLICT(batch_label, source_id) DO UPDATE SET
                       signature=excluded.signature, record_id=excluded.record_id, updated_at=excluded.updated_at""",
                (batch_label, source_id, signature, record_id, updated_at),
            )


def _display_time(value: str | None) -> str:
    """沿用现有表格的 ISO 风格；纯数字按毫秒时间戳转换。"""
    if not value:
        return ""
    text = str(value).strip()
    if not text:
        return ""
    if text.isdigit() and len(text) >= 12:
        try:
            moment = datetime.fromtimestamp(int(text) / 1000, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return text
        return moment.isoformat(timespec="seconds")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.isoformat(timespec="seconds").replace("+00:00", "+00:00")


def _envelope_error(payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    if payload.get("ok") is False or payload.get("success") is False:
        return _error_message(payload) or "ok=false"
    outcome = _text(payload.get("outcome")) or _text(payload.get("status"))
    if outcome and outcome.lower() in {"error", "failure", "failed", "partial_failure", "partial"}:
        return _error_message(payload) or outcome
    return None


def _error_message(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    error = payload.get("error")
    if isinstance(error, dict):
        message = _text(error.get("message")) or _text(error.get("code"))
        if message:
            return message
    for key in ("message", "detail", "reason"):
        message = _text(payload.get(key))
        if message:
            return message
    return ""


def _unwrap(payload: Any) -> Any:
    if isinstance(payload, dict):
        for key in ("data", "result"):
            value = payload.get(key)
            if isinstance(value, dict):
                return value
    return payload


def _first_string(payload: Any, keys: Sequence[str]) -> str | None:
    if isinstance(payload, dict):
        for key in keys:
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        for value in payload.values():
            found = _first_string(value, keys)
            if found:
                return found
    elif isinstance(payload, list):
        for item in payload:
            found = _first_string(item, keys)
            if found:
                return found
    return None


def _redact(text: str) -> str:
    lowered = text.lower()
    for marker in ("access_token", "authorization", "signature", "secret"):
        if marker in lowered:
            return "[redacted]"
    return text


def _text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def _cell_text(value: Any) -> str:
    """把单元格值归一成文本，兼容字符串、数组和对象三种返回形态。"""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return "".join(_cell_text(item) for item in value)
    if isinstance(value, dict):
        for key in ("text", "name", "value", "id"):
            if key in value:
                return _cell_text(value.get(key))
        return ""
    if value is None:
        return ""
    return str(value).strip()


def _required(value: Any, label: str) -> str:
    text = _text(value)
    if not text:
        raise ValueError(f"钉钉 AI 表格配置缺少 {label}")
    return text


def _int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default

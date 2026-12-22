from __future__ import annotations

import json
import html
import sqlite3
import subprocess
import sys
import uuid
import os
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel

from .domain import Batch, BatchRepository, BatchStatus, fingerprint, utc_now, validate_period
from .store_master import StoreMasterRepository


MAX_FILE_BYTES = 20 * 1024 * 1024
ALLOWED_SUFFIXES = {".xls", ".xlsx"}
DEFAULT_TODO_OWNER_USER_ID = ""


class ApprovalForm(BaseModel):
    operator_user_id: str = 'portal'


def detect_supplier(delivery: bytes, payable: bytes) -> str:
    """Infer supplier from workbook values, never from file names."""
    try:
        from io import BytesIO
        from openpyxl import load_workbook
        values: list[str] = []
        for data in (delivery, payable):
            book = load_workbook(BytesIO(data), read_only=True, data_only=True)
            for sheet in book.worksheets:
                for row in sheet.iter_rows(max_row=80, values_only=True):
                    values.extend(str(value).strip() for value in row if value is not None)
            book.close()
        return "供应商乙" if any("供应商乙" in value for value in values) else "供应商甲"
    except Exception as exc:
        raise ValueError("无法从工作簿内容识别供应商，请检查文件格式") from exc


def build_router(repository: BatchRepository, storage_dir: Path) -> APIRouter:
    router = APIRouter(prefix="/api/procurement/reconciliation", tags=["采购对账"])
    storage_dir.mkdir(parents=True, exist_ok=True)
    config_dir = Path(__file__).resolve().parent / "config"
    store_master = StoreMasterRepository(
        Path(os.getenv("PROCUREMENT_STORE_MASTER_DB", str(storage_dir / "store_master.db"))),
        config_dir / "store_responsibility.json",
        config_dir / "store_regions.json",
    )

    def maintenance_actor(request: Request) -> str:
        actor = request.headers.get("x-operator-user-id", "").strip() or "portal"
        allowed = {
            value.strip()
            for value in os.getenv("DINGTALK_MAINTAINER_USER_IDS", "").split(",")
            if value.strip()
        }
        if allowed and actor not in allowed:
            raise HTTPException(403, "只有采购对账负责人可以维护门店")
        return actor

    def store_payload(payload: dict[str, object]) -> tuple[str, str | None, str, str, str]:
        return (
            str(payload.get("storeName") or ""),
            payload.get("region") if payload.get("region") is None else str(payload.get("region")),
            str(payload.get("dingTalkUserId") or ""),
            str(payload.get("dingTalkMobile") or ""),
            str(payload.get("reconciliationName") or ""),
        )

    @router.get("/stores")
    async def list_stores(request: Request, include_inactive: bool = False, q: str = "") -> dict[str, object]:
        maintenance_actor(request)
        stores = store_master.list(include_inactive=include_inactive)
        needle = q.strip().casefold()
        if needle:
            stores = [item for item in stores if needle in item["store_name"].casefold() or needle in (item["reconciliation_name"] or "").casefold() or needle in item["dingtalk_user_id"].casefold()]
        return {"stores": stores}

    @router.get("/stores/regions")
    async def list_store_regions(request: Request) -> dict[str, object]:
        maintenance_actor(request)
        return {"regions": store_master.regions()}

    @router.post("/stores", status_code=201)
    async def create_store(payload: dict[str, object], request: Request) -> dict[str, object]:
        actor = maintenance_actor(request)
        try:
            name, region, user_id, mobile, reconciliation_name = store_payload(payload)
            return {"store": store_master.create(store_name=name, region=region, user_id=user_id, mobile=mobile, reconciliation_name=reconciliation_name, actor=actor)}
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.patch("/stores/{store_id}")
    async def update_store(store_id: int, payload: dict[str, object], request: Request) -> dict[str, object]:
        actor = maintenance_actor(request)
        try:
            name, region, user_id, mobile, reconciliation_name = store_payload(payload)
            return {"store": store_master.update(store_id, store_name=name, region=region, user_id=user_id, mobile=mobile, reconciliation_name=reconciliation_name, actor=actor)}
        except KeyError as exc:
            raise HTTPException(404, "未找到门店") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.post("/stores/{store_id}/disable")
    async def disable_store(store_id: int, request: Request) -> dict[str, object]:
        actor = maintenance_actor(request)
        try:
            return {"store": store_master.set_active(store_id, False, actor)}
        except KeyError as exc:
            raise HTTPException(404, "未找到门店") from exc

    @router.post("/stores/{store_id}/enable")
    async def enable_store(store_id: int, request: Request) -> dict[str, object]:
        actor = maintenance_actor(request)
        try:
            return {"store": store_master.set_active(store_id, True, actor)}
        except KeyError as exc:
            raise HTTPException(404, "未找到门店") from exc

    def run_reconciliation(batch_id: str) -> None:
        batch = repository.get(batch_id)
        batch_dir = storage_dir / batch_id
        result = batch_dir / "reconciliation_result.xlsx"
        try:
            repository.transition(batch_id, BatchStatus.RECONCILING)
            deliveries = sorted(batch_dir.glob("delivery_*.*"))
            payable = next(batch_dir.glob("payable.*"))
            skill_root = Path(__file__).resolve().parent / "engine"
            if len(deliveries) < 2:
                raise RuntimeError("未找到两份供应商送货明细")
            raw_results = []
            for index, delivery in enumerate(deliveries[:2]):
                raw_path = batch_dir / f"raw_{index}.json"
                command = [sys.executable, str(skill_root / "reconcile_raw_period.py"), "--supplier", "供应商甲" if index == 0 else "供应商乙", "--delivery", str(delivery), "--payable", str(payable), "--start", batch.start_date, "--end", batch.end_date, "--output", str(raw_path)]
                completed = subprocess.run(command, capture_output=True, text=True, timeout=900)
                if completed.returncode:
                    raise RuntimeError(completed.stderr[-1000:] or "对账脚本执行失败")
                raw_results.append(json.loads(raw_path.read_text(encoding="utf-8")))
            from openpyxl import Workbook
            book = Workbook()
            daily_sheet = book.active
            daily_sheet.title = "每日明细"
            item_sheet = book.create_sheet("异常差异明细")
            daily_headers = ["门店名称", "日期", "入库金额", "供应商送货金额", "差异"]
            item_headers = ["门店名称", "日期", "商品名", "入库金额", "供应商送货金额", "差异"]
            daily_sheet.append(daily_headers)
            item_sheet.append(item_headers)
            for raw in raw_results:
                for row in raw.get("daily", []): daily_sheet.append([row.get(key, 0) for key in daily_headers])
                for row in raw.get("item", []): item_sheet.append([row.get(key, 0) for key in item_headers])
            book.save(result)
            if not result.is_file():
                raise RuntimeError("对账脚本未生成结果工作簿")
            repository.transition(batch_id, BatchStatus.RECONCILED, result_path=str(result))
            repository.transition(batch_id, BatchStatus.AUDIT_PENDING)
        except Exception as exc:
            try:
                repository.transition(batch_id, BatchStatus.FAILED, error_message=str(exc)[:500])
            except (KeyError, ValueError):
                pass

    def live_todo_enabled() -> bool:
        return os.getenv("DINGTALK_PUSH_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}

    def ai_table_config_path() -> Path | None:
        configured = os.getenv("DINGTALK_AI_TABLE_CONFIG", "").strip()
        if not configured:
            return None
        path = Path(configured)
        return path if path.is_file() else None

    def refresh_ai_table(batch_id: str) -> str | None:
        """新待办创建或回执同步后立即把该批次刷新到 AI 表格。"""
        config_path = ai_table_config_path()
        if config_path is None:
            return None
        batch = repository.get(batch_id)
        command = [sys.executable, str(Path(__file__).resolve().parent / "engine" / "mvp" / "mvp_cli.py"),
                   "sync-ai-table", "--batch-label", f"{batch.start_date}_{batch.end_date}",
                   "--ai-table-config", str(config_path),
                   "--receipt-database", str(storage_dir / "dingtalk_receipts.db")]
        command.extend(["--store-master-db", str(store_master.database_path)])
        completed = subprocess.run(command, capture_output=True, text=True, timeout=600)
        log_path = storage_dir / batch_id / "ai-table-sync.json"
        log_path.write_text((completed.stdout or completed.stderr)[-20000:], encoding="utf-8")
        if completed.returncode:
            raise RuntimeError(completed.stderr[-1000:] or "AI 表格同步失败")
        return completed.stdout[-2000:]

    def run_dispatch(batch_id: str) -> None:
        batch = repository.get(batch_id)
        try:
            repository.transition(batch_id, BatchStatus.DISPATCHING)
            skill_root = Path(__file__).resolve().parent / "engine" / "mvp"
            output_dir = storage_dir / batch_id / "store-files" / f"run-{uuid.uuid4().hex}"
            report = storage_dir / batch_id / "dispatch-report.json"
            command = [sys.executable, str(skill_root / "mvp_cli.py"),
                       "send-store-files", "--workbook", str(batch.result_path),
                       "--batch-label", f"{batch.start_date}_{batch.end_date}",
                       "--routes", str(Path(__file__).resolve().parent / "config" / "store_responsibility.json"),
                       "--store-master-db", str(store_master.database_path),
                       "--output-directory", str(output_dir), "--receipt-database", str(storage_dir / "dingtalk_receipts.db")]
            todo_owner = os.getenv("DINGTALK_TODO_OWNER_USER_ID", DEFAULT_TODO_OWNER_USER_ID).strip() or DEFAULT_TODO_OWNER_USER_ID
            command.extend(["--todo-owner-user-id", todo_owner])
            if os.getenv("DINGTALK_PUSH_ENABLED", "false").strip().lower() not in {"1", "true", "yes", "on"}:
                command.append("--dry-run")
            completed = subprocess.run(command, capture_output=True, text=True, timeout=900)
            # Preserve the full structured report even when individual sends failed.
            report.write_text(completed.stdout or "", encoding="utf-8")
            try:
                outcome = json.loads(completed.stdout)
                total = outcome["generatedStoreFiles"]
                created = outcome["createdTodoStores"]
                existing = outcome["alreadyCreatedTodoStores"]
                failed = outcome["failedStores"]
                unmapped = outcome["unmappedStores"]
                if type(total) is not int or total < 0 or not all(
                    isinstance(items, list) and all(isinstance(item, str) for item in items)
                    for items in (created, existing, failed, unmapped)
                ):
                    raise ValueError("invalid report fields")
            except (ValueError, TypeError, KeyError) as exc:
                try:
                    error = json.loads(completed.stdout).get("error")
                except (ValueError, AttributeError):
                    error = None
                detail = str(error or completed.stderr or "").strip()[:350]
                raise RuntimeError(f"派发未完成：{detail}" if detail else "派发报告无效，无法确认钉钉待办创建结果，请核查日志") from exc
            if failed or unmapped:
                raise RuntimeError(
                    f"派发未完成：本次成功 {len(created)} 家，已创建 {len(existing)} 家，"
                    f"失败 {len(failed)} 家，未配置负责人 {len(unmapped)} 家；请查看门店明细"
                )
            if completed.returncode:
                raise RuntimeError(completed.stderr[-1000:] or "钉钉待办创建失败")
            if len(created) + len(existing) != total:
                raise RuntimeError("派发报告数量不一致，无法确认全部门店已创建待办")
            repository.transition(batch_id, BatchStatus.DISPATCHED)
            if live_todo_enabled():
                refresh_ai_table(batch_id)
        except Exception as exc:
            try:
                repository.transition(batch_id, BatchStatus.FAILED, error_message=str(exc)[:500])
            except (KeyError, ValueError):
                pass

    def run_receipt_sync(batch_id: str) -> None:
        batch = repository.get(batch_id)
        skill_root = Path(__file__).resolve().parent / "engine" / "mvp"
        report = storage_dir / batch_id / "receipt-report.xlsx"
        command = [sys.executable, str(skill_root / "mvp_cli.py"),
                   "sync-receipts", "--batch-label", f"{batch.start_date}_{batch.end_date}",
                   "--report", str(report), "--receipt-database", str(storage_dir / "dingtalk_receipts.db")]
        if os.getenv("DINGTALK_PUSH_ENABLED", "false").strip().lower() not in {"1", "true", "yes", "on"}:
            command.append("--dry-run")
        completed = subprocess.run(command, capture_output=True, text=True, timeout=300)
        if completed.returncode:
            raise RuntimeError(completed.stderr[-1000:] or "待办回执同步失败")
        (storage_dir / batch_id / "receipt-sync.json").write_text(
            (completed.stdout or "")[-20000:], encoding="utf-8"
        )
        if ai_table_config_path() is not None:
            try:
                refresh_ai_table(batch_id)
            except Exception as exc:
                (storage_dir / batch_id / "ai-table-sync-error.txt").write_text(str(exc)[:1000], encoding="utf-8")

    async def save_upload(upload: UploadFile, destination: Path) -> bytes:
        suffix = Path(upload.filename or "").suffix.lower()
        if suffix not in ALLOWED_SUFFIXES:
            raise HTTPException(422, "仅支持 .xls 或 .xlsx 文件")
        data = await upload.read(MAX_FILE_BYTES + 1)
        if len(data) > MAX_FILE_BYTES:
            raise HTTPException(413, "单个文件不能超过 20 MB")
        destination.write_bytes(data)
        return data

    @router.post("/batches", status_code=201)
    async def create_batch(
        supplier: str = Form(""), start_date: str = Form(...), end_date: str = Form(...),
        operator_user_id: str = Form("portal"), delivery_file: list[UploadFile] = File(...),
        payable_file: UploadFile = File(...),
    ) -> dict[str, str]:
        try:
            validate_period(start_date, end_date)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        batch_id = "pr-" + uuid.uuid4().hex
        batch_dir = storage_dir / batch_id
        batch_dir.mkdir(parents=True)
        if len(delivery_file) < 2:
            raise HTTPException(422, "请上传两份供应商送货明细和一份系统应付明细")
        delivery_parts = []
        for index, upload in enumerate(delivery_file[:2]):
            delivery_parts.append(await save_upload(upload, batch_dir / (f"delivery_{index}" + Path(upload.filename or "").suffix.lower())))
        payable = await save_upload(
            payable_file, batch_dir / ("payable" + Path(payable_file.filename or "").suffix.lower())
        )
        requested_supplier = supplier.strip()
        detected = [requested_supplier] * len(delivery_parts) if requested_supplier else [detect_supplier(data, payable) for data in delivery_parts]
        supplier = requested_supplier or ",".join(dict.fromkeys(detected))
        now = utc_now()
        batch = Batch(batch_id, supplier, start_date, end_date, operator_user_id.strip() or "portal",
                      BatchStatus.UPLOADED, fingerprint([supplier, start_date, end_date, *delivery_parts, payable]),
                      created_at=now, updated_at=now)
        try:
            repository.create(batch)
        except sqlite3.IntegrityError as exc:
            existing = repository.find_by_identity(batch.supplier, batch.start_date, batch.end_date,
                                                    batch.input_fingerprint)
            if existing is not None:
                return {"batchId": existing.id, "status": existing.status.value, "reused": "true"}
            raise HTTPException(409, "相同文件和期间的批次已存在") from exc
        return {"batchId": batch_id, "status": batch.status.value}

    @router.get("/batches/{batch_id}")
    async def get_batch(batch_id: str) -> dict[str, object]:
        try:
            batch = repository.get(batch_id)
        except KeyError as exc:
            raise HTTPException(404, "未找到对账批次") from exc
        return {"batchId": batch.id, "supplier": batch.supplier, "startDate": batch.start_date,
                "endDate": batch.end_date, "status": batch.status.value,
                "resultPath": batch.result_path, "errorMessage": batch.error_message,
                "dispatch": dispatch_summary(batch_id)}

    def dispatch_summary(batch_id: str) -> dict[str, object] | None:
        """推送结果摘要：让页面能提示“哪些门店被跳过/失败”，而不是只显示已开始推送。"""
        report = storage_dir / batch_id / "dispatch-report.json"
        if not report.is_file():
            return None
        try:
            payload = json.loads(report.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(payload, dict):
            return None
        return {
            "mode": payload.get("mode"),
            "generatedStoreFiles": payload.get("generatedStoreFiles"),
            "createdTodos": len(payload.get("createdTodoStores") or []),
            "alreadyCreatedTodos": len(payload.get("alreadyCreatedTodoStores") or []),
            "unmappedStores": list(payload.get("unmappedStores") or []),
            "failedStores": list(payload.get("failedStores") or []),
            "failureDetails": list(payload.get("failureDetails") or []),
        }

    @router.get("/batches/{batch_id}/report")
    async def get_period_report(batch_id: str) -> dict[str, object]:
        try:
            batch = repository.get(batch_id)
        except KeyError as exc:
            raise HTTPException(404, "未找到对账批次") from exc
        if not batch.result_path:
            raise HTTPException(404, "对账结果尚未生成")
        result = Path(batch.result_path).resolve()
        if not result.is_file() or storage_dir.resolve() not in result.parents:
            raise HTTPException(404, "对账结果尚未生成")
        from .engine.mvp.task_mvp import load_anomalies_from_workbook, load_daily_details_from_workbook
        from .engine.mvp.period_report import build_period_report
        return build_period_report(load_daily_details_from_workbook(result),
                                   load_anomalies_from_workbook(result))

    @router.get("/batches/{batch_id}/result")
    async def download_result(batch_id: str) -> FileResponse:
        try:
            batch = repository.get(batch_id)
        except KeyError as exc:
            raise HTTPException(404, "未找到对账批次") from exc
        if not batch.result_path or not Path(batch.result_path).is_file():
            raise HTTPException(404, "汇总文件尚未生成")
        result = Path(batch.result_path).resolve()
        if storage_dir.resolve() not in result.parents:
            raise HTTPException(404, "汇总文件路径无效")
        return FileResponse(result, filename="采购对账汇总.xlsx",
                            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    @router.head("/batches/{batch_id}/result")
    async def check_result(batch_id: str) -> Response:
        try:
            batch = repository.get(batch_id)
        except KeyError as exc:
            raise HTTPException(404, "未找到对账批次") from exc
        if not batch.result_path or not Path(batch.result_path).is_file():
            raise HTTPException(404, "汇总文件尚未生成")
        result = Path(batch.result_path).resolve()
        if storage_dir.resolve() not in result.parents:
            raise HTTPException(404, "汇总文件路径无效")
        return Response(status_code=200)

    @router.get("/batches/{batch_id}/preview", response_class=HTMLResponse)
    async def preview_result(batch_id: str) -> HTMLResponse:
        try:
            batch = repository.get(batch_id)
        except KeyError as exc:
            raise HTTPException(404, "未找到对账批次") from exc
        if not batch.result_path or not Path(batch.result_path).is_file():
            raise HTTPException(404, "汇总文件尚未生成")
        result = Path(batch.result_path).resolve()
        if storage_dir.resolve() not in result.parents:
            raise HTTPException(404, "汇总文件路径无效")
        from openpyxl import load_workbook
        book = load_workbook(result, read_only=True, data_only=True)
        sections = []
        tabs = []
        for index, sheet in enumerate(book.worksheets):
            rows = []
            for row_index, row in enumerate(sheet.iter_rows(max_row=201, max_col=30, values_only=True)):
                tag = "th" if row_index == 0 else "td"
                cells = "".join(f"<{tag}>{html.escape('' if value is None else str(value))}</{tag}>" for value in row)
                rows.append(f"<tr>{cells}</tr>")
            active = " active" if index == 0 else ""
            hidden = "" if index == 0 else " hidden"
            tabs.append(f"<button class='sheet-tab{active}' type='button' data-sheet-tab='{index}'>{html.escape(sheet.title)}</button>")
            sections.append(f"<section class='sheet-panel' data-sheet-panel='{index}'{hidden}><div class='sheet-grid'><table><tbody>{''.join(rows)}</tbody></table></div></section>")
        book.close()
        body = "".join(sections)
        page = ("<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
                "<title>采购对账汇总预览</title><link rel='stylesheet' href='/static/portal/preview.css'></head><body>"
                "<header class='toolbar'><div class='brand'><span class='brand-mark'>X</span><div><strong>采购对账</strong><small>汇总工作簿预览</small></div></div>"
                f"<a class='download' href='/api/procurement/reconciliation/batches/{html.escape(batch_id)}/result' download>下载 Excel 文件</a></header>"
                f"<main><div class='meta'>批次 {html.escape(batch_id)} · {html.escape(batch.start_date)} 至 {html.escape(batch.end_date)}</div>"
                f"<nav class='sheet-tabs' aria-label='工作表'>{''.join(tabs)}</nav>{body}</main>"
                "<script src='/static/portal/preview.js' defer></script></body></html>")
        return HTMLResponse(page)

    @router.post("/batches/{batch_id}/reconcile", status_code=202)
    async def start_reconcile(batch_id: str, background_tasks: BackgroundTasks) -> dict[str, str]:
        try:
            repository.transition(batch_id, BatchStatus.VALIDATING)
        except KeyError as exc:
            raise HTTPException(404, "未找到对账批次") from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        background_tasks.add_task(run_reconciliation, batch_id)
        return {"batchId": batch_id, "status": BatchStatus.VALIDATING.value}

    @router.post("/batches/{batch_id}/cancel")
    async def cancel_batch(batch_id: str) -> dict[str, str]:
        try:
            batch = repository.transition(batch_id, BatchStatus.CANCELLED)
        except KeyError as exc:
            raise HTTPException(404, "未找到对账批次") from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"batchId": batch.id, "status": batch.status.value}

    @router.post("/batches/{batch_id}/dispatch", status_code=202)
    async def dispatch_batch(batch_id: str, background_tasks: BackgroundTasks, confirm: bool = Form(...)) -> dict[str, str]:
        if not confirm:
            raise HTTPException(400, "必须明确确认后才能创建钉钉待办")
        try:
            batch = repository.get(batch_id)
        except KeyError as exc:
            raise HTTPException(404, "未找到对账批次") from exc
        retryable = batch.status == BatchStatus.FAILED and bool(batch.result_path) and Path(batch.result_path).is_file() and (storage_dir / batch_id / "dispatch-report.json").is_file()
        if batch.status != BatchStatus.AUDIT_APPROVED and not retryable:
            raise HTTPException(409, f"当前批次状态不可推送: {batch.status.value}")
        background_tasks.add_task(run_dispatch, batch_id)
        enabled = os.getenv("DINGTALK_PUSH_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}
        return {"batchId": batch_id, "status": BatchStatus.DISPATCHING.value,
                "mode": "live" if enabled else "dry-run"}

    @router.post("/batches/{batch_id}/approve")
    async def approve_batch(batch_id: str, approval: Annotated[ApprovalForm, Form()]) -> dict[str, str]:
        try:
            batch = repository.get(batch_id)
            if batch.status != BatchStatus.AUDIT_PENDING:
                raise HTTPException(409, f"当前批次不可审核: {batch.status.value}")
            approved = repository.transition(batch_id, BatchStatus.AUDIT_APPROVED)
        except KeyError as exc:
            raise HTTPException(404, "未找到对账批次") from exc
        return {"batchId": approved.id, "status": approved.status.value, "approvedBy": approval.operator_user_id}

    @router.post("/batches/{batch_id}/receipts/sync", status_code=202)
    async def sync_batch_receipts(batch_id: str, background_tasks: BackgroundTasks) -> dict[str, str]:
        try:
            batch = repository.get(batch_id)
        except KeyError as exc:
            raise HTTPException(404, "未找到对账批次") from exc
        if batch.status not in {BatchStatus.DISPATCHED, BatchStatus.FAILED}:
            raise HTTPException(409, "批次尚未完成钉钉待办创建")
        background_tasks.add_task(run_receipt_sync, batch_id)
        return {"batchId": batch_id, "status": "SYNCING_RECEIPTS"}

    @router.get("/batches/{batch_id}/receipts")
    async def batch_receipts(batch_id: str) -> dict[str, object]:
        try:
            repository.get(batch_id)
        except KeyError as exc:
            raise HTTPException(404, "未找到对账批次") from exc
        sys.path.insert(0, str(Path(__file__).resolve().parent / "engine" / "mvp"))
        from receipt_analysis import summarize_batch  # noqa: PLC0415
        from receipt_ledger import ReceiptLedger  # noqa: PLC0415

        ledger = ReceiptLedger(storage_dir / "dingtalk_receipts.db")
        batch = repository.get(batch_id)
        summary = summarize_batch(ledger, f"{batch.start_date}_{batch.end_date}")
        report = receipt_report_path(batch_id)
        return {
            "batchId": batch_id,
            "batchLabel": f"{batch.start_date}_{batch.end_date}",
            "status": batch.status.value,
            "receiptReportReady": report.is_file(),
            "aiTableConfigured": ai_table_config_path() is not None,
            "summary": summary["summary"],
            "stores": summary["uncompletedStores"] + summary["completedStores"],
        }

    def receipt_report_path(batch_id: str) -> Path:
        direct = storage_dir / batch_id / "receipt-report.xlsx"
        if direct.is_file():
            return direct
        try:
            batch = repository.get(batch_id)
        except KeyError:
            return direct
        return storage_dir / "reports" / f"{batch.start_date}_{batch.end_date}" / "待办回执明细.xlsx"

    @router.get("/batches/{batch_id}/receipt-report")
    async def download_receipt_report(batch_id: str) -> FileResponse:
        report = receipt_report_path(batch_id)
        if not report.is_file():
            raise HTTPException(404, "回执明细尚未生成")
        return FileResponse(report, filename="待办回执明细.xlsx",
                            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    return router

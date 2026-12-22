from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

from automation import build_store_master_template
from dingtalk_adapter import (
    DingTalkApiError,
    DingTalkTodoCliClient,
    DryRunDingTalkClient,
    StoreFileDispatchResult,
    build_store_detail_files,
    create_routed_store_todos,
    store_todo_source_id,
)
from dingtalk_cli_ai_table import AiTableSyncState, load_ai_table_config, sync_batch_to_ai_table
from receipt_ledger import ReceiptLedger, backfill_manifest, sync_receipts, write_receipt_report
from period_report import build_period_report
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from store_master import StoreMasterRepository
from task_mvp import (
    MockDingTalkNotifier,
    TaskRepository,
    TaskService,
    load_anomalies_from_workbook,
    load_daily_details_from_workbook,
    load_unreconciled_item_details_from_workbook,
    normalize_store,
)


MAX_CONFIG_BYTES = 2 * 1024 * 1024
DEFAULT_TODO_OWNER_USER_ID = ""


def _read_json_object(path: Path, label: str) -> dict[str, Any]:
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"未找到{label}: {path}")
    if path.stat().st_size > MAX_CONFIG_BYTES:
        raise ValueError(f"{label}超过 2 MB 限制")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError(f"{label}不是有效 JSON") from error
    if not isinstance(value, dict):
        raise ValueError(f"{label}必须是 JSON 对象")
    return value


def _load_routes(path: Path, store_master_db: Path | None = None) -> dict[str, dict[str, str]]:
    raw = _read_json_object(path, "门店映射文件")
    raw_stores = raw.get("stores", raw)
    if not isinstance(raw_stores, dict):
        raise ValueError("门店映射文件的 stores 必须是对象")
    routes: dict[str, dict[str, str]] = {}
    for store_name, route in raw_stores.items():
        if not isinstance(store_name, str) or not isinstance(route, dict):
            raise ValueError("门店映射必须为 门店名称 -> 映射对象")
        department_id = route.get("departmentId", "")
        store_user_id = route.get("storeUserId", "")
        active = route.get("active", True)
        if not isinstance(department_id, str) or not isinstance(store_user_id, str) or not isinstance(active, bool):
            raise ValueError(f"门店映射值必须为字符串: {store_name}")
        if not active:
            continue
        routes[store_name] = {
            "departmentId": department_id.strip(),
            "storeUserId": store_user_id.strip(),
        }
    aliases = raw.get("routingAliases", {})
    if not isinstance(aliases, dict):
        raise ValueError("routingAliases 必须为 源门店名称 -> 标准门店名称 的对象")
    for alias_name, canonical_name in aliases.items():
        if not isinstance(alias_name, str) or not isinstance(canonical_name, str):
            raise ValueError("routingAliases 必须使用字符串门店名称")
        canonical_route = routes.get(canonical_name)
        if canonical_route is None:
            raise ValueError(f"routingAliases 指向不存在、停用或未配置的标准门店: {canonical_name}")
        routes[alias_name] = canonical_route
    if store_master_db is not None:
        seed_regions = path.parent / "store_regions.json"
        master = StoreMasterRepository(store_master_db, path, seed_regions)
        runtime_routes = master.routes()
        for alias_name, canonical_name in aliases.items():
            if canonical_name not in runtime_routes:
                routes.pop(alias_name, None)
        for store_name, route in runtime_routes.items():
            routes[store_name] = {
                "departmentId": route.get("departmentId", ""),
                "storeUserId": route.get("storeUserId", ""),
            }
        for alias_name, canonical_name in aliases.items():
            if alias_name not in runtime_routes and canonical_name in routes:
                routes[alias_name] = routes[canonical_name]
    return routes


def _load_departments(path: Path | None) -> dict[str, dict[str, str]]:
    if path is None:
        return {}
    raw = _read_json_object(path, "钉钉组织快照")
    departments = raw.get("departments", {})
    if not isinstance(departments, dict):
        raise ValueError("钉钉组织快照缺少 departments 对象")
    result: dict[str, dict[str, str]] = {}
    for department_id, department in departments.items():
        if not isinstance(department_id, str) or not isinstance(department, dict):
            raise ValueError("departments 必须为 部门 ID -> 部门对象")
        name = department.get("name", "")
        manager = department.get("managerUserId", "")
        if not isinstance(name, str) or not isinstance(manager, str):
            raise ValueError(f"部门信息不合法: {department_id}")
        result[department_id] = {"name": name, "managerUserId": manager}
    return result


def _write_json(path: Path, payload: Any, *, force: bool = False) -> None:
    path = Path(path)
    if path.exists() and not force:
        raise FileExistsError(f"输出文件已存在，请使用 --force 覆盖: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _task_dict(task: Any) -> dict[str, Any]:
    result = asdict(task)
    result["status"] = task.status.value
    return result


def init_mapping(args: argparse.Namespace) -> int:
    template = build_store_master_template(args.workbook)
    _write_json(args.output, template, force=args.force)
    print(json.dumps({"stores": len(template["stores"]), "output": str(args.output)}, ensure_ascii=False))
    return 0


def dispatch(args: argparse.Namespace) -> int:
    anomalies = load_anomalies_from_workbook(args.workbook)
    service = TaskService(
        TaskRepository(args.database),
        routes=_load_routes(args.routes),
        departments=_load_departments(args.organization),
    )
    created = service.create_tasks(args.run_id, anomalies)
    notifier = MockDingTalkNotifier()
    sent = service.dispatch_pending(notifier)
    _write_json(args.outbox, notifier.messages, force=args.force)
    print(
        json.dumps(
            {
                "runId": args.run_id,
                "tasks": len(created),
                "sent": len(sent),
                "unmapped": sum(task.status.value == "UNMAPPED" for task in created),
                "outbox": str(args.outbox),
            },
            ensure_ascii=False,
        )
    )
    return 0


def list_tasks(args: argparse.Namespace) -> int:
    tasks = TaskRepository(args.database).list_tasks()
    print(json.dumps([_task_dict(task) for task in tasks], ensure_ascii=False, indent=2))
    return 0


def acknowledge(args: argparse.Namespace) -> int:
    task = TaskRepository(args.database).acknowledge(args.task_id, args.actor_user_id)
    print(json.dumps(_task_dict(task), ensure_ascii=False))
    return 0


def send_store_files(args: argparse.Namespace) -> int:
    anomalies = load_anomalies_from_workbook(args.workbook)
    daily_details = load_daily_details_from_workbook(args.workbook)
    unreconciled_item_details = load_unreconciled_item_details_from_workbook(args.workbook)
    period_report = build_period_report(daily_details, anomalies)
    eligible_store_keys = {
        store["key"] for store in period_report["stores"] if store["category"] == "candidate"
    }
    files = build_store_detail_files(
        anomalies,
        daily_details=daily_details,
        unreconciled_item_details=unreconciled_item_details,
        batch_label=args.batch_label,
        output_directory=args.output_directory,
        eligible_store_keys=eligible_store_keys,
    )
    routes = _load_routes(args.routes, args.store_master_db)
    skipped_normal_stores = sorted(
        store_name
        for store_name in routes
        if normalize_store(store_name) not in eligible_store_keys
    )
    recipient_by_store = {
        store_name: route["storeUserId"]
        for store_name, route in routes.items()
        if route["storeUserId"]
    }
    ledger = ReceiptLedger(args.receipt_database)
    existing_todos = {
        record.source_id: record.todo_task_id
        for record in ledger.list(args.batch_label)
        if record.todo_task_id
    }
    pending_files = [file for file in files if not existing_todos.get(store_todo_source_id(file))]
    already_created_stores = [
        file.store_name for file in files if existing_todos.get(store_todo_source_id(file))
    ]
    client = DryRunDingTalkClient() if args.dry_run else DingTalkTodoCliClient.from_environment()
    if pending_files:
        result = create_routed_store_todos(
            client,
            files=pending_files,
            recipient_by_store=recipient_by_store,
            todo_owner_user_id=args.todo_owner_user_id,
        )
    else:
        result = StoreFileDispatchResult(unmapped_stores=[])
    for dispatch in result.dispatches:
        ledger.register_dispatch(
            batch_label=args.batch_label,
            store_name=dispatch.store_name,
            recipient_user_id=dispatch.recipient_user_id,
            todo_owner_user_id=dispatch.todo_owner_user_id or args.todo_owner_user_id,
            file_name=dispatch.file_name,
            source_id=dispatch.source_id,
            message_process_key=None,
            todo_task_id=dispatch.todo_task_id,
            error=dispatch.error,
        )
    print(
        json.dumps(
            {
                "batchLabel": args.batch_label,
                "anomalyRows": len(anomalies),
                "storeFiles": len(files),
                "generatedStoreFiles": len(files),
                "eligibleStoreCount": period_report["candidateStores"],
                "createdTodoStores": result.sent_stores,
                "alreadyCreatedTodoStores": already_created_stores,
                "skippedNormalStores": skipped_normal_stores,
                "createdTodos": len(result.todo_task_ids),
                "unmappedStores": result.unmapped_stores,
                "failedStores": [dispatch.store_name for dispatch in result.dispatches if dispatch.error],
                "failureDetails": [
                    {"store": dispatch.store_name, "reason": dispatch.error}
                    for dispatch in result.dispatches if dispatch.error
                ],
                "receiptDatabase": str(args.receipt_database),
                "outputDirectory": str(args.output_directory),
                "mode": "dry-run" if args.dry_run else "live",
            },
            ensure_ascii=False,
        )
    )
    return 1 if result.unmapped_stores or any(dispatch.error for dispatch in result.dispatches) else 0


def sync_receipt_statuses(args: argparse.Namespace) -> int:
    ledger = ReceiptLedger(args.receipt_database)
    updated = [] if args.dry_run else sync_receipts(
        ledger, DingTalkTodoCliClient.from_environment(), batch_label=args.batch_label
    )
    write_receipt_report(ledger=ledger, batch_label=args.batch_label, output_path=args.report)
    print(json.dumps({"batchLabel": args.batch_label, "synced": len(updated), "report": str(args.report),
                      "mode": "dry-run" if args.dry_run else "live"}, ensure_ascii=False))
    return 0



def sync_ai_table(args: argparse.Namespace) -> int:
    """把单个批次的回执状态增量同步到钉钉 AI 表格。"""
    config = load_ai_table_config(args.ai_table_config)
    if not config.enabled:
        print(json.dumps({"batchLabel": args.batch_label, "skipped": "ai-table-disabled"}, ensure_ascii=False))
        return 0
    if args.store_master_db is not None:
        routes_path = Path(__file__).resolve().parents[2] / "config" / "store_responsibility.json"
        regions_path = routes_path.parent / "store_regions.json"
        master = StoreMasterRepository(args.store_master_db, routes_path, regions_path)
        config.store_regions.update(master.region_map())
    ledger = ReceiptLedger(args.receipt_database)
    state = AiTableSyncState(args.receipt_database)
    result = sync_batch_to_ai_table(
        ledger=ledger,
        batch_label=args.batch_label,
        config=config,
        state=state,
    )
    print(json.dumps(result.as_dict(), ensure_ascii=False))
    return 0


def backfill_receipt_statuses(args: argparse.Namespace) -> int:
    ledger = ReceiptLedger(args.receipt_database)
    recovered = backfill_manifest(
        ledger, DingTalkTodoCliClient.from_environment(), manifest_path=args.manifest, batch_label=args.batch_label
    )
    write_receipt_report(ledger=ledger, batch_label=args.batch_label, output_path=args.report)
    print(json.dumps({"batchLabel": args.batch_label, "backfilled": len(recovered), "report": str(args.report)}, ensure_ascii=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="供应商甲异常数据钉钉待办 MVP（默认 mock 推送）")
    commands = parser.add_subparsers(dest="command", required=True)

    mapping_parser = commands.add_parser("init-mapping", help="从异常数据生成门店映射模板")
    mapping_parser.add_argument("--workbook", type=Path, required=True)
    mapping_parser.add_argument("--output", type=Path, required=True)
    mapping_parser.add_argument("--force", action="store_true")
    mapping_parser.set_defaults(handler=init_mapping)

    dispatch_parser = commands.add_parser("dispatch", help="创建待办并写入 mock 钉钉发件箱")
    dispatch_parser.add_argument("--workbook", type=Path, required=True)
    dispatch_parser.add_argument("--routes", type=Path, required=True)
    dispatch_parser.add_argument("--organization", type=Path)
    dispatch_parser.add_argument("--database", type=Path, required=True)
    dispatch_parser.add_argument("--outbox", type=Path, required=True)
    dispatch_parser.add_argument("--run-id", required=True)
    dispatch_parser.add_argument("--force", action="store_true")
    dispatch_parser.set_defaults(handler=dispatch)

    list_parser = commands.add_parser("list", help="查看待办状态")
    list_parser.add_argument("--database", type=Path, required=True)
    list_parser.set_defaults(handler=list_tasks)

    ack_parser = commands.add_parser("ack", help="模拟钉钉负责人确认待办")
    ack_parser.add_argument("--database", type=Path, required=True)
    ack_parser.add_argument("--task-id", required=True)
    ack_parser.add_argument("--actor-user-id", required=True)
    ack_parser.set_defaults(handler=acknowledge)

    routed_store_files_parser = commands.add_parser(
        "send-store-files",
        help="build one .xlsx anomaly detail per store and create a todo for each mapped storeUserId",
    )
    routed_store_files_parser.add_argument("--workbook", type=Path, required=True)
    routed_store_files_parser.add_argument("--batch-label", required=True)
    routed_store_files_parser.add_argument("--routes", type=Path, required=True)
    routed_store_files_parser.add_argument("--store-master-db", type=Path)
    routed_store_files_parser.add_argument(
        "--todo-owner-user-id",
        default=DEFAULT_TODO_OWNER_USER_ID,
        help="用于创建待办的企业内部员工 UserID；运行时会转换为 unionId",
    )
    routed_store_files_parser.add_argument("--output-directory", type=Path, required=True)
    routed_store_files_parser.add_argument("--receipt-database", type=Path, default=Path("data/dingtalk_receipts.db"))
    routed_store_files_parser.add_argument("--dry-run", action="store_true", help="只生成文件和待办台账，不调用钉钉")
    routed_store_files_parser.set_defaults(handler=send_store_files)

    sync_receipts_parser = commands.add_parser("sync-receipts", help="同步钉钉待办回执并生成 Excel 汇总")
    sync_receipts_parser.add_argument("--receipt-database", type=Path, default=Path("data/dingtalk_receipts.db"))
    sync_receipts_parser.add_argument("--batch-label", required=True)
    sync_receipts_parser.add_argument("--report", type=Path, required=True)
    sync_receipts_parser.add_argument("--dry-run", action="store_true", help="只生成回执报告，不调用钉钉")
    sync_receipts_parser.set_defaults(handler=sync_receipt_statuses)

    ai_table_parser = commands.add_parser("sync-ai-table", help="将指定批次的回执状态增量同步到钉钉 AI 表格")
    ai_table_parser.add_argument("--receipt-database", type=Path, required=True)
    ai_table_parser.add_argument("--ai-table-config", type=Path, required=True)
    ai_table_parser.add_argument("--batch-label", required=True)
    ai_table_parser.add_argument("--store-master-db", type=Path)
    ai_table_parser.set_defaults(handler=sync_ai_table)

    backfill_receipts_parser = commands.add_parser("backfill-receipts", help="按历史 manifest 回补钉钉待办回执")
    backfill_receipts_parser.add_argument("--receipt-database", type=Path, default=Path("data/dingtalk_receipts.db"))
    backfill_receipts_parser.add_argument("--manifest", type=Path, required=True)
    backfill_receipts_parser.add_argument("--batch-label", required=True)
    backfill_receipts_parser.add_argument("--report", type=Path, required=True)
    backfill_receipts_parser.set_defaults(handler=backfill_receipt_statuses)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.handler(args)
    except (DingTalkApiError, FileNotFoundError, FileExistsError, PermissionError, RuntimeError, ValueError, KeyError) as error:
        print(json.dumps({"error": {"code": type(error).__name__, "message": str(error)}}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

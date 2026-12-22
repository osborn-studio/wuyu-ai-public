from __future__ import annotations

"""采购对账回执轮询 worker。

每个周期依次执行：

1. 读取钉钉待办状态并更新本地回执账（只读接口）；
2. 已配置 AI 表格时，按唯一键增量写入明细并重算汇总；
3. 达到 T+2 时生成《待办回执明细.xlsx》；
4. 输出批次分析 JSON/Markdown。

默认 dry-run；真实轮询和 AI 表格写入都由参数或环境开关显式开启。
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

from dingtalk_adapter import DingTalkApiError, DingTalkTodoCliClient
from dingtalk_cli_ai_table import (
    AiTableSyncState,
    DwsError,
    load_ai_table_config,
    sync_batch_to_ai_table,
)
from receipt_analysis import batch_is_due_for_receipt_export, write_batch_analysis
from receipt_ledger import ReceiptLedger, sync_receipts, write_receipt_report
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from store_master import StoreMasterRepository


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def run_cycle(args: argparse.Namespace) -> dict[str, object]:
    ledger = ReceiptLedger(args.receipt_database)
    dry_run = bool(args.dry_run)
    payload: dict[str, object] = {"mode": "dry-run" if dry_run else "live"}

    updated_count = 0
    poll_error: str | None = None
    if dry_run:
        payload["poll"] = "dry-run"
    else:
        try:
            client = DingTalkTodoCliClient.from_environment()
            updated_count = len(sync_receipts(ledger, client))
            payload["poll"] = "ok"
        except (DingTalkApiError, ValueError, OSError) as error:
            client = None
            poll_error = f"{type(error).__name__}: {error}"
            payload["poll"] = "failed"
            payload["pollError"] = poll_error
    payload["synced"] = updated_count

    batches = sorted({record.batch_label for record in ledger.list()})
    ai_config = None
    ai_state = None
    ai_syncs: list[dict[str, object]] = []
    ai_table_status = "not-configured"
    if args.ai_table_config:
        config_path = Path(args.ai_table_config)
        if not config_path.is_file():
            ai_table_status = "config-missing"
            payload["aiTable"] = ai_table_status
        else:
            ai_config = load_ai_table_config(config_path)
            if not ai_config.enabled:
                ai_table_status = "disabled"
                ai_config = None
            else:
                ai_table_status = "enabled"
                ai_state = AiTableSyncState(args.receipt_database)
                store_master_db = args.store_master_db
                if store_master_db is None:
                    sibling_store_master = Path(args.receipt_database).with_name("store_master.db")
                    if sibling_store_master.is_file():
                        store_master_db = sibling_store_master
                if store_master_db is not None:
                    config_dir = Path(__file__).resolve().parents[2] / "config"
                    master = StoreMasterRepository(
                        store_master_db,
                        config_dir / "store_responsibility.json",
                        config_dir / "store_regions.json",
                    )
                    ai_config.store_regions.update(master.region_map())
    payload["aiTable"] = ai_table_status

    xlsx_exports: list[dict[str, str]] = []
    analyses: list[dict[str, object]] = []
    latest_batch = batches[-1] if batches else None

    for batch_label in batches:
        if (
            batch_label == latest_batch
            and ai_config is not None
            and ai_config.enabled
            and ai_state is not None
        ):
            try:
                ai_syncs.append(
                    sync_batch_to_ai_table(
                        ledger=ledger,
                        batch_label=batch_label,
                        config=ai_config,
                        state=ai_state,
                    ).as_dict()
                )
            except (DwsError, ValueError, FileNotFoundError, OSError) as error:
                ai_syncs.append({"batchLabel": batch_label, "error": f"{type(error).__name__}: {error}"})

        due = batch_is_due_for_receipt_export(ledger, batch_label, t_plus_days=args.t_plus_days)
        if args.write_xlsx_report or due:
            output_path = args.reports_directory / batch_label / "待办回执明细.xlsx"
            write_receipt_report(ledger=ledger, batch_label=batch_label, output_path=output_path)
            xlsx_exports.append({"batchLabel": batch_label, "path": str(output_path)})

        analyses.append(write_batch_analysis(ledger=ledger, batch_label=batch_label, output_directory=args.reports_directory))

    payload.update(
        {
            "batches": [{"batchLabel": item["batchLabel"], **item["summary"]} for item in analyses],
            "xlsxExports": xlsx_exports,
            "aiTableSyncs": ai_syncs,
        }
    )
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="同步钉钉待办回执")
    parser.add_argument("--receipt-database", type=Path, required=True)
    parser.add_argument("--reports-directory", type=Path, required=True)
    parser.add_argument("--write-xlsx-report", action="store_true", help="忽略 T+2 等待期，立即导出 Excel 回执明细")
    parser.add_argument("--t-plus-days", type=int, default=2, help="待办创建后多少天开始导出回执明细，默认 T+2")
    parser.add_argument("--ai-table-config", type=Path, help="钉钉 AI 表格同步配置；enabled 为真才会写入")
    parser.add_argument("--store-master-db", type=Path, help="运行时门店责任映射数据库")
    parser.add_argument("--dry-run", action="store_true", help="强制 dry-run，不调用钉钉接口")
    parser.add_argument("--live", action="store_true", help="执行真实轮询与写入；默认由 DINGTALK_RECEIPT_SYNC_ENABLED 控制")
    parser.add_argument("--loop", action="store_true", help="常驻模式，按 --interval-seconds 周期执行")
    parser.add_argument("--interval-seconds", type=int, default=21600, help="常驻模式的执行间隔，默认 21600 秒（6 小时）")
    parser.add_argument("--max-cycles", type=int, default=0, help="常驻模式的最大周期数，0 表示不限制")
    args = parser.parse_args(argv)
    live_requested = bool(args.live) or _truthy(os.getenv("DINGTALK_RECEIPT_SYNC_ENABLED"))
    args.dry_run = not live_requested
    cycles = 0
    while True:
        try:
            payload = run_cycle(args)
            print(json.dumps(payload, ensure_ascii=False), flush=True)
            exit_code = 0
        except (DingTalkApiError, DwsError, FileNotFoundError, PermissionError, RuntimeError, ValueError) as error:
            print(json.dumps({"error": {"code": type(error).__name__, "message": str(error)}}, ensure_ascii=False), flush=True)
            exit_code = 1
        cycles += 1
        if not args.loop:
            return exit_code
        if args.max_cycles and cycles >= args.max_cycles:
            return exit_code
        time.sleep(max(args.interval_seconds, 30))


if __name__ == "__main__":
    raise SystemExit(main())

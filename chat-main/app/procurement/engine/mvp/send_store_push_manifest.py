from __future__ import annotations

import argparse
import json
import sys
from hashlib import sha256
from pathlib import Path
from typing import Any

from dingtalk_adapter import DingTalkTodoCliClient
from receipt_ledger import ReceiptLedger


DEFAULT_TODO_OWNER = ""


def load_manifest(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise ValueError("invalid store push manifest")
    return data


def source_id_for(batch_label: str, store_name: str, file_path: Path) -> str:
    digest = sha256(file_path.read_bytes()).hexdigest()
    return f"purchase-reconciliation:store-file:{batch_label}:{store_name}:{digest[:24]}"


def send_manifest(
    manifest_path: Path,
    *,
    batch_label: str,
    todo_owner_user_id: str,
    ledger_path: Path,
) -> dict[str, Any]:
    manifest = load_manifest(manifest_path)
    ledger = ReceiptLedger(ledger_path)
    client = DingTalkTodoCliClient.from_environment()

    created: list[dict[str, str]] = []
    skipped: list[dict[str, str]] = []
    failed: list[dict[str, str]] = []

    for entry in manifest["entries"]:
        if not isinstance(entry, dict):
            failed.append({"store": "<invalid entry>", "error": "manifest entry is not an object"})
            continue

        store_name = str(entry.get("canonicalStoreName") or entry.get("sourceStoreName") or "").strip()
        user_id = str(entry.get("storeUserId") or "").strip()
        file_path = Path(str(entry.get("filePath") or ""))
        file_name = str(entry.get("fileName") or file_path.name).strip()

        if not entry.get("routeFound") or not entry.get("active") or not user_id:
            skipped.append({"store": store_name, "reason": "未找到有效门店UserID"})
            continue
        if not file_path.is_file():
            failed.append({"store": store_name, "error": f"file not found: {file_path}"})
            continue

        source_id = source_id_for(batch_label, store_name, file_path)
        try:
            existing = ledger.get(source_id)
        except KeyError:
            existing = None
        # 幂等保护：已有待办 ID 即视为已创建。旧记录中的机器人消息 ID
        # 仅保留用于历史审计，新流程不再创建或读取它。
        if existing and existing.todo_task_id:
            created.append(
                {
                    "store": store_name,
                    "userId": user_id,
                    "todoTaskId": existing.todo_task_id,
                    "status": "already-created",
                }
            )
            continue

        todo_task_id: str | None = None
        try:
            todo_task_id = client.create_pending_todo(
                owner_user_id=todo_owner_user_id,
                executor_user_id=user_id,
                source_id=source_id,
                subject=f"供应商甲对账 {batch_label}｜{store_name}待核查",
                description=(
                    f"请核查供应商甲对账文件：{file_name}。"
                    "文件已在采购对账系统生成，包含该店每日明细和物品级全量差异明细，请按物品逐项确认。"
                ),
                attachment_path=file_path,
            )
            ledger.register_dispatch(
                batch_label=batch_label,
                store_name=store_name,
                recipient_user_id=user_id,
                todo_owner_user_id=todo_owner_user_id,
                file_name=file_name,
                source_id=source_id,
                message_process_key=None,
                todo_task_id=todo_task_id,
            )
            created.append(
                {
                    "store": store_name,
                    "userId": user_id,
                    "todoTaskId": todo_task_id,
                    "status": "created",
                }
            )
        except Exception as error:
            todo_task_id = todo_task_id or getattr(error, "todo_task_id", None)
            safe_error = f"{type(error).__name__}: {str(error)[:500]}"
            try:
                ledger.register_dispatch(
                    batch_label=batch_label,
                    store_name=store_name,
                    recipient_user_id=user_id,
                    todo_owner_user_id=todo_owner_user_id,
                    file_name=file_name,
                    source_id=source_id,
                    message_process_key=None,
                    todo_task_id=todo_task_id,
                    error=safe_error,
                )
            except Exception as ledger_error:
                safe_error += f"; ledger: {type(ledger_error).__name__}: {str(ledger_error)[:300]}"
            failed.append({"store": store_name, "userId": user_id, "error": safe_error})

    return {
        "manifest": str(manifest_path),
        "batchLabel": batch_label,
        "todoOwnerUserId": todo_owner_user_id,
        "created": created,
        "skipped": skipped,
        "failed": failed,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Create pending todos for the current store-file manifest.")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--batch-label", required=True)
    parser.add_argument("--todo-owner-user-id", default=DEFAULT_TODO_OWNER)
    parser.add_argument("--ledger", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()

    report = send_manifest(
        args.manifest,
        batch_label=args.batch_label,
        todo_owner_user_id=args.todo_owner_user_id,
        ledger_path=args.ledger,
    )
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if report["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from dingtalk_adapter import DingTalkTodoCliClient, todo_ref_for_source_id, todo_ref_from_subject
from receipt_ledger import ReceiptLedger
from send_store_push_manifest import load_manifest, source_id_for


def task_source_id(task: dict[str, Any]) -> str:
    for key in ("sourceId", "sourceID", "source_id"):
        value = task.get(key)
        if isinstance(value, str):
            return value
    return ""


def recover(manifest_path: Path, *, batch_label: str, owner_user_id: str, ledger_path: Path) -> dict[str, Any]:
    manifest = load_manifest(manifest_path)
    ledger = ReceiptLedger(ledger_path)
    client = DingTalkTodoCliClient.from_environment()
    tasks = client.list_todo_tasks(owner_user_id=owner_user_id, page_size=100)
    by_source = {task_source_id(task): task for task in tasks if task_source_id(task)}
    by_ref = {
        ref: task
        for task in tasks
        if (ref := todo_ref_from_subject(str(task.get("subject", ""))))
    }
    recovered: list[dict[str, str]] = []
    missing: list[str] = []
    lookup_errors: list[dict[str, str]] = []

    for entry in manifest["entries"]:
        if not isinstance(entry, dict) or not entry.get("routeFound") or not entry.get("active"):
            continue
        store_name = str(entry.get("canonicalStoreName") or entry.get("sourceStoreName") or "").strip()
        user_id = str(entry.get("storeUserId") or "").strip()
        file_path = Path(str(entry.get("filePath") or ""))
        file_name = str(entry.get("fileName") or file_path.name).strip()
        source_id = source_id_for(batch_label, store_name, file_path)
        try:
            existing = ledger.get(source_id)
        except KeyError:
            existing = None
        if existing and existing.dispatch_status == "CREATED" and existing.todo_task_id:
            continue
        if existing and existing.todo_task_id and existing.error and "task existed sourceId" in existing.error:
            ledger.register_dispatch(
                batch_label=batch_label,
                store_name=store_name,
                recipient_user_id=user_id,
                todo_owner_user_id=owner_user_id,
                file_name=file_name,
                source_id=source_id,
                message_process_key=None,
                todo_task_id=existing.todo_task_id,
            )
            recovered.append({"store": store_name, "todoTaskId": existing.todo_task_id, "status": "confirmed-from-duplicate"})
            continue
        task = by_source.get(source_id) or by_ref.get(todo_ref_for_source_id(source_id))
        if not task:
            missing.append(store_name)
            continue
        task_id = str(task.get("id") or task.get("taskId") or "").strip()
        if not task_id:
            missing.append(store_name)
            continue
        ledger.register_dispatch(
            batch_label=batch_label,
            store_name=store_name,
            recipient_user_id=user_id,
            todo_owner_user_id=owner_user_id,
            file_name=file_name,
            source_id=source_id,
            message_process_key=None,
            todo_task_id=task_id,
        )
        recovered.append({"store": store_name, "todoTaskId": task_id})

    return {"recovered": recovered, "missing": missing, "lookupErrors": lookup_errors, "providerTaskCount": len(tasks)}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--batch-label", required=True)
    parser.add_argument("--owner-user-id", required=True)
    parser.add_argument("--ledger", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    report = recover(
        args.manifest,
        batch_label=args.batch_label,
        owner_user_id=args.owner_user_id,
        ledger_path=args.ledger,
    )
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if report["missing"] else 0


if __name__ == "__main__":
    raise SystemExit(main())

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from automation import AutomationRepository, JobStatus, batch_fingerprint, discover_source_files
from pipeline import run_pipeline
from task_mvp import MockDingTalkNotifier, TaskRepository, TaskService, TaskStatus, load_anomalies_from_workbook


MAX_CONFIG_BYTES = 2 * 1024 * 1024


class AutomationWorker:
    def __init__(
        self,
        *,
        inbox_directory: Path,
        runs_directory: Path,
        database_path: Path,
        routes_path: Path,
        organization_path: Path | None,
        outbox_directory: Path,
    ):
        self.inbox_directory = Path(inbox_directory)
        self.runs_directory = Path(runs_directory)
        self.repository = AutomationRepository(database_path)
        self.tasks = TaskRepository(database_path)
        self.routes_path = Path(routes_path)
        self.organization_path = Path(organization_path) if organization_path else None
        self.outbox_directory = Path(outbox_directory)

    def run_once(self) -> dict[str, int]:
        summary = {"discovered": 0, "completed": 0, "failed": 0, "pendingMessages": 0, "unmapped": 0}
        if not self.inbox_directory.is_dir():
            return summary

        routes = _load_routes(self.routes_path)
        departments = _load_departments(self.organization_path)
        for batch_directory in sorted(path for path in self.inbox_directory.iterdir() if path.is_dir()):
            job = None
            try:
                source_files = discover_source_files(batch_directory)
                job = self.repository.register_job(
                    batch_directory.name,
                    batch_fingerprint(source_files),
                    batch_directory,
                )
                if job.status in {JobStatus.COMPLETED, JobStatus.RUNNING}:
                    continue

                summary["discovered"] += 1
                job = self.repository.claim_job(job.id)
                result_path = self.runs_directory / job.batch_id / "供应商甲对账结果.xlsx"
                run_pipeline(source_files, result_path, Path(sys.executable))

                anomalies = load_anomalies_from_workbook(result_path)
                service = TaskService(self.tasks, routes=routes, departments=departments)
                tasks = service.create_tasks(job.id, anomalies)
                messages = _render_pending_messages(tasks)
                self._write_outbox(job.batch_id, messages)
                self.repository.complete_job(job.id, result_path)

                summary["completed"] += 1
                summary["pendingMessages"] += len(messages)
                summary["unmapped"] += sum(task.status == TaskStatus.UNMAPPED for task in tasks)
            except Exception as error:
                if job is not None and job.status == JobStatus.RUNNING:
                    self.repository.fail_job(job.id, str(error))
                summary["failed"] += 1
        return summary

    def _write_outbox(self, batch_id: str, messages: list[dict[str, str]]) -> None:
        self.outbox_directory.mkdir(parents=True, exist_ok=True)
        output = self.outbox_directory / f"{batch_id}.json"
        output.write_text(json.dumps(messages, ensure_ascii=False, indent=2), encoding="utf-8")


def _render_pending_messages(tasks: list[Any]) -> list[dict[str, str]]:
    notifier = MockDingTalkNotifier()
    for task in tasks:
        if task.status == TaskStatus.PENDING and task.recipient_user_id:
            notifier.send(task)
    return [{**message, "status": TaskStatus.PENDING.value} for message in notifier.messages]


def _load_routes(path: Path) -> dict[str, dict[str, str]]:
    raw = _read_json_object(path, "全量门店责任主数据")
    stores = raw.get("stores")
    if not isinstance(stores, dict):
        raise ValueError("全量门店责任主数据缺少 stores 对象")
    routes: dict[str, dict[str, str]] = {}
    for store_name, route in stores.items():
        if not isinstance(store_name, str) or not isinstance(route, dict):
            raise ValueError("stores 必须为 门店名称 -> 责任对象")
        active = route.get("active", True)
        if active is not True:
            continue
        department_id = route.get("departmentId", "")
        store_user_id = route.get("storeUserId", "")
        if not isinstance(department_id, str) or not isinstance(store_user_id, str):
            raise ValueError(f"门店责任字段必须为字符串: {store_name}")
        routes[store_name] = {"departmentId": department_id.strip(), "storeUserId": store_user_id.strip()}
    return routes


def _load_departments(path: Path | None) -> dict[str, dict[str, str]]:
    if path is None:
        return {}
    raw = _read_json_object(path, "钉钉组织快照")
    departments = raw.get("departments")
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


def _read_json_object(path: Path, label: str) -> dict[str, Any]:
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="供应商甲自动对账与待办 worker（无钉钉回调）")
    parser.add_argument("--inbox", type=Path, required=True)
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--routes", type=Path, required=True)
    parser.add_argument("--organization", type=Path)
    parser.add_argument("--outbox", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        summary = AutomationWorker(
            inbox_directory=args.inbox,
            runs_directory=args.runs,
            database_path=args.database,
            routes_path=args.routes,
            organization_path=args.organization,
            outbox_directory=args.outbox,
        ).run_once()
        print(json.dumps(summary, ensure_ascii=False))
        return 0
    except (FileNotFoundError, PermissionError, ValueError) as error:
        print(json.dumps({"error": {"code": type(error).__name__, "message": str(error)}}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

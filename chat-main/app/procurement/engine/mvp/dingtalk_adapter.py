from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import Any, Protocol, Sequence

from task_mvp import Anomaly, DailyDetail, normalize_store


ACCESS_TOKEN_URL = "https://api.dingtalk.com/v1.0/oauth2/accessToken"
CONTACT_USER_BY_MOBILE_URL = "https://api.dingtalk.com/v1.0/contact/users/"
TODO_TASK_URL_PREFIX = "https://api.dingtalk.com/v1.0/todo/users/"
USER_DETAIL_URL = "https://oapi.dingtalk.com/topapi/v2/user/get"
DEFAULT_MAX_CONTENT_CHARS = 7_500
TODO_REF_PATTERN = re.compile(r"\[ref:([0-9a-f]{10})\]")


class DingTalkApiError(RuntimeError):
    """A safe error for DingTalk API failures; it never contains a secret."""


class DingTalkTodoAttachmentError(DingTalkApiError):
    def __init__(self, todo_task_id: str, message: str):
        super().__init__(message)
        self.todo_task_id = todo_task_id


class TodoCreationClient(Protocol):
    def create_pending_todo(
        self,
        *,
        owner_user_id: str,
        executor_user_id: str,
        source_id: str,
        subject: str,
        description: str,
        attachment_path: Path,
    ) -> str: ...


class DryRunDingTalkClient:
    """Creates deterministic todo identifiers without contacting DingTalk."""

    def create_pending_todo(self, *, owner_user_id: str, executor_user_id: str, source_id: str,
                            subject: str, description: str, attachment_path: Path) -> str:
        attachment_path = _validate_todo_attachment(attachment_path)
        seed = "|".join([
            owner_user_id, executor_user_id, source_id, subject, description,
            attachment_path.name, sha256(attachment_path.read_bytes()).hexdigest(),
        ])
        return "dry-run-todo-" + sha256(seed.encode("utf-8")).hexdigest()[:16]


class DingTalkTodoCliClient:
    """Create a todo and attach the workbook through the official ``dws`` CLI."""

    def __init__(self, command: Sequence[str], *, timeout_seconds: int = 180, profile: str | None = None):
        if not command:
            raise ValueError("DingTalk todo CLI command is required")
        self.command = tuple(str(part) for part in command)
        self.timeout_seconds = timeout_seconds
        self.profile = str(profile).strip() if profile else None

    @classmethod
    def from_environment(cls) -> "DingTalkTodoCliClient":
        raw = os.getenv("DINGTALK_TODO_CLI_COMMAND", "dws todo task").strip()
        timeout_raw = os.getenv("DINGTALK_TODO_CLI_TIMEOUT_SECONDS", "180").strip()
        try:
            timeout = max(1, int(timeout_raw))
        except ValueError as error:
            raise ValueError("DINGTALK_TODO_CLI_TIMEOUT_SECONDS must be an integer") from error
        profile = os.getenv("DINGTALK_TODO_CLI_PROFILE", "").strip() or None
        return cls(shlex.split(raw), timeout_seconds=timeout, profile=profile)

    def create_pending_todo(
        self,
        *,
        owner_user_id: str,
        executor_user_id: str,
        source_id: str,
        subject: str,
        description: str,
        attachment_path: Path,
    ) -> str:
        attachment_path = _validate_todo_attachment(attachment_path)
        _require_nonempty_text(owner_user_id, "todo owner userId")
        _require_nonempty_text(executor_user_id, "todo executor userId")
        _require_nonempty_text(source_id, "todo sourceId")
        subject = _require_nonempty_text(subject, "todo subject")
        _require_nonempty_text(description, "todo description")
        # dws currently exposes no sourceId flag; keep a short stable marker in
        # the title so a manually recovered task can still be matched to a run.
        title = f"{subject} [ref:{sha256(source_id.encode('utf-8')).hexdigest()[:10]}]"
        task_id = self._run_json(
            [
                "create",
                "--title", title,
                "--executors", executor_user_id,
                "--priority", "30",
            ],
            error_label="todo creation",
        )
        if not isinstance(task_id, str) or not task_id.strip():
            raise DingTalkApiError("DingTalk todo CLI did not return a todo task ID")
        try:
            self._run_json(
                ["add-attachment", "--task-id", task_id, "--file", str(attachment_path)],
                error_label="todo attachment upload",
                require_task_id=False,
            )
        except DingTalkApiError as error:
            raise DingTalkTodoAttachmentError(task_id, str(error)) from error
        return task_id.strip()

    def get_todo_task(self, *, owner_user_id: str | None = None, todo_task_id: str) -> dict[str, Any]:
        """Read one todo through the CLI (the CLI user must be creator or executor)."""
        todo_task_id = _require_nonempty_text(todo_task_id, "todo task ID")
        payload = self._run_cli_json(["get", "--task-id", todo_task_id], error_label="todo read")
        detail = _todo_detail_from_payload(payload)
        if detail is None:
            raise DingTalkApiError("DingTalk todo CLI returned an invalid todo response")
        return _normalize_todo(detail)

    def list_todo_tasks(self, *, owner_user_id: str | None = None, page_size: int = 100) -> list[dict[str, Any]]:
        if page_size < 1 or page_size > 200:
            raise ValueError("todo page size must be between 1 and 200")
        payload = self._run_cli_json(
            ["list", "--size", str(page_size), "--query-all"],
            error_label="todo list",
        )
        return [_normalize_todo(item) for item in _collect_todo_dicts(payload)]

    def _run_json(
        self,
        args: Sequence[str],
        *,
        error_label: str,
        require_task_id: bool = True,
    ) -> str | None:
        payload = self._run_cli_json(args, error_label=error_label)
        if not require_task_id:
            return None
        return _task_id_from_cli_response(payload)

    def _run_cli_json(self, args: Sequence[str], *, error_label: str) -> dict[str, Any]:
        command = list(self.command) + list(args) + ["--format", "json"]
        if self.profile:
            command.extend(["--profile", self.profile])
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=self.timeout_seconds,
                check=False,
            )
        except OSError as error:
            raise DingTalkApiError("DingTalk todo CLI could not be started") from error
        except subprocess.TimeoutExpired as error:
            raise DingTalkApiError("DingTalk todo CLI timed out") from error
        output = (completed.stdout or "").strip()
        if completed.returncode:
            detail = _redact_cli_output(completed.stderr or output)
            raise DingTalkApiError(f"DingTalk {error_label} failed (exit={completed.returncode}): {detail[:500]}")
        response = _parse_cli_json(output)
        if response is None:
            raise DingTalkApiError(f"DingTalk {error_label} returned invalid JSON")
        failure = _payload_error(response)
        if failure:
            raise DingTalkApiError(f"DingTalk {error_label} failed: {_redact_cli_output(failure)[:500]}")
        return response


@dataclass(frozen=True)
class DingTalkCredentials:
    client_id: str
    client_secret: str

    def __post_init__(self) -> None:
        if not self.client_id.strip() or not self.client_secret.strip():
            raise ValueError("DingTalk client ID and client secret are required")


@dataclass(frozen=True)
class StoreDetailFile:
    store_name: str
    path: Path
    anomaly_count: int
    net_difference: float


@dataclass(frozen=True)
class StoreFileDispatchResult:
    unmapped_stores: list[str]
    todo_task_ids: list[str] = field(default_factory=list)
    sent_stores: list[str] = field(default_factory=list)
    dispatches: list["StoreFileDispatch"] = field(default_factory=list)


@dataclass(frozen=True)
class StoreFileDispatch:
    store_name: str
    recipient_user_id: str
    file_name: str
    source_id: str
    todo_task_id: str | None = None
    todo_owner_user_id: str | None = None
    error: str | None = None


def credentials_from_environment(environment: dict[str, str] | None = None) -> DingTalkCredentials:
    values = os.environ if environment is None else environment
    missing = [
        name
        for name in ("DINGTALK_CLIENT_ID", "DINGTALK_CLIENT_SECRET")
        if not values.get(name, "").strip()
    ]
    if missing:
        raise ValueError("missing DingTalk environment variables: " + ", ".join(missing))
    return DingTalkCredentials(
        values["DINGTALK_CLIENT_ID"],
        values["DINGTALK_CLIENT_SECRET"],
    )


class JsonTransport(Protocol):
    def post_json(self, url: str, headers: dict[str, str], payload: dict[str, Any]) -> dict[str, Any]: ...

    def post_form(self, url: str, headers: dict[str, str], payload: dict[str, Any]) -> dict[str, Any]: ...

    def get_json(self, url: str, headers: dict[str, str]) -> dict[str, Any]: ...

class UrlLibJsonTransport:
    """Small HTTPS-only transport for the DingTalk token, contact and todo APIs."""

    _allowed_urls = {ACCESS_TOKEN_URL}

    def post_json(self, url: str, headers: dict[str, str], payload: dict[str, Any]) -> dict[str, Any]:
        if url not in self._allowed_urls and not url.startswith(TODO_TASK_URL_PREFIX):
            raise ValueError("unexpected DingTalk endpoint")
        request = urllib.request.Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", **headers},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                raw = response.read(2_000_000)
        except urllib.error.HTTPError as error:
            raise DingTalkApiError(_format_http_error(error, payload)) from error
        except urllib.error.URLError as error:
            raise DingTalkApiError("DingTalk API request failed") from error
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise DingTalkApiError("DingTalk API returned invalid JSON") from error
        if not isinstance(data, dict):
            raise DingTalkApiError("DingTalk API returned an invalid response")
        return data

    def post_form(self, url: str, headers: dict[str, str], payload: dict[str, Any]) -> dict[str, Any]:
        if url != USER_DETAIL_URL:
            raise ValueError("unexpected DingTalk endpoint")
        request = urllib.request.Request(
            url,
            data=urllib.parse.urlencode(payload).encode("utf-8"),
            headers={"Content-Type": "application/x-www-form-urlencoded;charset=utf-8", **headers},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                raw = response.read(2_000_000)
        except urllib.error.HTTPError as error:
            raise DingTalkApiError(_format_http_error(error, payload)) from error
        except urllib.error.URLError as error:
            raise DingTalkApiError("DingTalk API request failed") from error
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise DingTalkApiError("DingTalk API returned invalid JSON") from error
        if not isinstance(data, dict):
            raise DingTalkApiError("DingTalk API returned an invalid response")
        return data

    def get_json(self, url: str, headers: dict[str, str]) -> dict[str, Any]:
        if not url.startswith(CONTACT_USER_BY_MOBILE_URL) and not url.startswith(TODO_TASK_URL_PREFIX):
            raise ValueError("unexpected DingTalk endpoint")
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                raw = response.read(2_000_000)
        except urllib.error.HTTPError as error:
            raise DingTalkApiError(_format_http_error(error, {})) from error
        except urllib.error.URLError as error:
            raise DingTalkApiError("DingTalk API request failed") from error
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise DingTalkApiError("DingTalk API returned invalid JSON") from error
        if not isinstance(data, dict):
            raise DingTalkApiError("DingTalk API returned an invalid response")
        return data

class DingTalkClient:
    def __init__(self, credentials: DingTalkCredentials, *, transport: JsonTransport | None = None):
        self.credentials = credentials
        self.transport = transport or UrlLibJsonTransport()
        self._access_token: str | None = None
        self._token_expires_at = 0.0

    def lookup_user_id_by_mobile(self, mobile: str) -> str:
        normalized_mobile = re.sub(r"[\s-]", "", str(mobile))
        if not re.fullmatch(r"[1-9]\d{6,14}", normalized_mobile):
            raise ValueError("contact mobile must contain 7 to 15 digits")
        response = self.transport.get_json(
            CONTACT_USER_BY_MOBILE_URL + urllib.parse.quote(normalized_mobile, safe=""),
            {"x-acs-dingtalk-access-token": self._get_access_token()},
        )
        user_id = response.get("userId")
        if not isinstance(user_id, str) or not user_id.strip():
            raise DingTalkApiError("DingTalk did not return a contact userId")
        return user_id.strip()

    def create_pending_todo(
        self,
        *,
        owner_user_id: str,
        executor_user_id: str,
        source_id: str,
        subject: str,
        description: str,
        attachment_path: Path | None = None,
    ) -> str:
        owner_user_id = _require_nonempty_text(owner_user_id, "todo owner userId")
        executor_user_id = _require_nonempty_text(executor_user_id, "todo executor userId")
        source_id = _require_nonempty_text(source_id, "todo sourceId")
        subject = _require_nonempty_text(subject, "todo subject")
        if attachment_path is not None:
            raise DingTalkApiError(
                "live todo creation with attachments must use DingTalkTodoCliClient"
            )
        if len(subject) > 1024 or len(description) > 4096:
            raise ValueError("todo subject or description exceeds DingTalk limits")

        owner_union_id = self.get_user_union_id(owner_user_id)
        executor_union_id = self.get_user_union_id(executor_user_id)
        response = self.transport.post_json(
            f"{TODO_TASK_URL_PREFIX}{urllib.parse.quote(owner_union_id, safe='')}"
            f"/tasks?operatorId={urllib.parse.quote(owner_union_id, safe='')}",
            {"x-acs-dingtalk-access-token": self._get_access_token()},
            {
                "sourceId": source_id,
                "subject": subject,
                "creatorId": owner_union_id,
                "description": description,
                "executorIds": [executor_union_id],
                "isOnlyShowExecutor": True,
                "priority": 30,
                "todoType": "TODO",
            },
        )
        todo_id = response.get("id")
        if not isinstance(todo_id, str) or not todo_id.strip():
            raise DingTalkApiError("DingTalk did not return a todo task ID")
        return todo_id.strip()

    def get_todo_task(self, *, owner_user_id: str, todo_task_id: str) -> dict[str, Any]:
        """Return one task as seen by its creator; permission failures stay explicit."""
        owner_union_id = self.get_user_union_id(owner_user_id)
        todo_task_id = _require_nonempty_text(todo_task_id, "todo task ID")
        response = self.transport.get_json(
            f"{TODO_TASK_URL_PREFIX}{urllib.parse.quote(owner_union_id, safe='')}"
            f"/tasks/{urllib.parse.quote(todo_task_id, safe='')}?operatorId={urllib.parse.quote(owner_union_id, safe='')}",
            {"x-acs-dingtalk-access-token": self._get_access_token()},
        )
        task = response.get("task", response)
        if not isinstance(task, dict):
            raise DingTalkApiError("DingTalk returned an invalid todo task response")
        return task

    def get_todo_task_by_source(self, *, owner_user_id: str, source_id: str) -> dict[str, Any]:
        """Return the provider task created for a sourceId, if supported by DingTalk."""
        owner_union_id = self.get_user_union_id(owner_user_id)
        source_id = _require_nonempty_text(source_id, "todo sourceId")
        response = self.transport.get_json(
            f"{TODO_TASK_URL_PREFIX}{urllib.parse.quote(owner_union_id, safe='')}"
            f"/tasks/sources/{urllib.parse.quote(source_id, safe='')}",
            {"x-acs-dingtalk-access-token": self._get_access_token()},
        )
        task = response.get("task", response.get("data", response))
        if isinstance(task, list):
            task = task[0] if task else {}
        if not isinstance(task, dict):
            raise DingTalkApiError("DingTalk returned an invalid source task response")
        return task

    def list_todo_tasks(self, *, owner_user_id: str, page_size: int = 100) -> list[dict[str, Any]]:
        """List tasks owned by a user for deterministic sourceId-based backfill."""
        owner_union_id = self.get_user_union_id(owner_user_id)
        if not 1 <= page_size <= 100:
            raise ValueError("todo page size must be between 1 and 100")
        response = self.transport.post_json(
            f"{TODO_TASK_URL_PREFIX}{urllib.parse.quote(owner_union_id, safe='')}"
            "/org/tasks/query",
            {"x-acs-dingtalk-access-token": self._get_access_token()},
            {"maxResults": page_size},
        )
        tasks = response.get("todoCards", response.get("todoTasks", response.get("tasks", response.get("list", []))))
        if not isinstance(tasks, list) or not all(isinstance(task, dict) for task in tasks):
            raise DingTalkApiError("DingTalk returned an invalid todo task list")
        return [
            {"id": str(task.get("id") or task.get("taskId") or ""), **task}
            for task in tasks
        ]

    def get_user_union_id(self, user_id: str) -> str:
        user_id = _require_nonempty_text(user_id, "DingTalk userId")
        response = self.transport.post_form(
            USER_DETAIL_URL,
            {},
            {"access_token": self._get_access_token(), "userid": user_id, "language": "zh_CN"},
        )
        error_code = response.get("errcode")
        if str(error_code) != "0":
            message = str(response.get("errmsg", "user detail lookup rejected"))
            raise DingTalkApiError(f"DingTalk user detail error {error_code}: {message[:500]}")
        result = response.get("result")
        union_id = result.get("unionid") if isinstance(result, dict) else None
        if not isinstance(union_id, str) or not union_id.strip():
            raise DingTalkApiError("DingTalk did not return a user unionId")
        return union_id.strip()

    def _get_access_token(self) -> str:
        if self._access_token and time.monotonic() < self._token_expires_at:
            return self._access_token
        response = self.transport.post_json(
            ACCESS_TOKEN_URL,
            {},
            {"appKey": self.credentials.client_id, "appSecret": self.credentials.client_secret},
        )
        token = response.get("accessToken")
        expires_in = response.get("expireIn")
        if not isinstance(token, str) or not token.strip() or not isinstance(expires_in, int) or expires_in <= 60:
            raise DingTalkApiError("DingTalk did not return a usable access token")
        self._access_token = token
        self._token_expires_at = time.monotonic() + expires_in - 60
        return token


def build_detail_chunks(
    anomalies: Sequence[Anomaly],
    *,
    batch_label: str,
    max_content_chars: int = DEFAULT_MAX_CONTENT_CHARS,
) -> list[str]:
    if not batch_label.strip():
        raise ValueError("batch label is required")
    if not anomalies:
        raise ValueError("cannot send an empty anomaly detail")
    if max_content_chars < 160:
        raise ValueError("max content length is too small")

    cleaned_label = _clean_cell(batch_label)
    by_store: dict[str, list[Anomaly]] = {}
    for anomaly in anomalies:
        by_store.setdefault(_clean_cell(anomaly.store_name), []).append(anomaly)

    net_difference = round(sum(anomaly.difference for anomaly in anomalies), 2)
    header = _chunk_header(
        batch_label=cleaned_label,
        store_count=len(by_store),
        anomaly_count=len(anomalies),
        net_difference=net_difference,
        page_number=99,
        page_total=99,
    )
    body_limit = max_content_chars - len(header)
    if body_limit < 80:
        raise ValueError("max content length is too small for the message header")

    sections = [
        section
        for store_name, store_anomalies in by_store.items()
        for section in _build_store_sections(store_name, store_anomalies, body_limit)
    ]
    groups: list[list[str]] = [[]]
    for section in sections:
        current = groups[-1]
        candidate = "\n\n".join([*current, section])
        if current and len(candidate) > body_limit:
            groups.append([section])
        else:
            groups[-1].append(section)

    total = len(groups)
    return [
        _chunk_header(
            batch_label=cleaned_label,
            store_count=len(by_store),
            anomaly_count=len(anomalies),
            net_difference=net_difference,
            page_number=index,
            page_total=total,
        )
        + "\n\n"
        + "\n\n".join(rows)
        for index, rows in enumerate(groups, start=1)
    ]


def build_store_detail_files(
    anomalies: Sequence[Anomaly],
    *,
    daily_details: Sequence[DailyDetail] = (),
    unreconciled_item_details: Sequence[Anomaly] = (),
    batch_label: str,
    output_directory: Path,
    eligible_store_keys: set[str] | None = None,
) -> list[StoreDetailFile]:
    if not batch_label.strip():
        raise ValueError("batch label is required")
    if not anomalies and eligible_store_keys != set():
        raise ValueError("cannot build files for an empty anomaly detail")

    output_directory = Path(output_directory)
    output_directory.mkdir(parents=True, exist_ok=True)
    grouped: dict[str, list[Anomaly]] = {}
    for anomaly in anomalies:
        store_name = _clean_cell(anomaly.store_name)
        if eligible_store_keys is not None and normalize_store(store_name) not in eligible_store_keys:
            continue
        grouped.setdefault(store_name, []).append(anomaly)
    daily_by_store: dict[str, list[DailyDetail]] = {}
    for detail in daily_details:
        daily_by_store.setdefault(normalize_store(detail.store_name), []).append(detail)
    unreconciled_by_store: dict[str, list[Anomaly]] = {}
    for detail in unreconciled_item_details:
        unreconciled_by_store.setdefault(normalize_store(detail.store_name), []).append(detail)

    files: list[StoreDetailFile] = []
    month = _extract_batch_month(batch_label)
    for index, (store_name, store_anomalies) in enumerate(grouped.items(), start=1):
        path = output_directory / f"{_safe_store_file_name(store_name)}_{month}_异常数据.xlsx"
        if path.exists():
            raise FileExistsError(f"refusing to overwrite an existing message file: {path}")
        net_difference = round(sum(anomaly.difference for anomaly in store_anomalies), 2)
        _write_store_detail_workbook(
            path,
            batch_label=batch_label,
            store_name=store_name,
            daily_details=daily_by_store.get(normalize_store(store_name), []),
            unreconciled_item_details=unreconciled_by_store.get(normalize_store(store_name), []),
            anomalies=store_anomalies,
            net_difference=net_difference,
        )
        files.append(
            StoreDetailFile(
                store_name=store_name,
                path=path,
                anomaly_count=len(store_anomalies),
                net_difference=net_difference,
            )
        )
    return files


def create_routed_store_todos(
    client: TodoCreationClient,
    *,
    files: Sequence[StoreDetailFile],
    recipient_by_store: dict[str, str],
    todo_owner_user_id: str | None = None,
) -> StoreFileDispatchResult:
    if not files:
        raise ValueError("cannot send an empty file set")

    normalized_recipients = {
        normalize_store(store_name): str(user_id).strip()
        for store_name, user_id in recipient_by_store.items()
        if normalize_store(store_name) and str(user_id).strip()
    }
    unmapped_stores: list[str] = []
    todo_task_ids: list[str] = []
    created_stores: list[str] = []
    dispatches: list[StoreFileDispatch] = []
    for file in files:
        recipient_user_id = normalized_recipients.get(normalize_store(file.store_name))
        if not recipient_user_id:
            unmapped_stores.append(file.store_name)
            continue
        source_id = store_todo_source_id(file)
        try:
            if not todo_owner_user_id:
                dispatches.append(StoreFileDispatch(
                    store_name=file.store_name, recipient_user_id=recipient_user_id, file_name=file.path.name,
                    source_id=source_id,
                    error="todo owner userId was not supplied; no todo was created",
                ))
                continue
            todo_task_id = client.create_pending_todo(
                    owner_user_id=todo_owner_user_id,
                    executor_user_id=recipient_user_id,
                    source_id=source_id,
                    subject=f"【待处理】{_clean_cell(file.store_name)}采购对账异常",
                    description=(
                        f"门店：{_clean_cell(file.store_name)}\n"
                        f"异常条数：{file.anomaly_count}\n"
                        f"净差异：{_format_amount(file.net_difference)}\n"
                        f"异常明细文件：{file.path.name}\n"
                        "请在采购对账系统中下载并核查该文件。"
                    ),
                    attachment_path=file.path,
                )
            todo_task_ids.append(todo_task_id)
            created_stores.append(file.store_name)
            dispatches.append(StoreFileDispatch(
                store_name=file.store_name, recipient_user_id=recipient_user_id, file_name=file.path.name,
                source_id=source_id, todo_task_id=todo_task_id,
                todo_owner_user_id=todo_owner_user_id,
            ))
        except (DingTalkApiError, ValueError, OSError) as error:
            dispatches.append(StoreFileDispatch(
                store_name=file.store_name, recipient_user_id=recipient_user_id, file_name=file.path.name,
                source_id=source_id, todo_task_id=getattr(error, "todo_task_id", None),
                todo_owner_user_id=todo_owner_user_id,
                error=f"{type(error).__name__}: {error}",
            ))
    return StoreFileDispatchResult(
        unmapped_stores=unmapped_stores,
        todo_task_ids=todo_task_ids,
        sent_stores=created_stores,
        dispatches=dispatches,
    )


def _require_nonempty_text(value: str, label: str) -> str:
    text = str(value).strip()
    if not text:
        raise ValueError(f"{label} is required")
    return text


def _validate_todo_attachment(file_path: Path) -> Path:
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"todo attachment not found: {path}")
    if path.suffix.lower() != ".xlsx":
        raise ValueError("todo attachment must be an .xlsx file")
    return path


def _redact_cli_output(value: str) -> str:
    text = str(value or "").replace("\n", " ").strip()
    return re.sub(r"(?i)(token|secret|authorization|access_token)=?[^, ]+", r"\1=[REDACTED]", text)


def _parse_cli_json(output: str) -> dict[str, Any] | None:
    candidates = [output, *reversed([line.strip() for line in output.splitlines() if line.strip()])]
    for candidate in candidates:
        try:
            payload = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            return payload
    return None


def _task_id_from_cli_response(response: Any) -> str | None:
    """Find the todo task ID anywhere in a dws JSON envelope."""
    if isinstance(response, dict):
        for key in ("id", "todoTaskId", "taskId"):
            value = response.get(key)
            if isinstance(value, bool):
                continue
            if isinstance(value, int):
                return str(value)
            if isinstance(value, str) and value.strip():
                return value.strip()
        for value in response.values():
            task_id = _task_id_from_cli_response(value)
            if task_id:
                return task_id
    elif isinstance(response, list):
        for item in response:
            task_id = _task_id_from_cli_response(item)
            if task_id:
                return task_id
    return None


def store_todo_source_id(file: StoreDetailFile) -> str:
    """Stable local idempotency key for one store file in one batch."""
    identity = f"{normalize_store(file.store_name)}|{file.path.stem}"
    return "purchase-reconciliation:" + sha256(identity.encode("utf-8")).hexdigest()


def todo_ref_for_source_id(source_id: str) -> str:
    """Short marker embedded in the todo title so a run can be matched again."""
    return sha256(str(source_id).encode("utf-8")).hexdigest()[:10]


def todo_ref_from_subject(subject: str) -> str | None:
    match = TODO_REF_PATTERN.search(str(subject or ""))
    return match.group(1) if match else None


def _payload_error(payload: Any) -> str | None:
    """Return a safe error description when a dws envelope reports failure."""
    if isinstance(payload, dict):
        error_code = payload.get("errorCode")
        error_message = payload.get("errorMsg")
        if error_code or error_message:
            return f"{error_code or 'error'}: {error_message or ''}".strip()
        if payload.get("success") is False or payload.get("ok") is False:
            return json.dumps(payload, ensure_ascii=False)[:400]
        error = payload.get("error")
        if error:
            return json.dumps(error, ensure_ascii=False)[:400]
        for value in payload.values():
            found = _payload_error(value)
            if found:
                return found
    elif isinstance(payload, list):
        for item in payload:
            found = _payload_error(item)
            if found:
                return found
    return None


def _collect_todo_dicts(payload: Any) -> list[dict[str, Any]]:
    """Collect every todo-shaped dict from a dws list envelope."""
    collected: list[dict[str, Any]] = []
    if isinstance(payload, dict):
        if "taskId" in payload:
            collected.append(payload)
            return collected
        for value in payload.values():
            collected.extend(_collect_todo_dicts(value))
    elif isinstance(payload, list):
        for item in payload:
            collected.extend(_collect_todo_dicts(item))
    return collected


def _todo_detail_from_payload(payload: Any) -> dict[str, Any] | None:
    """Find the richest todo detail dict in a dws get envelope."""
    candidates = _collect_todo_dicts(payload)
    if not candidates:
        return None
    for candidate in candidates:
        if "isDone" in candidate or "finishTime" in candidate:
            return candidate
    return candidates[0]


def _normalize_todo(detail: dict[str, Any]) -> dict[str, Any]:
    """Expose `id` alongside the provider `taskId` for the receipt ledger."""
    normalized = dict(detail)
    task_id = normalized.get("taskId") or normalized.get("id") or normalized.get("todoTaskId")
    if task_id is not None:
        normalized["id"] = str(task_id)
        normalized.setdefault("taskId", str(task_id))
    for key in ("finishTime", "completedTime", "modifiedTime", "createdTime"):
        value = normalized.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 10_000_000_000:
            normalized[key] = datetime.fromtimestamp(
                value / 1000, tz=timezone.utc
            ).isoformat(timespec="seconds")
    return normalized


def _write_store_detail_workbook(
    path: Path,
    *,
    batch_label: str,
    store_name: str,
    daily_details: Sequence[DailyDetail],
    unreconciled_item_details: Sequence[Anomaly],
    anomalies: Sequence[Anomaly],
    net_difference: float,
) -> None:
    # 回执同步部署不需要 Excel 写入依赖；仅在实际生成待推送门店文件时再加载。
    from openpyxl import Workbook
    workbook = Workbook()
    try:
        daily_sheet = workbook.active
        daily_sheet.title = "每日明细"
        daily_sheet.append(["门店名称", "日期", "入库金额", "供应商送货金额", "差异"])
        for detail in sorted(daily_details, key=lambda item: item.date):
            daily_sheet.append(
                [
                    _excel_safe_text(store_name),
                    _excel_safe_text(detail.date),
                    detail.system_amount,
                    detail.supplier_amount,
                    detail.difference,
                ]
            )

        unreconciled_sheet = workbook.create_sheet("未进行平账的物品级细节差异")
        _write_item_detail_rows(unreconciled_sheet, store_name, unreconciled_item_details)

        anomaly_sheet = workbook.create_sheet("异常差异明细")
        _write_item_detail_rows(anomaly_sheet, store_name, anomalies)

        _style_store_daily_sheet(daily_sheet)
        _style_store_anomaly_sheet(unreconciled_sheet)
        _style_store_anomaly_sheet(anomaly_sheet)
        workbook.save(path)
    finally:
        workbook.close()


def _write_item_detail_rows(sheet, store_name: str, details: Sequence[Anomaly]) -> None:
    sheet.append(["门店名称", "日期", "商品名", "入库金额", "供应商送货金额", "差异"])
    for detail in details:
        sheet.append(
            [
                _excel_safe_text(store_name),
                _excel_safe_text(detail.date),
                _excel_safe_text(detail.system_product or detail.supplier_product),
                detail.system_amount or 0,
                detail.supplier_amount or 0,
                detail.difference,
            ]
        )


def _style_store_daily_sheet(sheet) -> None:
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for column, width in {
        "A": 40,
        "B": 16,
        "C": 16,
        "D": 20,
        "E": 16,
    }.items():
        sheet.column_dimensions[column].width = width
    header_fill = PatternFill("solid", fgColor="4472C4")
    header_font = Font(name="宋体", size=11, bold=True, color="FFFFFF")
    body_font = Font(name="宋体", size=11)
    thin = Side("thin", color="D9E2F3")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    matched_fill = PatternFill("solid", fgColor="C6EFCE")
    mismatch_fill = PatternFill("solid", fgColor="FFC7CE")
    one_sided_fill = PatternFill("solid", fgColor="FFEB9C")
    for cell in sheet[1]:
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = border
    for row in sheet.iter_rows(min_row=2, min_col=1, max_col=5):
        system_amount = float(row[2].value or 0)
        supplier_amount = float(row[3].value or 0)
        difference = float(row[4].value or 0)
        fill = (
            matched_fill
            if abs(difference) < 0.01
            else one_sided_fill
            if abs(system_amount) < 0.01 or abs(supplier_amount) < 0.01
            else mismatch_fill
        )
        for cell in row:
            cell.fill = fill
            cell.font = body_font
            cell.border = border
            if cell.column in (3, 4, 5):
                cell.number_format = "#,##0.00"
                cell.alignment = Alignment(horizontal="right", vertical="center")
            else:
                cell.alignment = Alignment(vertical="center")


def _style_store_anomaly_sheet(sheet) -> None:
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for column, width in {
        "A": 40,
        "B": 16,
        "C": 30,
            "D": 16,
            "E": 20,
            "F": 16,
    }.items():
        sheet.column_dimensions[column].width = width
    header_fill = PatternFill("solid", fgColor="4472C4")
    header_font = Font(name="宋体", size=11, bold=True, color="FFFFFF")
    body_font = Font(name="宋体", size=11)
    thin = Side("thin", color="D9E2F3")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    body_fill = PatternFill("solid", fgColor="FFFFFF")
    for cell in sheet[1]:
        cell.fill = header_fill
        cell.font = header_font
        cell.border = border
    for row in sheet.iter_rows(min_row=2, min_col=1, max_col=6):
        for cell in row:
            cell.fill = body_fill
            cell.font = body_font
            cell.border = border
            if cell.column in (4, 5, 6):
                cell.number_format = "#,##0.00;[Red]-#,##0.00"
                cell.alignment = Alignment(horizontal="right", vertical="center")
            else:
                cell.alignment = Alignment(vertical="center")


def _excel_safe_text(value: object) -> str:
    text = _clean_cell(value)
    return f"'{text}" if text[:1] in {"=", "+", "-", "@"} else text


def _extract_batch_month(batch_label: str) -> str:
    match = re.search(r"(?<!\d)(20\d{2})\s*(?:[-./年])\s*(1[0-2]|0?[1-9])(?:\s*月)?", batch_label)
    if match is None:
        raise ValueError("batch label must include a month such as 2026-07")
    return f"{match.group(1)}-{int(match.group(2)):02d}"


def _safe_store_file_name(store_name: str) -> str:
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", _clean_cell(store_name)).strip(". ")
    if not value:
        raise ValueError("store name cannot produce an empty file name")
    return value[:80]


def _chunk_header(
    *,
    batch_label: str,
    store_count: int,
    anomaly_count: int,
    net_difference: float,
    page_number: int,
    page_total: int,
) -> str:
    return (
        f"# 采购对账异常明细（按门店）\n"
        f"批次：{batch_label}\n"
        f"门店数：{store_count} 家；异常：{anomaly_count} 条；净差异：{_format_amount(net_difference)}\n"
        f"第 {page_number}/{page_total} 条"
    )


def _build_store_sections(store_name: str, anomalies: Sequence[Anomaly], body_limit: int) -> list[str]:
    net_difference = round(sum(anomaly.difference for anomaly in anomalies), 2)
    heading = f"## 门店：{store_name}\n异常：{len(anomalies)} 条；净差异：{_format_amount(net_difference)}"
    detail_lines = [_format_anomaly_detail(anomaly) for anomaly in anomalies]
    sections: list[str] = []
    current_lines = [heading]
    for line in detail_lines:
        candidate = "\n".join([*current_lines, line])
        if len(candidate) <= body_limit:
            current_lines.append(line)
            continue
        if len(current_lines) == 1:
            raise ValueError("an anomaly row is too large to send without truncation")
        sections.append("\n".join(current_lines))
        current_lines = [f"{heading}（续）", line]
        if len("\n".join(current_lines)) > body_limit:
            raise ValueError("an anomaly row is too large to send without truncation")
    sections.append("\n".join(current_lines))
    return sections


def _format_anomaly_detail(anomaly: Anomaly) -> str:
    return (
        f"- {_clean_cell(anomaly.date)}｜美团商品：{_clean_cell(anomaly.system_product) or '无'}｜"
        f"美团未平：{_format_amount(anomaly.system_amount)}｜"
        f"供应商商品：{_clean_cell(anomaly.supplier_product) or '无'}｜"
        f"供应商未平：{_format_amount(anomaly.supplier_amount)}｜差异：{_format_amount(anomaly.difference)}"
    )


def _clean_cell(value: object) -> str:
    return str(value or "-").replace("\r", " ").replace("\n", " ").replace("|", "／").strip() or "-"


def _format_amount(value: float | None) -> str:
    return "-" if value is None else f"{value:,.2f}"


def _format_http_error(error: urllib.error.HTTPError, payload: dict[str, Any]) -> str:
    try:
        raw = error.read(20_000)
        body = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return f"DingTalk API returned HTTP {error.code}"
    if not isinstance(body, dict):
        return f"DingTalk API returned HTTP {error.code}"
    code = body.get("code", body.get("errcode", f"HTTP {error.code}"))
    message = body.get("message", body.get("errmsg", "request rejected"))
    safe_code = _redact_error_text(str(code), payload)
    safe_message = _redact_error_text(str(message), payload)
    return f"DingTalk API error {safe_code}: {safe_message[:500]}"


def _redact_error_text(value: str, payload: dict[str, Any]) -> str:
    result = value
    for secret_value in _string_values(payload):
        if len(secret_value) >= 4:
            result = result.replace(secret_value, "[REDACTED]")
    return result


def _string_values(value: Any) -> list[str]:
    if isinstance(value, dict):
        return [item for nested in value.values() for item in _string_values(nested)]
    if isinstance(value, list):
        return [item for nested in value for item in _string_values(nested)]
    return [value] if isinstance(value, str) else []

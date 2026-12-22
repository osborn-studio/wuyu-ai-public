from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator, Literal
from urllib.parse import urlparse

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .procurement.api import build_router
from .payroll.api import build_payroll_router, MAX_UPLOAD_BYTES as MAX_PAYROLL_REQUEST_BYTES
from .procurement.domain import BatchRepository
from .reviews.api import build_reviews_router
from .reviews.service import ReviewService
from .reviews.full_analysis import AnalysisService, build_analysis_router
from .reviews.review_sources import MAX_TOTAL as MAX_REVIEW_ORIGINALS_BYTES

BASE_DIR = Path(__file__).resolve().parent.parent
PUBLIC_DIR = BASE_DIR / "public"
HOME_PAGE_DIR = BASE_DIR / "home_page"
load_dotenv(BASE_DIR / ".env")

LOGGER = logging.getLogger("web_qa")
HARD_MAX_MESSAGE_CHARS = 8_000
HARD_MAX_MESSAGES = 25
MAX_REQUEST_BYTES = 64 * 1024
MAX_PROCUREMENT_REQUEST_BYTES = 64 * 1024 * 1024
MAX_REVIEW_REQUEST_BYTES = 33 * 1024 * 1024  # 32 MB workbook plus multipart framing


def _read_int(name: str, default: int, minimum: int, maximum: int) -> int:
    raw_value = os.getenv(name, str(default))
    try:
        value = int(raw_value)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer") from exc
    if not minimum <= value <= maximum:
        raise RuntimeError(f"{name} must be between {minimum} and {maximum}")
    return value


def _read_float(name: str, default: float, minimum: float, maximum: float) -> float:
    raw_value = os.getenv(name, str(default))
    try:
        value = float(raw_value)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a number") from exc
    if not minimum <= value <= maximum:
        raise RuntimeError(f"{name} must be between {minimum} and {maximum}")
    return value


@dataclass(frozen=True)
class Settings:
    hermes_api_url: str = ""
    hermes_api_key: str = ""
    hermes_model: str = ""
    system_prompt: str = (
        "你是一个严谨、简洁的在线问答助手。请优先使用中文回答；"
        "不知道答案时应明确说明，不要编造事实或来源。"
    )
    timeout_seconds: float = 60.0
    max_output_tokens: int = 1_200
    max_message_chars: int = 4_000
    max_messages: int = 13
    rate_limit_per_minute: int = 20

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            hermes_api_url=os.getenv("HERMES_API_URL", "").strip(),
            hermes_api_key=os.getenv("HERMES_API_KEY", "").strip(),
            hermes_model=os.getenv("HERMES_MODEL", "").strip(),
            system_prompt=os.getenv("HERMES_SYSTEM_PROMPT", cls.system_prompt).strip(),
            timeout_seconds=_read_float("HERMES_TIMEOUT_SECONDS", 60.0, 1.0, 300.0),
            max_output_tokens=_read_int("HERMES_MAX_OUTPUT_TOKENS", 1_200, 1, 32_000),
            max_message_chars=_read_int(
                "MAX_MESSAGE_CHARS", 4_000, 1, HARD_MAX_MESSAGE_CHARS
            ),
            max_messages=_read_int("MAX_CONTEXT_MESSAGES", 13, 1, HARD_MAX_MESSAGES),
            rate_limit_per_minute=_read_int("RATE_LIMIT_PER_MINUTE", 20, 1, 10_000),
        )

    @property
    def is_configured(self) -> bool:
        parsed_url = urlparse(self.hermes_api_url)
        return bool(
            parsed_url.scheme in {"http", "https"}
            and parsed_url.netloc
            and self.hermes_api_key
            and self.hermes_model
        )


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=HARD_MAX_MESSAGE_CHARS)

    @field_validator("content", mode="before")
    @classmethod
    def strip_content(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    messages: list[ChatMessage] = Field(min_length=1, max_length=HARD_MAX_MESSAGES)

    @model_validator(mode="after")
    def validate_conversation(self) -> "ChatRequest":
        if self.messages[0].role != "user" or self.messages[-1].role != "user":
            raise ValueError("conversation must start and end with a user message")

        for previous, current in zip(self.messages, self.messages[1:]):
            if previous.role == current.role:
                raise ValueError("conversation roles must alternate")
        return self


class SourceItem(BaseModel):
    title: str
    url: str | None = None


class ChatResponse(BaseModel):
    answer: str
    sources: list[SourceItem] = Field(default_factory=list)


class InMemoryRateLimiter:
    def __init__(self, max_requests: int, window_seconds: float = 60.0) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._requests: dict[str, deque[float]] = defaultdict(deque)
        self._lock = asyncio.Lock()
        self._checks = 0

    async def allow(self, key: str) -> bool:
        now = time.monotonic()
        cutoff = now - self.window_seconds

        async with self._lock:
            timestamps = self._requests[key]
            while timestamps and timestamps[0] <= cutoff:
                timestamps.popleft()

            if len(timestamps) >= self.max_requests:
                return False

            timestamps.append(now)
            self._checks += 1
            if self._checks % 100 == 0:
                stale_keys = [
                    bucket_key
                    for bucket_key, bucket in self._requests.items()
                    if not bucket or bucket[-1] <= cutoff
                ]
                for bucket_key in stale_keys:
                    self._requests.pop(bucket_key, None)
            return True


def _safe_source(annotation: Any) -> SourceItem | None:
    if not isinstance(annotation, dict):
        return None

    raw_url = annotation.get("url")
    url: str | None = None
    if isinstance(raw_url, str):
        parsed = urlparse(raw_url)
        if parsed.scheme in {"http", "https"} and parsed.netloc:
            url = raw_url

    raw_title = annotation.get("title") or annotation.get("filename")
    title = raw_title.strip() if isinstance(raw_title, str) else ""
    if not title and url:
        title = urlparse(url).netloc
    if not title:
        return None

    return SourceItem(title=title[:200], url=url)


def _collect_response_content(
    data: dict[str, Any],
) -> tuple[list[str], list[SourceItem]]:
    chunks: list[str] = []
    sources: list[SourceItem] = []

    output = data.get("output")
    if not isinstance(output, list):
        return chunks, sources

    for item in output:
        if not isinstance(item, dict):
            continue
        content_items = item.get("content")
        if not isinstance(content_items, list):
            continue
        for content in content_items:
            if not isinstance(content, dict):
                continue
            text = content.get("text")
            if isinstance(text, str) and text.strip():
                chunks.append(text.strip())
            elif isinstance(text, dict):
                value = text.get("value")
                if isinstance(value, str) and value.strip():
                    chunks.append(value.strip())

            annotations = content.get("annotations")
            if isinstance(annotations, list):
                for annotation in annotations:
                    source = _safe_source(annotation)
                    if source:
                        sources.append(source)

    return chunks, sources


def _unique_sources(sources: list[SourceItem]) -> list[SourceItem]:
    unique_sources: list[SourceItem] = []
    seen_sources: set[tuple[str, str | None]] = set()
    for source in sources:
        key = (source.title, source.url)
        if key not in seen_sources:
            seen_sources.add(key)
            unique_sources.append(source)
        if len(unique_sources) == 5:
            break
    return unique_sources


def extract_answer(data: Any) -> tuple[str, list[SourceItem]]:
    if not isinstance(data, dict):
        raise ValueError("Hermes returned a non-object response")

    chunks, sources = _collect_response_content(data)

    if not chunks:
        output_text = data.get("output_text")
        if isinstance(output_text, str) and output_text.strip():
            chunks.append(output_text.strip())

    # Some Responses-compatible servers retain the Chat Completions envelope.
    if not chunks:
        choices = data.get("choices")
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            message = choices[0].get("message")
            if isinstance(message, dict):
                content = message.get("content")
                if isinstance(content, str) and content.strip():
                    chunks.append(content.strip())

    answer = "\n".join(chunks).strip()
    if not answer:
        raise ValueError("Hermes response did not contain answer text")

    return answer, _unique_sources(sources)


async def iter_sse_events(
    response: httpx.Response,
) -> AsyncIterator[tuple[str | None, str]]:
    event_name: str | None = None
    data_lines: list[str] = []

    async for line in response.aiter_lines():
        if not line:
            if data_lines:
                yield event_name, "\n".join(data_lines)
            event_name = None
            data_lines = []
            continue
        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            event_name = line[6:].strip() or None
        elif line.startswith("data:"):
            data_lines.append(line[5:].lstrip())

    if data_lines:
        yield event_name, "\n".join(data_lines)


def _extract_stream_delta(event_type: str, payload: Any) -> str:
    delta_event_types = {
        "delta",
        "response.output_text.delta",
        "response.text.delta",
        "output_text.delta",
    }
    if isinstance(payload, str):
        return payload if event_type in delta_event_types else ""
    if not isinstance(payload, dict):
        return ""

    if event_type in delta_event_types:
        delta = payload.get("delta")
        if isinstance(delta, str):
            return delta
        if isinstance(delta, dict):
            text = delta.get("text") or delta.get("content")
            if isinstance(text, str):
                return text

    choices = payload.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        choice_delta = choices[0].get("delta")
        if isinstance(choice_delta, dict):
            content = choice_delta.get("content")
            if isinstance(content, str):
                return content

    return ""


def _extract_stream_sources(event_type: str, payload: Any) -> list[SourceItem]:
    if not isinstance(payload, dict):
        return []

    sources: list[SourceItem] = []
    annotation = payload.get("annotation")
    source = _safe_source(annotation)
    if source:
        sources.append(source)

    annotations = payload.get("annotations")
    if isinstance(annotations, list):
        for item in annotations:
            source = _safe_source(item)
            if source:
                sources.append(source)

    if event_type in {"response.completed", "response.done"}:
        completed_response = payload.get("response", payload)
        if isinstance(completed_response, dict):
            _, completed_sources = _collect_response_content(completed_response)
            sources.extend(completed_sources)

    return sources


def _extract_stream_fallback_answer(event_type: str, payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""

    if event_type in {"response.output_text.done", "output_text.done"}:
        text = payload.get("text")
        return text if isinstance(text, str) else ""

    if event_type in {"response.completed", "response.done"}:
        completed_response = payload.get("response", payload)
        try:
            answer, _ = extract_answer(completed_response)
        except (TypeError, ValueError):
            return ""
        return answer

    return ""


def _encode_sse(event_name: str, payload: dict[str, Any]) -> str:
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event_name}\ndata: {data}\n\n"


async def stream_hermes_response(
    upstream_response: httpx.Response,
) -> AsyncIterator[str]:
    emitted_text = False
    sources: list[SourceItem] = []

    try:
        content_type = upstream_response.headers.get("content-type", "").lower()
        if "text/event-stream" not in content_type:
            response_data = json.loads(await upstream_response.aread())
            answer, sources = extract_answer(response_data)
            emitted_text = True
            yield _encode_sse("delta", {"delta": answer})
        else:
            async for event_name, raw_data in iter_sse_events(upstream_response):
                if raw_data.strip() == "[DONE]":
                    break

                try:
                    payload: Any = json.loads(raw_data)
                except json.JSONDecodeError:
                    payload = raw_data

                payload_type = payload.get("type") if isinstance(payload, dict) else None
                event_type = (
                    payload_type
                    if isinstance(payload_type, str)
                    else event_name or "message"
                )

                if event_type in {
                    "error",
                    "response.error",
                    "response.failed",
                    "response.incomplete",
                }:
                    yield _encode_sse(
                        "error", {"detail": "问答服务生成回答时发生错误。"}
                    )
                    return

                sources.extend(_extract_stream_sources(event_type, payload))
                delta = _extract_stream_delta(event_type, payload)
                if not delta and not emitted_text:
                    delta = _extract_stream_fallback_answer(event_type, payload)
                if delta:
                    emitted_text = True
                    yield _encode_sse("delta", {"delta": delta})

                if event_type in {"response.completed", "response.done"}:
                    break

        if not emitted_text:
            yield _encode_sse("error", {"detail": "问答服务没有返回有效内容。"})
            return

        unique_sources = _unique_sources(sources)
        if unique_sources:
            yield _encode_sse(
                "sources",
                {"sources": [source.model_dump() for source in unique_sources]},
            )
        yield _encode_sse("done", {})
    except asyncio.CancelledError:
        raise
    except httpx.TimeoutException:
        yield _encode_sse("error", {"detail": "回答超时，请稍后重试。"})
    except httpx.RequestError as exc:
        LOGGER.warning("Hermes stream interrupted: %s", type(exc).__name__)
        yield _encode_sse("error", {"detail": "问答服务连接已中断。"})
    except (TypeError, ValueError) as exc:
        LOGGER.warning("Could not parse Hermes stream: %s", str(exc))
        yield _encode_sse("error", {"detail": "问答服务返回了无效内容。"})
    finally:
        await upstream_response.aclose()


def create_app(
    settings: Settings | None = None,
    hermes_transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    app_settings = settings or Settings.from_env()
    rate_limiter = InMemoryRateLimiter(app_settings.rate_limit_per_minute)

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        timeout = httpx.Timeout(
            app_settings.timeout_seconds,
            connect=min(10.0, app_settings.timeout_seconds),
        )
        application.state.hermes_client = httpx.AsyncClient(
            timeout=timeout,
            transport=hermes_transport,
            limits=httpx.Limits(max_connections=100, max_keepalive_connections=20),
        )
        application.state.review_analysis.start()
        try:
            yield
        finally:
            application.state.review_analysis.stop()
            await application.state.hermes_client.aclose()

    application = FastAPI(
        title="在线问答服务",
        version="1.0.0",
        lifespan=lifespan,
    )
    application.state.settings = app_settings
    procurement_database = Path(os.getenv("PROCUREMENT_DATABASE", str(BASE_DIR / "data" / "procurement.db")))
    procurement_storage = Path(os.getenv("PROCUREMENT_STORAGE", str(BASE_DIR / "data" / "procurement")))
    application.include_router(build_router(BatchRepository(procurement_database), procurement_storage))
    payroll_storage = Path(os.getenv("PAYROLL_STORAGE", str(procurement_database.parent / "payroll")))
    application.include_router(build_payroll_router(payroll_storage))
    review_storage = Path(os.getenv("REVIEWS_STORAGE", str(procurement_database.parent / "reviews")))
    from .reviews.portal_star_config import desktop_portal
    desktop_reviews = desktop_portal(review_storage)
    application.state.review_service = ReviewService(
        review_storage, BASE_DIR / "app/reviews/assets/star-template.xlsx", portal_stars=desktop_reviews
    )
    application.include_router(build_reviews_router(application.state.review_service))
    application.state.review_analysis = AnalysisService(review_storage / "full-analysis", star_storage=review_storage)
    application.include_router(build_analysis_router(application.state.review_analysis))

    # The local desktop launcher selects this separate directory. No production model override.
    if desktop_reviews or os.getenv("WUYU_REVIEW_ORIGIN"):
        from .reviews.portal63 import build_router as build_local_review63
        lab = Path(os.getenv("WUYU_LAB_PATH", str(BASE_DIR.parent.parent / "wuyu-reviews-lab2")))
        if (lab / "cache").is_dir():
            os.environ.setdefault("TIKTOKEN_CACHE_DIR", str(lab / "cache"))
        application.include_router(build_local_review63(review_storage))

    @application.middleware("http")
    async def request_guards(request: Request, call_next):
        content_length = request.headers.get("content-length")
        if request.url.path.startswith("/api/") and content_length:
            try:
                request_limit = (MAX_PROCUREMENT_REQUEST_BYTES
                                 if request.url.path.startswith("/api/procurement/")
                                 else MAX_PAYROLL_REQUEST_BYTES
                                 if request.url.path.startswith("/api/payroll/")
                                 else MAX_REVIEW_ORIGINALS_BYTES + 1024 * 1024
                                 if request.url.path in {"/api/reviews/analysis/jobs", "/api/reviews/analysis/jobs/auto",
                                                         "/api/reviews/analysis/candidates"}
                                 else MAX_REVIEW_REQUEST_BYTES
                                 if request.url.path.startswith("/api/reviews/")
                                 else MAX_REQUEST_BYTES)
                is_too_large = int(content_length) > request_limit
            except ValueError:
                is_too_large = True
            if is_too_large:
                response = JSONResponse(
                    status_code=413,
                    content={"detail": "请求内容过大。"},
                )
            else:
                response = await call_next(request)
        else:
            response = await call_next(request)

        if request.url.path.startswith("/api/payroll/"):
            response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' https://g.alicdn.com/dingding/dingtalk-jsapi/; "
            "style-src 'self'; "
            "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; "
            "base-uri 'self'; form-action 'self'"
        )
        return response

    @application.get("/api/health")
    async def health() -> dict[str, str]:
        status = "ok" if app_settings.is_configured else "setup_required"
        return {"status": status}

    @application.get("/reviews", include_in_schema=False)
    def reviews():
        return RedirectResponse("/?reviews=1&reviewTab=stars")

    @application.get("/reviews/stars", include_in_schema=False)
    def review_stars():
        return FileResponse(PUBLIC_DIR / "reviews-stars.html", headers={"Cache-Control": "no-cache"})

    @application.get("/reviews/analysis", include_in_schema=False)
    def review_analysis():
        return RedirectResponse("/?reviews=1&reviewTab=analysis")

    @application.get("/payroll", include_in_schema=False)
    def payroll():
        return FileResponse(PUBLIC_DIR / "payroll.html", headers={"Cache-Control": "no-store"})

    async def prepare_hermes_request(
        payload: ChatRequest,
        request: Request,
        *,
        stream: bool,
    ) -> tuple[dict[str, Any], dict[str, str]]:
        client_host = request.client.host if request.client else "unknown"
        if not await rate_limiter.allow(client_host):
            raise HTTPException(
                status_code=429,
                detail="请求过于频繁，请稍后再试。",
                headers={"Retry-After": "60"},
            )

        if not app_settings.is_configured:
            raise HTTPException(status_code=503, detail="问答服务尚未完成配置。")

        if len(payload.messages) > app_settings.max_messages:
            raise HTTPException(status_code=422, detail="对话历史过长，请刷新后重试。")
        if any(
            len(message.content) > app_settings.max_message_chars
            for message in payload.messages
        ):
            raise HTTPException(status_code=422, detail="单条消息内容过长。")

        hermes_payload: dict[str, Any] = {
            "model": app_settings.hermes_model,
            "input": [message.model_dump() for message in payload.messages],
            "instructions": app_settings.system_prompt,
            "max_output_tokens": app_settings.max_output_tokens,
            "store": False,
        }
        if stream:
            hermes_payload["stream"] = True

        headers = {
            "Authorization": f"Bearer {app_settings.hermes_api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream" if stream else "application/json",
        }
        return hermes_payload, headers

    @application.post("/api/chat", response_model=ChatResponse)
    async def chat(payload: ChatRequest, request: Request) -> ChatResponse:
        hermes_payload, headers = await prepare_hermes_request(
            payload, request, stream=False
        )

        try:
            upstream_response = await request.app.state.hermes_client.post(
                app_settings.hermes_api_url,
                headers=headers,
                json=hermes_payload,
            )
            upstream_response.raise_for_status()
        except httpx.TimeoutException as exc:
            raise HTTPException(status_code=504, detail="回答超时，请稍后重试。") from exc
        except httpx.HTTPStatusError as exc:
            upstream_request_id = exc.response.headers.get("x-request-id", "unknown")
            LOGGER.warning(
                "Hermes request failed: status=%s request_id=%s",
                exc.response.status_code,
                upstream_request_id,
            )
            raise HTTPException(status_code=502, detail="问答服务暂时不可用。") from exc
        except httpx.RequestError as exc:
            LOGGER.warning("Could not connect to Hermes: %s", type(exc).__name__)
            raise HTTPException(status_code=502, detail="无法连接问答服务。") from exc

        try:
            response_data = upstream_response.json()
            answer, sources = extract_answer(response_data)
        except (ValueError, TypeError) as exc:
            LOGGER.warning("Could not parse Hermes response: %s", str(exc))
            raise HTTPException(status_code=502, detail="问答服务返回了无效内容。") from exc

        return ChatResponse(answer=answer, sources=sources)

    @application.post("/api/chat/stream")
    async def chat_stream(
        payload: ChatRequest,
        request: Request,
    ) -> StreamingResponse:
        hermes_payload, headers = await prepare_hermes_request(
            payload, request, stream=True
        )
        client: httpx.AsyncClient = request.app.state.hermes_client
        upstream_request = client.build_request(
            "POST",
            app_settings.hermes_api_url,
            headers=headers,
            json=hermes_payload,
        )

        try:
            upstream_response = await client.send(upstream_request, stream=True)
        except httpx.TimeoutException as exc:
            raise HTTPException(status_code=504, detail="回答超时，请稍后重试。") from exc
        except httpx.RequestError as exc:
            LOGGER.warning("Could not connect to Hermes: %s", type(exc).__name__)
            raise HTTPException(status_code=502, detail="无法连接问答服务。") from exc

        if not 200 <= upstream_response.status_code < 300:
            upstream_request_id = upstream_response.headers.get(
                "x-request-id", "unknown"
            )
            LOGGER.warning(
                "Hermes stream request failed: status=%s request_id=%s",
                upstream_response.status_code,
                upstream_request_id,
            )
            await upstream_response.aclose()
            raise HTTPException(status_code=502, detail="问答服务暂时不可用。")

        return StreamingResponse(
            stream_hermes_response(upstream_response),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "X-Accel-Buffering": "no",
            },
        )

    @application.get("/", include_in_schema=False)
    @application.get("/home.html", include_in_schema=False)
    async def home() -> FileResponse:
        return FileResponse(
            HOME_PAGE_DIR / "home.html", headers={"Cache-Control": "no-cache"}
        )

    @application.get("/mobile.html", include_in_schema=False)
    async def mobile() -> FileResponse:
        return FileResponse(
            HOME_PAGE_DIR / "mobile.html", headers={"Cache-Control": "no-cache"}
        )

    @application.get("/excel.html", include_in_schema=False)
    async def excel() -> FileResponse:
        return FileResponse(
            PUBLIC_DIR / "excel.html", headers={"Cache-Control": "no-cache"}
        )

    @application.get("/chat", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(
            PUBLIC_DIR / "index.html", headers={"Cache-Control": "no-cache"}
        )

    @application.get("/chat/", include_in_schema=False)
    async def chat_redirect(request: Request) -> RedirectResponse:
        return RedirectResponse(request.url.replace(path="/chat"), status_code=307)

    application.mount("/static", StaticFiles(directory=PUBLIC_DIR), name="static")
    return application


app = create_app()

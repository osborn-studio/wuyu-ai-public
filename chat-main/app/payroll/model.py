import asyncio
import json
import logging
import os

import httpx
from fastapi import HTTPException

from .prompts import CALCULATION_PROMPT


CALCULATION_TOOL = "calculate_hk_payroll"
LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


def can_send_review(url):
    endpoint = httpx.URL(url)
    return endpoint.scheme == "https" or endpoint.host in LOOPBACK_HOSTS or (
        endpoint.scheme == "http" and os.getenv("PAYROLL_MODEL_ALLOW_HTTP") == "1")


async def call_model(payload):
    url, key, model = calculation_config()
    payload = {**payload, "model": model}
    if model.startswith("deepseek"):
        payload["thinking"] = {"type": "disabled"}
    for attempt in range(3):
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(60, connect=10), trust_env=False) as client:
                response = await client.post(url, headers={"Authorization": f"Bearer {key}"}, json=payload)
                response.raise_for_status()
                return response.json()
        except httpx.HTTPError as exc:
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
            logging.getLogger(__name__).warning("Payroll API attempt=%s status=%s error=%s", attempt+1, status, type(exc).__name__)
            retryable = status in {408, 429, 500, 502, 503, 504} or status is None
            if retryable and attempt < 2:
                await asyncio.sleep(attempt + 1)
                continue
            if status in {401, 403}:
                detail = "算薪 API 鉴权失败，请管理员检查 API 密钥或模型权限。"
            elif status == 429:
                detail = "算薪 API 当前限流或额度不足，已重试，请稍后再试。"
            elif isinstance(exc, httpx.TimeoutException):
                raise HTTPException(504, "算薪 API 响应超时，已重试，请稍后再试。") from exc
            else:
                detail = "算薪 API 暂时不可用，已重试。请稍后再试或联系管理员检查网关连接。"
            raise HTTPException(502, detail) from exc
        except ValueError as exc:
            raise HTTPException(502, "算薪 API 返回了无法解析的数据，请稍后重试。") from exc


def calculation_config():
    url, key, model = (os.getenv(name, "").strip() for name in
                       ("PAYROLL_MODEL_BASE_URL", "PAYROLL_MODEL_API_KEY", "PAYROLL_MODEL"))
    if not all((url, key, model)):
        raise HTTPException(503, "薪酬计算服务尚未配置，请联系系统管理员。")
    try:
        endpoint = httpx.URL(url)
    except httpx.InvalidURL as exc:
        raise HTTPException(503, "薪酬计算服务地址无效，请联系系统管理员。") from exc
    if not endpoint.host or endpoint.userinfo or endpoint.query or endpoint.fragment or endpoint.scheme not in {"http", "https"}:
        raise HTTPException(503, "薪酬计算服务地址无效，请联系系统管理员。")
    allow_http = endpoint.host in LOOPBACK_HOSTS or os.getenv("PAYROLL_MODEL_ALLOW_HTTP") == "1"
    if endpoint.scheme == "http" and not allow_http:
        raise HTTPException(503, "薪酬计算服务需要配置 HTTPS 地址，请联系系统管理员。")
    return url.rstrip("/") + "/chat/completions", key, model


async def request_calculation(period):
    url, key, model = calculation_config()
    tool = {"name": CALCULATION_TOOL, "description": "按本期已确认的规则及模板计算香港员工薪酬、强积金和工资成本。",
            "parameters": {"type": "object", "properties": {"period": {"type": "string", "enum": [period]}},
                           "required": ["period"], "additionalProperties": False}}
    payload = {
        "model": model,
        "messages": [{"role": "system", "content": CALCULATION_PROMPT},
                     {"role": "user", "content": json.dumps({"period": period})}],
        "tools": [{"type": "function", "function": tool}],
        "tool_choice": {"type": "function", "function": {"name": CALCULATION_TOOL}},
        "max_tokens": 500,
    }
    if model.startswith("deepseek"):
        payload["thinking"] = {"type": "disabled"}
    try:
        response = await call_model(payload)
        calls = response["choices"][0]["message"]["tool_calls"]
        call, = calls
        instruction = call["function"]
        if call["type"] != "function" or instruction["name"] != CALCULATION_TOOL:
            raise ValueError("unexpected tool")
        if json.loads(instruction["arguments"]) != {"period": period}:
            raise ValueError("unexpected tool arguments")
    except httpx.TimeoutException as exc:
        raise HTTPException(504, "薪酬计算服务响应超时，请稍后重试。") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, "暂时无法连接薪酬计算服务。请稍后重试，若问题持续，请联系系统管理员。") from exc
    except (ValueError, IndexError, KeyError, TypeError) as exc:
        raise HTTPException(502, "薪酬计算服务未返回有效算薪指令，请联系系统管理员。") from exc
    return model

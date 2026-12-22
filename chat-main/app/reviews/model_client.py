"""Dedicated star-model transport; credentials are read from a private JSON path."""
from __future__ import annotations
from collections import Counter
from email.utils import parsedate_to_datetime
import json
import math
import os
from pathlib import Path
import threading
import time
from urllib.parse import urlsplit
import httpx
from .retry_policy import retry_delay

PROMPT_VERSION = '2026.10.31.stars.transport.1'


class ModelAnalysisError(ValueError):
    pass


class ModelAPIError(ModelAnalysisError):
    """Transport or provider failure; schema correction must not retry it again."""


def load_config():
    path = Path(os.environ.get('REVIEW_LLM_CONFIG', '/app/data/config/reviews_llm.json'))
    try:
        config = json.loads(path.read_text(encoding='utf-8'))
        url = urlsplit(config['base_url'])
        if url.scheme not in {'http', 'https'} or not url.netloc or url.username or url.password or url.query:
            raise ValueError()
        if not str(config.get('api_key', '')).strip() or not str(config.get('model', '')).strip():
            raise ValueError()
        config['base_url'] = config['base_url'].rstrip('/')
        for key, default, low, high in [('timeout_seconds', 180, 10, 300)]:
            config[key] = max(low, min(high, int(config.get(key, default))))
        return config
    except (OSError, ValueError, TypeError, KeyError):
        raise ModelAnalysisError('点评大模型API未配置或配置无效，请联系管理员。') from None


def save_json(path, value):
    path = Path(path)
    temporary = path.with_suffix(f'.{os.getpid()}.{threading.get_ident()}.tmp')
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
        for attempt in range(8):
            try:
                temporary.replace(path)
                break
            except PermissionError:
                # Windows readers briefly hold the destination without delete
                # sharing. Keep the previous JSON intact while retrying replace.
                if attempt == 7:
                    raise
                time.sleep(min(0.02 * 2 ** attempt, 0.25))
    finally:
        temporary.unlink(missing_ok=True)


def retry_status(usage):
    if usage.get('model_retry_reason') == 'upstream_unavailable':
        return '模型通道暂不可用，等待恢复后自动重试'
    return '接口限流，等待后自动继续'


class ModelClient:
    def __init__(self, config=None, *, transport=None):
        self.config = config if config is not None else load_config()
        self.http = httpx.Client(timeout=self.config.get('timeout_seconds', 180), transport=transport,
                                 follow_redirects=False)
        self.lock = threading.Lock()
        self.calls = 0
        self.tokens = Counter()
        self.waiting = {}
        self.on_wait = None
        self.on_progress = None
        self.received_characters = 0

    def close(self):
        self.http.close()

    def metrics(self):
        with self.lock:
            waiting = min(self.waiting.values(), key=lambda w: w['model_retry_at']) if self.waiting else {}
            return {'model': self.config['model'], 'model_used': self.calls > 0,
                    'model_api_calls': self.calls, 'model_cost': None,
                    'model_usage': dict(self.tokens), 'model_prompt_version': PROMPT_VERSION,
                    'model_retry_at': waiting.get('model_retry_at'),
                    'model_retry_attempt': waiting.get('model_retry_attempt'),
                    'model_retry_reason': waiting.get('model_retry_reason'),
                    'model_retry_status': waiting.get('model_retry_status'),
                    'model_received_characters': self.received_characters}

    def post(self, body, stream):
        url = self.config['base_url'] + '/chat/completions'
        headers = {'Authorization': 'Bearer ' + self.config['api_key']}
        if not stream:
            return self.http.post(url, json=body, headers=headers)
        body = {**body, 'stream': True, 'stream_options': {'include_usage': True}}
        with self.http.stream('POST', url, json=body, headers=headers) as response:
            if response.status_code != 200 or 'text/event-stream' not in response.headers.get('content-type', ''):
                response.read()
                return response
            content, usage, finish = [], {}, None
            last_update = time.monotonic()
            with self.lock:
                self.received_characters = 0
            for line in response.iter_lines():
                if not line.startswith('data:'):
                    continue
                value = line[5:].strip()
                if value == '[DONE]':
                    break
                try:
                    event = json.loads(value)
                    if event.get('error'):
                        raise ModelAPIError('点评模型整表返回中断，请稍后继续任务。')
                    if isinstance(event.get('usage'), dict):
                        usage = event['usage']
                    for choice in event.get('choices', []):
                        if choice.get('index', 0) != 0:
                            continue
                        text = choice.get('delta', {}).get('content') or ''
                        if not isinstance(text, str):
                            raise ValueError()
                        content.append(text)
                        with self.lock:
                            self.received_characters += len(text)
                        if self.received_characters > 8_000_000:
                            raise ModelAnalysisError('整表返回内容超过允许大小，任务未生成。')
                        if choice.get('finish_reason'):
                            finish = choice['finish_reason']
                    if self.on_progress and time.monotonic() - last_update >= 2:
                        self.on_progress()
                        last_update = time.monotonic()
                except (ValueError, TypeError, AttributeError) as error:
                    if isinstance(error, ModelAnalysisError):
                        raise
                    raise ModelAnalysisError('点评模型整表返回流格式无效，请重试。') from None
            if self.on_progress:
                self.on_progress()
            return httpx.Response(200, json={'choices': [{'finish_reason': finish,
                'message': {'content': ''.join(content)}}], 'usage': usage})

    def rate_limit_wait(self, response, attempt, budget=900, *, upstream=False):
        delay = (5, 15, 30, 60, 120)[min(attempt, 4)] if upstream else min(300, 30 * 2 ** attempt)
        retry_after = response.headers.get('Retry-After')
        if retry_after:
            try:
                delay = max(1, float(retry_after))
            except ValueError:
                try:
                    delay = max(1, parsedate_to_datetime(retry_after).timestamp() - time.time())
                except (ValueError, TypeError, OverflowError):
                    pass
        if not upstream:
            delay = retry_delay(attempt, delay)
        # Keep the existing total request retry budget as well as the per-wait cap.
        if not math.isfinite(delay) or delay > budget:
            return False
        ident = threading.get_ident()
        with self.lock:
            self.waiting[ident] = {'model_retry_at': time.time() + delay, 'model_retry_attempt': attempt + 1,
                                 'model_retry_reason': 'upstream_unavailable' if upstream else 'rate_limit',
                                 'model_retry_status': response.status_code}
        try:
            if self.on_wait:
                self.on_wait()
            time.sleep(delay)
        finally:
            with self.lock:
                self.waiting.pop(ident, None)
            if self.on_wait:
                self.on_wait()
        return delay

    def dump_raw_response(self, directory, label, content, *, finish_reason=None, extra=None):
        if directory is None:
            return None
        try:
            directory = Path(directory)
            directory.mkdir(parents=True, exist_ok=True)
            payload = {'label': label, 'finish_reason': finish_reason, 'character_count': len(content or ''),
                       'content': content or '', **(extra or {})}
            path = directory / f'raw-model-response-{label}.json'
            save_json(path, payload)
            return path
        except OSError:
            return None

    @staticmethod
    def repair_json_object(content):
        if not isinstance(content, str):
            return None
        text = content.strip()
        if text.startswith('```'):
            text = text.split('\n', 1)[1].rsplit('```', 1)[0].strip()
        try:
            value = json.loads(text)
            return value if isinstance(value, dict) else None
        except json.JSONDecodeError:
            pass
        # Truncated JSON often still has a usable prefix; trim to last complete top-level close.
        start = text.find('{')
        if start < 0:
            return None
        candidate = text[start:]
        for end in range(len(candidate), 0, -1):
            if candidate[end - 1] not in '}]"':
                continue
            try:
                value = json.loads(candidate[:end])
            except json.JSONDecodeError:
                continue
            return value if isinstance(value, dict) else None
        return None

    def request(self, system, payload, *, max_completion_tokens=16000, stream=False, dump_directory=None):
        body = {'model': self.config['model'],
                'messages': [{'role': 'system', 'content': system},
                             {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)}],
                'response_format': {'type': 'json_object'}, 'max_completion_tokens': max_completion_tokens}
        rate_waited = upstream_waited = 0
        length_retries = 0
        for attempt in range(8):
            with self.lock:
                self.calls += 1
            try:
                response = self.post(body, stream)
            except httpx.HTTPError:
                if attempt < 2:
                    time.sleep(attempt + 1)
                    continue
                raise ModelAPIError('点评模型API连接失败或超时，任务未生成，请稍后重试。') from None
            error_code = None
            if response.status_code != 200:
                try:
                    error_body = response.json()
                    error = error_body.get('error') if isinstance(error_body, dict) else None
                    code = error.get('code') if isinstance(error, dict) else None
                    error_code = code if isinstance(code, str) else None
                except ValueError:
                    pass
            session_unavailable = (response.status_code == 409
                                   and error_code == 'provider_resource_reauthorization_required')
            # A subsequent request may select another provider account. Keep retries
            # bounded, retain the selected model, and never expose upstream messages.
            if response.status_code == 429 and attempt < 5:
                delay = self.rate_limit_wait(response, attempt, 900 - rate_waited)
                if delay is not False:
                    rate_waited += delay
                    continue
            if response.status_code in {500, 502, 503, 504} and attempt < 5:
                delay = self.rate_limit_wait(response, attempt, 300 - upstream_waited, upstream=True)
                if delay is not False:
                    upstream_waited += delay
                    continue
            if session_unavailable and attempt < 2:
                time.sleep(attempt + 1)
                continue
            if session_unavailable:
                raise ModelAPIError('点评模型上游账号会话已失效（HTTP 409），重试后仍不可用。'
                                         '请联系API服务方重新授权上游账号后，再重新提交星级评价。')
            if response.status_code == 503:
                raise ModelAPIError('点评模型通道暂无可用的上游服务（HTTP 503），重试后仍不可用。'
                                         '本次未生成新结果，已发布的历史仍保留。请稍后重新提交原始点评；持续不可用时请联系API服务方检查模型路由和账号状态。')
            if response.status_code in {500, 502, 504}:
                raise ModelAPIError(f'点评模型上游服务暂不可用（HTTP {response.status_code}），重试后仍未恢复。'
                                    '本次未生成新结果，已发布的历史仍保留。请稍后重新提交原始点评；持续不可用时请联系API服务方检查模型通道。')
            if response.status_code in {401, 403}:
                raise ModelAPIError(f'点评模型API密钥或访问权限验证失败（HTTP {response.status_code}），'
                                         '请联系管理员核对API配置。')
            if response.status_code == 429:
                raise ModelAPIError('点评模型API请求受到限流（HTTP 429），重试后仍未恢复。'
                                         '本次未生成新结果，已发布的历史仍保留。请稍后重新提交原始点评；若持续出现，请联系API服务方核对额度。')
            if response.status_code != 200:
                raise ModelAPIError(f'点评模型API返回HTTP {response.status_code}，任务已停止。')
            finish_reason = None
            content = ''
            try:
                result = response.json()
                usage = result.get('usage') or {}
                with self.lock:
                    for key in ['prompt_tokens', 'completion_tokens', 'total_tokens']:
                        if isinstance(usage.get(key), int):
                            self.tokens[key] += usage[key]
                choice = result['choices'][0]
                finish_reason = choice.get('finish_reason')
                content = (choice.get('message') or {}).get('content') or ''
                if not isinstance(content, str):
                    content = ''
                content = content.strip()
                decoded = self.repair_json_object(content)
                if finish_reason == 'stop' and decoded is not None:
                    return decoded
                if finish_reason == 'length' and length_retries < 2:
                    self.dump_raw_response(dump_directory, f'length-retry-{length_retries}', content,
                                           finish_reason=finish_reason)
                    length_retries += 1
                    body = {**body, 'max_completion_tokens': min(128000, int(body['max_completion_tokens'] * 1.5) + 4096)}
                    continue
                if decoded is not None and finish_reason in {None, 'stop'}:
                    return decoded
                self.dump_raw_response(dump_directory, 'invalid-json', content, finish_reason=finish_reason)
                raise ValueError(finish_reason or 'invalid_json')
            except (ValueError, KeyError, IndexError, TypeError, AttributeError):
                self.dump_raw_response(dump_directory, 'parse-failure', content, finish_reason=finish_reason)
                raise ModelAnalysisError('点评模型返回内容不完整或不是有效JSON，任务已停止。') from None


def public_config():
    try:
        config = load_config()
        return {'api_configured': True, 'model': config['model'], 'api_base': config['base_url'],
                'analysis_mode': 'whole_table_stars'}
    except ModelAnalysisError:
        return {'api_configured': False, 'model': None, 'api_base': None}


def input_tokens(system, payload):
    import tiktoken
    text = system + '\n' + json.dumps(payload, ensure_ascii=False)
    return len(tiktoken.get_encoding('o200k_base').encode(text, disallowed_special=())) + 256

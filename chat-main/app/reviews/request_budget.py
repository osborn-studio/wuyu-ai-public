"""Offline review request metering and ordered, lossless packing."""
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import tempfile


ENCODING = 'o200k_base'
# Bump for incompatible changes to packing, measurements or request size limits.
POLICY_VERSION = 1
ENCODING_CACHE_KEY = 'fb374d419588a4632f3f557e76b4b70aebbca790'
ENCODING_SHA256 = '446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d'


class BudgetError(ValueError):
    pass


def encode_body(body):
    return json.dumps(body, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')


def offline_encoding():
    cache = os.environ.get('TIKTOKEN_CACHE_DIR', os.environ.get(
        'DATA_GYM_CACHE_DIR', str(Path(tempfile.gettempdir()) / 'data-gym-cache')))
    if not cache:
        raise BudgetError('点评预算模式需要本地 o200k_base 编码缓存。')
    return _load_encoding(cache)


@lru_cache(maxsize=2)
def _load_encoding(cache):
    try:
        import tiktoken
        content = (Path(cache) / ENCODING_CACHE_KEY).read_bytes()
        if hashlib.sha256(content).hexdigest() == ENCODING_SHA256:
            return tiktoken.get_encoding(ENCODING)
    except (ImportError, OSError, ValueError):
        pass
    raise BudgetError('点评预算模式需要已校验的本地 o200k_base 编码缓存，不会自动下载。')


@dataclass(frozen=True)
class RequestBudget:
    count_tokens: object
    max_rows: int = 128
    max_bytes: int = 102_400
    max_tokens: int = 36_000

    def __post_init__(self):
        if any(type(value) is not int or value < 1 for value in
               (self.max_rows, self.max_bytes, self.max_tokens)):
            raise ValueError('点评预算上限必须为正整数。')

    def measure(self, encoded, count):
        return (count, len(encoded), self.count_tokens(encoded.decode('utf-8')))

    def fits(self, measurement):
        return all(value <= limit for value, limit in zip(
            measurement, (self.max_rows, self.max_bytes, self.max_tokens)))

    def require(self, measurement, label):
        if not self.fits(measurement):
            count, size, tokens = measurement
            raise BudgetError(f'{label}超出点评请求预算（条数 {count}/{self.max_rows}、'
                              f'字节 {size}/{self.max_bytes}、估算 token {tokens}/{self.max_tokens}）。')


@dataclass(frozen=True)
class Batch:
    start: int
    stop: int
    request_sha256: str
    measurement: tuple


def plan_batches(rows, build, budget, identify):
    """Build the entire plan before any send. An overflowing row is tried again whole."""
    ids = [str(identify(row)) for row in rows]
    if len(set(ids)) != len(ids) or any(not value.strip() for value in ids):
        raise BudgetError('点评预算计划包含空白或重复的来源 ID。')
    plan, start, previous = [], 0, None
    for index, row in enumerate(rows):
        if index - start == budget.max_rows:
            plan.append(previous)
            start = index
        candidate = batch_entry(rows, start, index+1, build, budget)
        if not budget.fits(candidate.measurement) and index > start:
            plan.append(previous)
            start = index
            candidate = batch_entry(rows, start, index+1, build, budget)
        budget.require(candidate.measurement, f'来源 {identify(row)}（序号 {index+1}）的单条完整请求')
        previous = candidate
    if previous is not None:
        plan.append(previous)
    validate_plan(rows, plan, build, budget)
    return plan


def batch_entry(rows, start, stop, build, budget):
    encoded = build(rows[start:stop])
    return Batch(start, stop, hashlib.sha256(encoded).hexdigest(),
                 budget.measure(encoded, stop-start))


def validate_plan(rows, plan, build, budget):
    """Check contiguous coverage and freshly reconstruct each complete request."""
    cursor = 0
    for entry in plan:
        if entry.start != cursor or not cursor < entry.stop <= len(rows):
            raise BudgetError('点评预算计划有遗漏、重复或顺序变化。')
        if entry != batch_entry(rows, cursor, entry.stop, build, budget):
            raise BudgetError('点评预算计划的请求内容或计量已变化。')
        budget.require(entry.measurement, f'来源序号 {cursor+1} 至 {entry.stop} 的请求')
        cursor = entry.stop
    if cursor != len(rows):
        raise BudgetError('点评预算计划未覆盖全部来源。')

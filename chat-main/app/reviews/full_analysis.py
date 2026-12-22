"""Versioned review analysis; local files and bounded worker processes."""
from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
import re
import secrets
import signal
import shutil
import subprocess
import sys
import threading
import time
import tempfile
from datetime import datetime, timezone

import openpyxl
from fastapi import APIRouter, BackgroundTasks, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

from .workbook import ReviewInputError, valid_month, validate_archive
from .report_layout import ORDER, RENAMES, summary_role
from .model_client import save_json
from .retry_policy import retry_delay
from .review_sources import archived_sources, file_hash, import_sources, stage_uploads

ENGINE = Path(__file__).parent / 'analysis_engine'
ASSETS = Path(__file__).parent / 'assets/full-analysis'
SHEETS = list(ORDER)
VERSION = '2026.11.19.5'
ACTIVE_STATUSES = {'queued', 'running', 'retry_wait', 'cancelling'}
MAX_AUTOMATIC_RETRIES = 8
LOGGER = logging.getLogger(__name__)
BASELINE_SHA256 = 'e5d831a1c89fb1193d3bf1db7a4d5a04a5fb67a2bf5f80d8f6b969ef23c2c607'


def utcnow():
    return datetime.now(timezone.utc).isoformat()


def begin_execution(state, now):
    history = state.setdefault('execution_attempts', [])
    if history and 'ended_at_epoch' not in history[-1]:
        # A killed process has no measured end. Close at the last persisted
        # observation and attribute the unobserved interval to the gap.
        previous = history[-1]
        previous.update(ended_at_epoch=previous['observed_at_epoch'], outcome='interrupted',
                        active_seconds=previous.get('observed_active_seconds', 0))
    previous_end = history[-1]['ended_at_epoch'] if history else now
    state.setdefault('first_started_at_epoch', now)
    state.setdefault('first_started_at', datetime.fromtimestamp(now, timezone.utc).isoformat())
    attempt = {'started_at_epoch': now, 'observed_at_epoch': now,
               'wait_before_seconds': round(max(0, now-previous_end), 3), 'stages': [],
               'reason': ('automatic_retry' if state.get('auto_retry_count') else
                          'manual_resume' if state.get('resume_count') else
                          'restart' if history else 'initial')}
    history.append(attempt)
    return attempt


def finish_execution(state, attempt, now, active_seconds, outcome):
    attempt.update(ended_at_epoch=now, active_seconds=round(active_seconds, 3), outcome=outcome)
    state.update(duration_seconds=round(max(0, now-state['first_started_at_epoch']), 3),
                 active_duration_seconds=round(sum(row['active_seconds'] for row in state['execution_attempts']), 3),
                 elapsed_between_attempts_seconds=round(sum(row['wait_before_seconds']
                                                            for row in state['execution_attempts']), 3))


def limited_sheet_name(config=None):
    brand = (config or {}).get('brand', '示例甲店')
    return ('甲店' if brand == '示例甲店' else brand) + '期间限定'


def sheets_for(config=None):
    brand = (config or {}).get('brand', '示例甲店')
    limited_name = limited_sheet_name(config)
    names=[n for n in SHEETS if n not in ('甲店期间限定','甲店期间限定总计')]
    before=names.index('乙店评价分析') if brand=='示例甲店' else len(names)
    return names[:before]+[limited_name,limited_name+'总计']+names[before:]


class AnalysisService:
    def __init__(self, storage, *, star_storage=None, recover=True):
        self.storage = Path(storage).resolve()
        self.star_storage = Path(star_storage).resolve() if star_storage is not None else None
        self.storage.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.executing = set()
        self.processes = {}
        self.stopping = threading.Event()
        self.scheduler = None
        for path in self.storage.glob('*/job.json') if recover else []:
            state = json.loads(path.read_text(encoding='utf-8'))
            if (path.parent / 'cancel-request.json').exists():
                state.update(status='cancelled', stage='任务已结束', stopped_by_user=True,
                             retryable=False, next_retry_at=None, model_retry_at=None)
                self._save(path.parent, state)
                continue
            if state['status'] in {'queued', 'running'}:
                state.update(status='retry_wait', stage='服务重启，后台将从已保存进度自动继续',
                             error=None, next_retry_at=time.time(), model_retry_at=None)
                self._save(path.parent, state)
            elif (state['status'] == 'failed' and state.get('retryable') and
                  state.get('auto_retry_count', 0) < min(MAX_AUTOMATIC_RETRIES, state.get('retry_limit', MAX_AUTOMATIC_RETRIES))):
                attempts = state.get('auto_retry_count', 0)
                delay = retry_delay(attempts, state.get('retry_after'))
                state.update(status='retry_wait', stage='服务重启，后台将自动继续',
                             auto_retry_count=attempts + 1, next_retry_at=time.time() + delay,
                             model_retry_at=None, finished_at=None)
                self._save(path.parent, state)
        # Recover the child link even if the process stopped between the two saves.
        for path in self.storage.glob('*/job.json') if recover else []:
            child = json.loads(path.read_text(encoding='utf-8'))
            if child.get('draft_id') and child['status'] != 'cancelled':
                parent = self.directory(child['draft_id'])
                draft = json.loads((parent / 'job.json').read_text(encoding='utf-8'))
                draft.update(status='confirmed', analysis_id=child['id'], stage='关键词已确认，后台生成文件')
                self._save(parent, draft)

    def start(self):
        """The application lifespan owns this single-process durable queue."""
        if self.scheduler and self.scheduler.is_alive():
            return
        self.stopping.clear()
        def schedule():
            while not self.stopping.is_set():
                try:
                    self.process_pending()
                except Exception:
                    LOGGER.exception('Review analysis queue could not advance')
                self.stopping.wait(1)
        self.scheduler = threading.Thread(target=schedule, name='review-analysis-queue', daemon=True)
        self.scheduler.start()

    def stop(self):
        self.stopping.set()
        if self.scheduler:
            self.scheduler.join(timeout=2)

    def process_pending(self):
        """Advance without HTTP polling; also provides a deterministic test seam."""
        with self.lock:
            if self.executing:
                return
            pending = [json.loads(p.read_text(encoding='utf-8')) for p in self.storage.glob('*/job.json')]
            tokens = [s['id'] for s in pending if s['status'] == 'queued' or
                      (s['status'] == 'retry_wait' and s.get('next_retry_at', 0) <= time.time())]
        for token in tokens:
            if self.stopping.is_set():
                break
            self.execute(token)

    def execute(self, token):
        """Claim once, run a stage, persist any bounded automatic continuation."""
        with self.lock:
            state = self.job(token)
            if self.executing or state['status'] not in {'queued', 'retry_wait'}:
                return
            if state['status'] == 'retry_wait' and state.get('next_retry_at', 0) > time.time():
                return
            self.executing.add(token)
        try:
            try:
                (self.run_suggest if state.get('kind') == 'keywords' else self.run)(token)
            except Exception as error:
                # Even unexpected worker bookkeeping failures must leave an
                # actionable state, rather than a job stuck as running forever.
                with self.lock:
                    state = self.job(token)
                    state.update(self.failure(error))
                    self._save(self.directory(token), state)
            with self.lock:
                state = self.job(token)
                if state['status'] == 'failed' and state.get('retryable'):
                    attempts = state.get('auto_retry_count', 0)
                    if attempts < min(MAX_AUTOMATIC_RETRIES, state.get('retry_limit', MAX_AUTOMATIC_RETRIES)):
                        delay = retry_delay(attempts, state.get('retry_after'))
                        state.update(status='retry_wait', stage='已保存进度，后台将自动继续',
                                     auto_retry_count=attempts + 1, next_retry_at=time.time() + delay,
                                     finished_at=None, model_retry_at=None)
                    else:
                        prefix = ('模型结果校验未通过，自动恢复次数已用尽，已保存进度，请联系管理员。'
                                  if state.get('failure_kind') == 'model_output' else
                                  '模型接口持续不可用，自动恢复次数已用尽，已保存进度，请联系管理员。'
                                  if state.get('failure_kind') == 'provider' else
                                  '任务处理失败，自动恢复次数已用尽，已保存进度，请联系管理员。')
                        state['error'] = prefix + (state.get('error') or '')
                    self._save(self.directory(token), state)
        finally:
            with self.lock:
                self.executing.discard(token)
                if (self.directory(token) / 'cancel-request.json').exists():
                    self._finish_cancel(token)

    @staticmethod
    def failure(error):
        return {'status': 'failed', 'error': str(error),
                'failure_kind': getattr(error, 'failure_kind', 'internal'),
                'retryable': bool(getattr(error, 'retryable', False)),
                'retry_limit': getattr(error, 'retry_limit', MAX_AUTOMATIC_RETRIES),
                'retry_after': getattr(error, 'retry_after', None)}

    def _save(self, directory, state):
        with self.lock:
            if (directory / 'cancel-request.json').exists():
                current = json.loads((directory / 'job.json').read_text(encoding='utf-8'))
                state.update(status='cancelled' if state.get('status') == 'cancelled' or current['status'] == 'cancelled' else 'cancelling',
                             stage='任务已结束' if state.get('status') == 'cancelled' or current['status'] == 'cancelled' else '正在结束后台任务',
                             stopped_by_user=True, retryable=False, retry_limit=0,
                             next_retry_at=None, model_retry_at=None, failure_kind='user_cancelled')
            save_json(directory / 'job.json', state)

    def _finish_cancel(self, token):
        """Called only after the task's process group has been reaped."""
        directory = self.directory(token)
        state = json.loads((directory / 'job.json').read_text(encoding='utf-8'))
        state.update(status='cancelled', stage='任务已结束', error=None, finished_at=utcnow())
        self._save(directory, state)
        parent = state.get('draft_id')
        if parent and (self.directory(parent) / 'cancel-request.json').exists():
            self._finish_cancel(parent)

    @staticmethod
    def _terminate(process):
        if os.name == 'nt':
            if process.poll() is None:
                subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
        else:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                return
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            if os.name == 'nt':
                process.kill()
            else:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            process.wait(timeout=3)
        finally:
            if os.name != 'nt':
                # A child may outlive its parent or ignore TERM. End the entire
                # owned group before announcing that the task has stopped.
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

    def _run_command(self, token, command, *, stdout, timeout, cwd=None, env=None):
        directory = self.directory(token)
        with self.lock:
            if (directory / 'cancel-request.json').exists():
                raise ReviewInputError('任务已结束。')
            options = ({'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == 'nt'
                       else {'start_new_session': True})
            process = subprocess.Popen(command, cwd=cwd, env=env, stdout=stdout,
                                       stderr=subprocess.STDOUT, **options)
            self.processes[token] = process
        try:
            code = process.wait(timeout=timeout)
            if (directory / 'cancel-request.json').exists():
                raise ReviewInputError('任务已结束。')
            return subprocess.CompletedProcess(command, code)
        finally:
            if process.poll() is None:
                self._terminate(process)
            with self.lock:
                if self.processes.get(token) is process:
                    self.processes.pop(token, None)

    def cancel(self, token):
        with self.lock:
            requested = self.job(token)
            target = requested.get('analysis_id') or token
            state = self.job(target)
            if state['status'] == 'succeeded':
                return state
            first_stop = not (self.directory(target) / 'cancel-request.json').exists()
            targets = {target, token}
            if state.get('draft_id'):
                targets.add(state['draft_id'])
            for ident in targets:
                directory = self.directory(ident)
                marker = directory / 'cancel-request.json'
                if not marker.exists():
                    marker.write_text(json.dumps({'requested_at': utcnow()}), encoding='utf-8')
                saved = self.job(ident)
                saved.update(status='cancelling', error=None)
                self._save(directory, saved)
            process = self.processes.get(target)
        if process is not None and first_stop:
            self._terminate(process)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            with self.lock:
                if target not in self.executing:
                    for ident in targets:
                        self._finish_cancel(ident)
                    return self.job(target)
            time.sleep(.05)
        return self.job(target)

    def directory(self, token):
        if not re.fullmatch(r'[a-f0-9]{32}', token):
            raise KeyError(token)
        directory = self.storage / token
        if not (directory / 'job.json').exists():
            raise KeyError(token)
        return directory

    @staticmethod
    def _model_progress(directory):
        try:
            progress = json.loads((directory / 'model-progress.json').read_text(encoding='utf-8'))
            fields = {'stage', 'processed', 'total', 'analysis_phase', 'grouping_brand',
                      'grouping_completed', 'grouping_total', 'phase_started_at',
                      'phase_elapsed_seconds', 'phase_received_characters', 'model',
                      'whole_table_chunks', 'whole_table_chunk_size', 'keyword_batch_size'}
            return {k: v for k, v in progress.items() if k in fields or k.startswith('model_')}
        except (OSError, ValueError, AttributeError):
            return {}

    def job(self, token):
        with self.lock:
            directory = self.directory(token)
            state = json.loads((directory / 'job.json').read_text(encoding='utf-8'))
            from .llm_analysis import public_config
            if 'analysis_mode' not in state:
                state['analysis_mode'] = public_config().get('analysis_mode', 'batched_reviews')
            if (state['status'] in {'queued', 'running', 'failed', 'retry_wait'}
                    and state.get('analysis_phase') != 'report_generation'
                    and (state['status'] != 'running' or state.get('stage') == '大模型分析评价语料'
                         or state.get('analysis_phase') in {'review_analysis', 'topic_grouping', 'summary'})):
                progress = self._model_progress(directory)
                if state['status'] in {'queued', 'retry_wait'}:
                    progress.pop('stage', None)
                if state.get('review_model') and progress.get('model') != state['review_model']:
                    progress = {}
                state.update(progress)
                if state['status'] == 'running' and state.get('analysis_phase') == 'topic_grouping':
                    phase_start = state.get('phase_started_at')
                    if isinstance(phase_start, (int, float)) and 0 < phase_start <= time.time():
                        state['phase_elapsed_seconds'] = round(time.time()-phase_start)
                if state['status'] != 'running':
                    state.update(model_inflight_requests=0, model_oldest_request_seconds=0,
                                 model_retry_at=None)
            state['resumable'] = bool(state['status'] == 'failed' and state.get('failure_kind') != 'source_review'
                                      and (state.get('originals') or (directory / 'input.xlsx').exists())
                                      and (state.get('product') if state.get('kind') == 'keywords'
                                           else state.get('limited_config')))
            state['checkpoint_available'] = False
            whole = state['analysis_mode'] == 'whole_table_summary'
            pattern = ('keyword-batches/*.json' if state.get('kind') == 'keywords' else
                       'whole-table-result*.json' if whole else 'model-batches/*.json')
            for path in directory.glob(pattern):
                try:
                    checkpoint = json.loads(path.read_text(encoding='utf-8'))
                    if (isinstance(checkpoint, dict) and isinstance(checkpoint.get('fingerprint'), str)
                            and isinstance(checkpoint.get('result'), dict)
                            and (state.get('kind') == 'keywords'
                                 or not whole
                                 or checkpoint.get('analysis_mode') == 'whole_table_summary' or checkpoint.get('chunk_label'))):
                        state['checkpoint_available'] = True
                        break
                except (OSError, ValueError):
                    continue
            return state

    def resume(self, token):
        with self.lock:
            state = self.job(token)
            if not state['resumable']:
                raise ReviewInputError('该任务正在执行、已完成或缺少原始文件，无法继续。')
            if any(json.loads(p.read_text(encoding='utf-8'))['status'] in ACTIVE_STATUSES
                   for p in self.storage.glob('*/job.json')):
                raise ReviewInputError('已有任务正在执行，请完成后再继续。')
            current = self.config()
            if not current['ready']:
                raise ReviewInputError(current['message'])
            if state.get('review_model') and state['review_model'] != current.get('model'):
                raise ReviewInputError('点评任务的 REVIEW_MODEL 与当前配置不同，请恢复原配置或新建任务。')
            from .llm_analysis import public_config
            policy = current if state.get('originals') else public_config()
            if ('review_request_budgeted' in state
                    and state['review_request_budgeted'] != policy.get('budgeted_requests', False)):
                raise ReviewInputError('点评任务的请求预算开关已变化，请恢复原配置或新建任务。')
            directory = self.directory(token)
            if state.get('originals'):
                archived_sources(directory, state)
                if (self.task_version(state) != state['task_version'] or
                        state['runtime_identity'] != self.runtime_identity() or
                        state['execution_policy'] != self.execution_policy(current)):
                    raise ReviewInputError('点评任务版本已变化，请重新提交原件。')
            else:
                expected = state.get('input_sha256')
                if expected and file_hash(directory / 'input.xlsx') != expected:
                    raise ReviewInputError('原始文件已变化，请重新上传，不能沿用此前进度。')
                snapshot = self.star_snapshot(directory / 'input.xlsx', state['month'])
                if snapshot is not None:
                    state['star_snapshot'] = snapshot
            if state.get('kind') == 'keywords':
                stage = '从已保存的限定词批次继续' if state.get('checkpoint_available') else '重新分批提取限定关键词'
            elif state.get('analysis_phase') == 'topic_grouping' and state.get('checkpoint_available'):
                stage = '复用已保存的评价结果，继续未完成的主题归并'
            elif state.get('analysis_mode') == 'whole_table_summary':
                stage = ('继续生成整表汇总文件' if state.get('checkpoint_available') else '重新提交整表分析')
            else:
                stage = '从已保存的批次继续'
            state.update(status='queued', stage=stage, error=None, finished_at=None,
                         model_retry_at=None, resume_count=state.get('resume_count', 0) + 1,
                         auto_retry_count=0, retry_limit=MAX_AUTOMATIC_RETRIES, failure_kind=None)
            self._save(directory, state)
            return self.job(token)

    def manual_candidates(self, token):
        with self.lock:
            state = self.job(token)
            if not state['resumable'] or state.get('kind') != 'keywords':
                raise ReviewInputError('只能为已停止的关键词提取任务手动填写关键词。')
            directory = self.directory(token)
            result = {'draft_id': token, 'product': state['product'], 'month': state['month'],
                      'candidates': [], 'notice': '请手动填写并确认限定产品关键词。'}
            from .analysis_engine import dianping_sentence_analysis as engine
            from .contextual_keywords import scope_for_product
            if state.get('originals'):
                reviews = self.read_import(directory, state).reviews
            else:
                reviews, _, _ = engine.load_reviews(directory / 'input.xlsx', {})
            _, brands = scope_for_product(reviews, state['product'])
            result.update(available_brands=sorted({r['品牌'] for r in reviews}),
                          target_brand=next(iter(brands)) if len(brands) == 1 else None)
            (directory / 'candidates.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
            state.update(status='draft', stage='请手动填写并确认限定关键词', error=None, model_retry_at=None)
            self._save(directory, state)
            return result

    def node(self):
        bundled = Path.home() / '.cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node.exe'
        return os.environ.get('REVIEW_NODE') or (str(bundled) if bundled.exists() else shutil.which('node'))

    def config(self):
        from .llm_analysis import public_config, request_budget
        from importlib.util import find_spec
        api = public_config(versioned=True)
        from .skill_runtime import load_skill
        try:
            _, skill = load_skill()
        except (OSError, ValueError):
            skill = {'skill_loaded': False}
        dependencies = ENGINE / 'node_modules'
        ready = bool(self.node() and (dependencies / '@oai/artifact-tool').exists() and (dependencies / 'jszip').exists()
                     and hashlib.sha256((ASSETS / 'baseline.xlsx').read_bytes()).hexdigest() == BASELINE_SHA256
                     and api['api_configured'])
        whole = api.get('analysis_mode') == 'whole_table_summary'
        ready = ready and skill['skill_loaded'] and (not whole or find_spec('tiktoken') is not None)
        message = ('上传原始评价，经大模型分析后生成点评总表。' if ready else
                   '点评大模型API、母版或表格运行环境尚未就绪，请联系管理员。')
        if ready and api.get('budgeted_requests'):
            try:
                request_budget.offline_encoding()
            except request_budget.BudgetError as error:
                ready, message = False, str(error)
        return {'version': VERSION, 'sheets': SHEETS, 'ready': ready,
                'baseline': '9月点评数据_评价分析_10月13日会议修订版_品牌拆分.xlsx',
                'engine': ('加载点评skill，分块调用大模型分析全部评价，汇总为固定格式点评总表' if whole else
                           '加载点评skill，大模型归纳主题与情感，原文证据校验，固定格式点评总表'),
                'topic_mode': 'model_generated', **skill,
                'requires_star_first': False, **api,
                'message': message}

    @staticmethod
    def runtime_identity():
        from . import contextual_keywords, llm_analysis, request_budget, review_sources, topic_groups
        from .analysis_engine.platform_filter import PLATFORM_FILTER_VERSION
        from .skill_runtime import load_skill
        # Only input assets and explicit compatibility contracts participate in resume.
        # Output resource hashes are still recorded separately in analysis.json for audit.
        return {
            'baseline.xlsx': file_hash(ASSETS / 'baseline.xlsx'),
            'star-template.xlsx': file_hash(ASSETS.parent / 'star-template.xlsx'),
            'skill': load_skill()[1]['skill_sha256'],
            'tokenizer': request_budget.ENCODING_SHA256,
            'source_parser_version': review_sources.IMPORT_VERSION,
            'platform_filter_version': PLATFORM_FILTER_VERSION,
            'opinion_protocol_version': llm_analysis.COMPACT_OPINIONS_VERSION,
            'keyword_protocol_version': contextual_keywords.VERSION,
            'grouping_protocol_version': topic_groups.VERSION,
            'request_policy_version': request_budget.POLICY_VERSION,
        }

    @staticmethod
    def execution_policy(current):
        return {key: current.get(key) for key in ('model', 'api_base', 'budgeted_requests', 'analysis_mode',
                'analysis_max_workers', 'analysis_batch_size', 'whole_table_chunk_size',
                'keyword_strategy', 'keyword_batch_size')}

    @staticmethod
    def task_version(state):
        inputs = {key: state.get(key) for key in ('originals', 'month', 'runtime_identity', 'execution_policy',
                  'store_roster', 'star_template', 'star_snapshot', 'limited_config', 'sync_time', 'product', 'draft_id')}
        return hashlib.sha256(json.dumps(inputs, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    def read_import(self, directory, state):
        from .llm_analysis import public_config
        if (self.task_version(state) != state['task_version'] or
                self.runtime_identity() != state['runtime_identity'] or
                self.execution_policy(public_config(versioned=True)) != state['execution_policy']):
            raise ReviewInputError('点评规则、模型或分批策略已变化，请重新提交生成任务版本。')
        return import_sources(archived_sources(directory, state), state['month'])

    def reserve_uploads(self, originals, receipts, month='', sync_time='', limited_config=None, *,
                        product=None, draft_id=None):
        if month:
            valid_month(month)
        if product is not None and (not product.strip() or len(product) > 60):
            raise ReviewInputError('请先输入本月限定主题（产品名称），最多 60 字。')
        originals = sorted(originals)
        data = import_sources(originals, month)
        return self.reserve(None, receipts[0]['filename'], data.month, sync_time, limited_config,
                            draft=product is not None, draft_id=draft_id, originals=originals,
                            receipts=receipts, imported=data, product=product)

    def reserve(self, content, filename, month, sync_time='', limited_config=None, draft=False, draft_id=None,
                *, originals=None, receipts=None, imported=None, product=None):
        valid_month(month)
        star_snapshot = (self.star_snapshot(originals[0][1] if originals else content, month)
                         if not originals or len(originals) == 1 else None)
        store_roster = self.current_store_roster()
        template = self.current_star_template()
        if star_snapshot is not None and store_roster is not None:
            fields = ('id', 'name', 'brand', 'region', 'start_month', 'end_month', 'aliases', 'deleted')
            def signature(stores):
                return [{key: store.get(key) for key in fields} for store in sorted(stores, key=lambda s: s['id'])]
            if signature(star_snapshot.get('stores', [])) != signature(store_roster):
                star_snapshot = None
        from .limited import validate_config
        try:
            limited_config = validate_config(limited_config, month) if not draft else None
            if limited_config and not limited_config.get('skip'):
                limited_config['selection_mode'] = 'confirmed_keywords'
        except ValueError as error:
            raise ReviewInputError(str(error)) from None
        if sync_time:
            try:
                datetime.strptime(sync_time, '%Y-%m-%d %H:%M')
            except ValueError:
                raise ReviewInputError('同步时间格式必须为 YYYY-MM-DD HH:MM。') from None
        current = self.config()
        if not current['ready']:
            raise ReviewInputError(current['message'])
        with self.lock:
            existing = [json.loads(p.read_text(encoding='utf-8')) for p in self.storage.glob('*/job.json')]
            identity = {}
            if originals:
                identity = {'originals': [{'file_id': digest, 'sha256': digest, 'month': month}
                                          for digest, _ in originals], 'month': month,
                            'runtime_identity': self.runtime_identity(), 'execution_policy': self.execution_policy(current),
                            'store_roster': store_roster, 'star_template': template, 'star_snapshot': star_snapshot,
                            'limited_config': limited_config, 'sync_time': sync_time, 'product': product,
                            'draft_id': draft_id}
                version = self.task_version(identity)
                for state in existing:
                    if state.get('task_version') == version and state['status'] not in {'cancelled', 'cancelling'}:
                        self.record_uploads(self.directory(state['id']), receipts)
                        return state
            if any(state['status'] in ACTIVE_STATUSES for state in existing):
                raise ReviewInputError('已有完整分析正在执行，请完成后再提交。')
            token = secrets.token_hex(16)
            directory = self.storage / token
            directory.mkdir(mode=0o700)
            if originals:
                try:
                    (directory / 'originals').mkdir()
                    for digest, path in originals:
                        os.link(path, directory / 'originals' / (digest + '.xlsx'))
                    if len(originals) == 1:
                        os.link(originals[0][1], directory / 'input.xlsx')
                    save_json(directory / 'source-ledger.json', imported.ledger)
                    self.record_uploads(directory, receipts)
                except Exception:
                    shutil.rmtree(directory)
                    raise
            else:
                (directory / 'input.xlsx').write_bytes(content)
                try:
                    validate_archive(directory / 'input.xlsx')
                except Exception:
                    (directory / 'input.xlsx').unlink()
                    directory.rmdir()
                    raise
            state = {'id': token, 'status': 'draft' if draft else 'queued', 'stage': '等待确认本月限定词' if draft else '等待分析', 'month': month,
                     'filename': Path(filename).name, 'sync_time': sync_time, 'version': VERSION,
                     'limited_config': limited_config,
                     'created_at': utcnow(), 'input_sha256': (originals[0][0] if len(originals) == 1 else version)
                     if originals else hashlib.sha256(content).hexdigest()}
            if originals:
                state.update({k: v for k, v in identity.items() if v is not None}, task_version=version,
                             source_import_counts=imported.counts)
                if product is not None:
                    state.update(status='queued', kind='keywords', stage='等待大模型提取关键词',
                                 analysis_mode=current.get('analysis_mode', 'batched_reviews'))
                if imported.counts['anomaly'] or not imported.rows:
                    filenames = {receipt['file_id']: receipt['filename'] for receipt in receipts}
                    locations = '、'.join(f'{filenames[row["file_id"]]} / {row["sheet"]} 第 {row["row"]} 行'
                                         for row in [r for r in imported.ledger if r['outcome'] == 'anomaly'][:3])
                    error = (f'有 {imported.counts["anomaly"]} 条原始点评待复核（{locations}）。'
                             '请修正原件后重新上传。' if locations else '没有本期点评记录，请核对月份和平台。')
                    state.update(status='failed', stage='原始点评待复核', failure_kind='source_review',
                                 error=error)
            if current.get('model'):
                state.update(review_model=current['model'], model=current['model'])
            if current.get('api_configured'):
                from .llm_analysis import public_config
                policy = current if originals else public_config()
                state['review_request_budgeted'] = policy.get('budgeted_requests', False)
            if star_snapshot is not None:
                state['star_snapshot'] = star_snapshot
            if store_roster is not None:
                state['store_roster'] = store_roster
            if template is not None:
                state['star_template'] = template
            if draft_id:
                state['draft_id'] = draft_id
            self._save(directory, state)
            return state

    @staticmethod
    def record_uploads(directory, receipts):
        path = directory / 'uploads.json'
        events = json.loads(path.read_text(encoding='utf-8')) if path.exists() else []
        events.append({'upload_id': secrets.token_hex(16), 'received_at': utcnow(), 'files': receipts})
        save_json(path, events)

    def current_store_roster(self):
        """Capture current maintenance data for a reproducible independent total."""
        if self.star_storage is None:
            return None
        database = self.star_storage / 'reviews.db'
        if not database.is_file():
            return None
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as connection:
            if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='stores'").fetchone():
                return None
            return [json.loads(row[0]) for row in connection.execute('SELECT payload FROM stores ORDER BY id')]

    def current_star_template(self):
        """Freeze the latest uploaded template's row order for this analysis job."""
        if self.star_storage is None:
            return None
        database=self.star_storage/'reviews.db'
        if not database.is_file():
            return None
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(database.as_uri()+'?mode=ro',uri=True)) as connection:
            if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone():
                return None
            saved=connection.execute("SELECT value FROM meta WHERE key='template'").fetchone()
        if not saved:
            return None
        state=json.loads(saved[0]);version=state.get('version')
        if not version:
            return None
        if not re.fullmatch(r'V[1-9]\d*',version):
            raise ReviewInputError('星级模板版本无效，请重新上传模板。')
        path=self.star_storage/'templates'/(version+'.xlsx')
        validate_archive(path)
        book=openpyxl.load_workbook(path,read_only=True,data_only=True)
        try:
            sheet=book['星级分析']
            if sheet.max_row is None:sheet.reset_dimensions()
            values=[[v.isoformat() if isinstance(v,datetime) else v for v in row[:8]] for row in sheet.values]
        finally:book.close()
        if not any(len(row)>2 and row[2]=='五星' and row[1] for row in values):
            raise ReviewInputError('上传模板没有有效门店顺序，请核对星级分析。')
        return {'version':version,'sha256':file_hash(path),'values':values}

    def star_snapshot(self, content, month):
        """Optional enrichment: reuse a matching validated star job when present.

        Star rating and review analysis are independent. Missing star results do
        not block keyword confirmation or whole-table analysis; the workbook then
        derives the star sheet from the uploaded raw file.
        """
        if self.star_storage is None:
            return None
        import sqlite3
        from contextlib import closing
        digest = file_hash(content) if isinstance(content, Path) else hashlib.sha256(content).hexdigest()
        database = self.star_storage / 'reviews.db'
        if not database.is_file():
            return None
        with closing(sqlite3.connect(database)) as connection:
            cutoff = 0.0
            if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone():
                synced = connection.execute("SELECT value FROM meta WHERE key='roster_synced_at'").fetchone()
                if synced:
                    cutoff = float(synced[0])
            tokens = connection.execute(
                "SELECT token FROM jobs WHERE month=? AND input_hash=? AND status='succeeded' AND finished>? ORDER BY finished DESC",
                (month, digest, cutoff)).fetchall()
        for (token,) in tokens:
            try:
                result_dir = self.star_storage / token
                local = result_dir / 'star-count-result.json'
                snapshot = json.loads((local if local.exists() else result_dir / 'star-model-result.json').read_text(encoding='utf-8'))
                from .analysis_engine.platform_filter import PLATFORM_FILTER_VERSION, workbook_filter_report
                if (snapshot.get('metrics', {}).get('platform_filter_version') != PLATFORM_FILTER_VERSION
                        and workbook_filter_report(content)['platform_excluded_count']):
                    # An older result for the same mixed upload counted Meituan.
                    # Keep the old download, but never reuse its unfiltered stars.
                    continue
                if (snapshot.get('input_sha256') == digest and snapshot.get('month') == month
                        and (snapshot.get('metrics', {}).get('analysis_mode') == 'local_stars'
                             or snapshot.get('metrics', {}).get('model_used') is True)
                        and isinstance(snapshot.get('result', {}).get('star_counts'), list)):
                    return dict(snapshot, token=token)
            except (OSError, ValueError, AttributeError):
                continue
        return None

    def prepare(self, content, month='', product=''):
        from .analysis_worker import validate_rows
        from .analysis_engine import dianping_sentence_analysis as engine
        product = product.strip()
        if not product or len(product) > 60:
            raise ReviewInputError('请先输入本月限定主题（产品名称），最多 60 字。')
        with tempfile.TemporaryDirectory(dir=self.storage) as temporary:
            source = Path(temporary) / 'input.xlsx'
            source.write_bytes(content)
            validate_archive(source)
            try:
                reviews, headers, rows = engine.load_reviews(source, {})
                date_column = headers.index('评价时间')
                dates = [engine.parse_review_date(row[date_column]) for row in rows]
                if not dates or any(d is None for d in dates):
                    raise ValueError('无法识别评价月份，请检查评价时间列。')
                months = {d.strftime('%Y-%m') for d in dates}
                if len(months) != 1:
                    raise ValueError('文件包含多个月份，请上传单月原始点评。')
                detected = next(iter(months))
                if month and month != detected:
                    raise ValueError('文件月份与选择月份不一致。')
                month = detected
                validate_rows(headers, rows, month)
            except (ValueError, KeyError) as error:
                raise ReviewInputError(str(error)) from None
        # Star job is optional; analysis can run without a prior star upload.
        return reviews, rows, month

    def suggest(self, content, filename, month='', product=''):
        from .llm_analysis import suggest_keywords as candidates
        reviews, rows, month = self.prepare(content, month, product)
        state = self.reserve(content, filename, month, draft=True)
        directory = self.directory(state['id'])
        state.update(kind='keywords', product=product)
        self._save(directory, state)
        try:
            result = candidates(reviews, [], product, directory=directory)
            from .analysis_engine.platform_filter import workbook_filter_report
            result.update(workbook_filter_report(content))
            result.update(draft_id=state['id'], month=month, input_count=len(rows))
            (directory / 'candidates.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
            return result
        except Exception as error:
            state.update(self.failure(error))
            self._save(directory, state)
            raise ReviewInputError(str(error)) from error

    def begin_suggest(self, content, filename, month='', product=''):
        _, _, month = self.prepare(content, month, product)
        with self.lock:
            state = self.reserve(content, filename, month, draft=True)
            state.update(status='queued', kind='keywords', product=product, stage='等待大模型提取关键词')
            self._save(self.directory(state['id']), state)
        return state

    def run_suggest(self, token):
        directory = self.directory(token)
        with (directory / 'worker.log').open('w', encoding='utf-8') as log:
            completed = self._run_command(token, [sys.executable, '-B', '-X', 'utf8', '-m',
                         'app.reviews.keyword_worker', str(directory)], stdout=log, timeout=14400,
                         cwd=Path(__file__).resolve().parents[2],
                         env=dict(os.environ, PYTHONUTF8='1', PYTHONIOENCODING='utf-8'))
        if completed.returncode:
            raise ReviewInputError('关键词处理进程异常退出，已保存进度。')

    def _suggest(self, token):
        from .llm_analysis import suggest_keywords
        state = self.job(token)
        state.update(error=None, retryable=False, next_retry_at=None, retry_after=None)
        directory = self.directory(token)
        started = time.monotonic()
        attempt = begin_execution(state, time.time())
        def progress(done, total, usage):
            with self.lock:
                from .llm_analysis import retry_status
                stage = ('正在集中复核候选词与限定产品的关系' if usage.get('keyword_phase') == 'select' else
                         f'大模型分批核对限定关键词 {done}/{total} 条')
                if usage.get('model_retry_at'):
                    stage += '；' + retry_status(usage)
                state.update(status='running', stage=stage, processed=done, total=total, **usage)
                attempt.update(observed_at_epoch=time.time(), observed_active_seconds=round(time.monotonic()-started, 3))
                self._save(directory, state)
        try:
            progress(state.get('processed', 0), state.get('total', 0), {})
            if state.get('originals'):
                imported = self.read_import(directory, state)
                reviews, rows, month = imported.reviews, imported.rows, imported.month
                report = imported.platform_report
            else:
                content = (directory / 'input.xlsx').read_bytes()
                reviews, rows, month = self.prepare(content, state['month'], state['product'])
            result = suggest_keywords(reviews, [], state['product'], progress=progress, directory=directory)
            if not state.get('originals'):
                from .analysis_engine.platform_filter import workbook_filter_report
                report = workbook_filter_report(content)
            result.update(report)
            result.update(draft_id=token, month=month, input_count=len(rows))
            (directory / 'candidates.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
            state.update(status='draft', stage='请确认本月限定关键词', error=None, retryable=False,
                         **result['model_metrics'])
        except Exception as error:
            state.update(self.failure(error))
        finally:
            finish_execution(state, attempt, time.time(), time.monotonic()-started, state['status'])
            state.update(finished_at=utcnow(), model_retry_at=None)
            self._save(directory, state)

    def generate_auto(self, content, filename, product):
        # Compatibility endpoint now stops at a draft: a person must confirm terms.
        return self.begin_suggest(content, filename, product=product)

    def confirm(self, body):
        with self.lock:
            return self._confirm(body)

    def _confirm(self, body):
        draft = self.job(body.get('draft_id', ''))
        if draft['status'] in {'cancelled', 'cancelling'}:
            raise ReviewInputError('任务已结束，请重新上传文件。')
        # Link the child before replying. A lost HTTP response or a stale browser
        # must recover the same job rather than request a second confirmation.
        linked = draft.get('analysis_id')
        if not linked:
            for path in self.storage.glob('*/job.json'):
                child = json.loads(path.read_text(encoding='utf-8'))
                if child.get('draft_id') == draft['id']:
                    linked = child['id']
                    break
        if linked:
            state = self.job(linked)
            draft.update(analysis_id=linked, status='confirmed', stage='关键词已确认，后台生成文件')
            self._save(self.directory(draft['id']), draft)
            return state
        if draft['status'] != 'draft':
            raise ReviewInputError('这份候选已失效，请重新上传提取。')
        candidate = json.loads((self.directory(draft['id']) / 'candidates.json').read_text(encoding='utf-8'))
        config = body.get('limited_config')
        if not isinstance(config, dict) or str(config.get('product') or '').strip() != candidate['product']:
            raise ReviewInputError('限定产品已变化，请重新提取关键词。')
        terms = config.get('terms')
        if (not isinstance(terms, list) or not 1 <= len(terms) <= 5
                or any(not isinstance(term, str) for term in terms)
                or len({term.strip() for term in terms}) != len(terms)):
            raise ReviewInputError('请确认至多五个不重复的限定关键词。')
        config = dict(config)
        brand = config.get('brand') or candidate.get('target_brand')
        if candidate.get('available_brands'):
            if brand not in candidate['available_brands']:
                raise ReviewInputError('请确认限定产品所属品牌后再生成文件。')
        config['brand'] = brand or '示例甲店'  # Legacy meat-only drafts remain readable.
        parent = self.directory(draft['id'])
        if draft.get('originals'):
            uploads = json.loads((parent / 'uploads.json').read_text(encoding='utf-8'))
            state = self.reserve_uploads(archived_sources(parent, draft), uploads[0]['files'], draft['month'],
                                         body.get('sync_time', ''), config, draft_id=draft['id'])
        else:
            state = self.reserve((parent / 'input.xlsx').read_bytes(), draft['filename'],
                                 draft['month'], body.get('sync_time', ''), config, draft_id=draft['id'])
        state['draft_id'] = draft['id']
        self._save(self.directory(state['id']), state)
        draft.update(analysis_id=state['id'], status='confirmed', stage='关键词已确认，后台生成文件')
        self._save(self.directory(draft['id']), draft)
        return state

    def run(self, token):
        directory = self.directory(token)
        state = self.job(token)
        started = time.monotonic()
        attempt = begin_execution(state, time.time())
        def update(**fields):
            with self.lock:
                state.update(fields)
                attempt.update(observed_at_epoch=time.time(), observed_active_seconds=round(time.monotonic()-started, 3))
                self._save(directory, state)
        try:
            # A stale error file from a previous run must not mask a new error.
            (directory / 'error.json').unlink(missing_ok=True)
            update(status='running', stage='大模型分析评价语料', started_at=utcnow(), error=None,
                   analysis_phase='review_analysis', retryable=False, next_retry_at=None)
            env = dict(os.environ, PYTHONUTF8='1', PYTHONIOENCODING='utf-8', PYTHONDONTWRITEBYTECODE='1')
            commands = [
                ('大模型分析评价语料', [sys.executable, '-B', '-X', 'utf8', '-m', 'app.reviews.analysis_worker', str(directory)]),
                ('整理分析表布局', [self.node(), '--max-old-space-size=512', str(ENGINE / 'build_dianping_semantic_split_workbook.mjs'), str(directory / 'analysis.json'), str(directory / 'layout.json'), '--plan']),
                ('生成分析工作表', [sys.executable, '-B', '-X', 'utf8', '-m', 'app.reviews.xlsx_writer', str(directory / 'layout.json'), str(directory / 'analysis.json'), str(directory / 'delivery-unformatted.xlsx')]),
                ('固定页签与模板门店顺序', [sys.executable, '-B', '-X', 'utf8', '-m', 'app.reviews.report_layout', str(directory / 'delivery-unformatted.xlsx'), str(directory / 'delivery-staged.xlsx'), '--allow-unlisted']),
                ('校验最终工作簿', [sys.executable, '-B', '-X', 'utf8', '-m', 'app.reviews.analysis_worker', str(directory), '--validate-staged']),
            ]
            with (directory / 'worker.log').open('a', encoding='utf-8') as log:
                log.write(f'\n[{utcnow()}] 任务执行开始；保留已有检查点\n')
                for stage, command in commands:
                    update(stage=stage, analysis_phase=('review_analysis' if stage == '大模型分析评价语料'
                                                       else 'report_generation'))
                    log.write(f'[{utcnow()}] {stage}\n')
                    log.flush()
                    stage_start = time.monotonic()
                    try:
                        completed = self._run_command(token, command, cwd=Path(__file__).resolve().parents[2], env=env,
                                                      stdout=log, timeout=14400 if stage == '大模型分析评价语料' else 1200)
                    finally:
                        attempt['stages'].append({'stage': stage, 'seconds': round(time.monotonic()-stage_start, 3)})
                        update()
                    if completed.returncode:
                        error_file = directory / 'error.json'
                        detail = json.loads(error_file.read_text(encoding='utf-8')) if error_file.exists() else {'error': '表格生成失败，请查看本地任务日志。'}
                        error = ReviewInputError(detail['error'])
                        error.retryable = bool(detail.get('retryable'))
                        error.retry_after = detail.get('retry_after')
                        error.retry_limit = detail.get('retry_limit', MAX_AUTOMATIC_RETRIES)
                        error.failure_kind = detail.get('failure_kind', 'internal')
                        raise error
                    if stage == '大模型分析评价语料':
                        update(**self._model_progress(directory))
            metrics = json.loads((directory / 'metrics.json').read_text(encoding='utf-8'))
            with self.lock:
                if (directory / 'cancel-request.json').exists():
                    return
                (directory / 'delivery-staged.xlsx').replace(directory / 'delivery.xlsx')
                update(status='succeeded', stage='点评总表已生成', metrics=metrics, sheets=sheets_for(state.get('limited_config')),
                       download_url=f'/api/reviews/analysis/jobs/{token}/download')
        except subprocess.TimeoutExpired:
            update(status='failed', error='本阶段执行超时，已保存进度。', retryable=True)
        except Exception as error:
            update(**self.failure(error))
        finally:
            from .llm_analysis import public_config
            usage = {'model': state.get('review_model') or public_config()['model'], 'model_api_calls': 0, 'model_cost': None}
            progress = self._model_progress(directory)
            if state.get('review_model') and progress.get('model') != state['review_model']:
                progress = {}
            usage.update({k: v for k, v in progress.items() if k.startswith('model_') or k == 'model'})
            if state.get('analysis_phase') != 'report_generation':
                usage.update(progress)
            usage.update(model_inflight_requests=0, model_oldest_request_seconds=0, model_retry_at=None)
            outcome = 'cancelled' if (directory / 'cancel-request.json').exists() else state['status']
            finish_execution(state, attempt, time.time(), time.monotonic()-started, outcome)
            update(finished_at=utcnow(), **usage)

    def result(self, token):
        path = self.directory(token) / 'delivery.xlsx'
        if self.job(token)['status'] != 'succeeded' or not path.is_file():
            raise ReviewInputError('任务尚未成功完成。')
        return path

    def preview(self, token, sheet, offset=0):
        allowed = self.job(token).get('sheets') or sheets_for(self.job(token).get('limited_config'))
        legacy_topic=sheet in {'甲店问题主题门店','乙店问题主题门店'}
        if not legacy_topic and sheet not in allowed and RENAMES.get(sheet) in allowed:
            sheet=RENAMES[sheet]
        if (not legacy_topic and sheet not in allowed + ['问题主题门店分布']) or offset < 0 or offset > 100000:
            raise ReviewInputError('工作表或页码无效。')
        wb = openpyxl.load_workbook(self.result(token), read_only=True, data_only=True)
        try:
            if legacy_topic:
                prefix=sheet[:2]
                for candidate in (sheet,prefix+'主题汇总',prefix+'门店汇总'):
                    if candidate not in wb.sheetnames:continue
                    header=next(wb[candidate].iter_rows(min_row=4,max_row=4,max_col=4,values_only=True),())
                    if summary_role(header)=='topic':
                        sheet=candidate
                        break
            if sheet in {'甲店问题主题门店','甲店门店汇总'} and sheet not in wb.sheetnames and '问题主题门店分布' in wb.sheetnames:
                sheet = '问题主题门店分布'
            if sheet not in wb.sheetnames:
                raise ReviewInputError('该版本不包含所选工作表。')
            ws = wb[sheet]
            if ws.max_row is None:
                ws.calculate_dimension(force=True)
            rows = [[str(v) if isinstance(v, datetime) else v for v in row]
                    for row in ws.iter_rows(min_row=offset+1, max_row=min(offset+40, ws.max_row), values_only=True)] if offset < ws.max_row else []
            return {'sheet': sheet, 'offset': offset, 'total_rows': ws.max_row, 'rows': rows}
        finally:
            wb.close()


def build_analysis_router(service):
    router = APIRouter(prefix='/api/reviews/analysis', tags=['review-full-analysis'])
    def invoke(fn, *args):
        try:
            return fn(*args)
        except ReviewInputError as error:
            raise HTTPException(422, str(error)) from None
        except KeyError:
            raise HTTPException(404, '找不到分析任务。') from None

    @router.get('/config')
    def config():
        return service.config()

    @router.get('/drafts/{token}')
    def draft(token: str):
        state = invoke(service.job, token)
        if state['status'] != 'draft':
            raise HTTPException(422, '候选草稿不可用，请重新提取。')
        return json.loads((service.directory(token) / 'candidates.json').read_text(encoding='utf-8'))

    def authorize(request):
        from urllib.parse import urlsplit
        origin = request.headers.get('origin')
        if request.headers.get('sec-fetch-site') == 'cross-site' or (origin and urlsplit(origin).netloc != request.headers.get('host')):
            raise HTTPException(403, '不允许跨站操作。')

    async def reserve_files(files, *, month='', product=None, sync_time='', limited_config=None):
        try:
            with tempfile.TemporaryDirectory(dir=service.storage) as temporary:
                originals, receipts = await stage_uploads(files, Path(temporary))
                return await run_in_threadpool(service.reserve_uploads, originals, receipts, month,
                                               sync_time, limited_config, product=product)
        except (ValueError, openpyxl.utils.exceptions.InvalidFileException) as error:
            raise HTTPException(422, str(error)) from None

    @router.post('/candidates')
    async def candidates(request: Request, tasks: BackgroundTasks, file: list[UploadFile] | None = File(None),
                         files: list[UploadFile] | None = File(None), month: str = Form(''),
                         product: str = Form(...), async_mode: bool = Form(False)):
        authorize(request)
        state = await reserve_files((file or []) + (files or []), month=month, product=product)
        if async_mode:
            if state.get('status') == 'queued':
                tasks.add_task(service.execute, state['id'])
            return JSONResponse(state, status_code=202)
        if state['status'] == 'queued':
            await run_in_threadpool(service.execute, state['id'])
            state = service.job(state['id'])
        if state['status'] != 'draft' and state['status'] != 'confirmed':
            raise HTTPException(422, state.get('error') or '关键词任务仍在处理，请查询任务状态。')
        return json.loads((service.directory(state['id']) / 'candidates.json').read_text(encoding='utf-8'))

    @router.post('/confirm', status_code=202)
    async def confirm(request: Request, tasks: BackgroundTasks, body: dict):
        authorize(request)
        try:
            state = await run_in_threadpool(invoke, service.confirm, body)
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        tasks.add_task(service.execute, state['id'])
        return state

    @router.post('/jobs/auto', status_code=202)
    async def create_auto(request: Request, tasks: BackgroundTasks, file: list[UploadFile] | None = File(None),
                          files: list[UploadFile] | None = File(None), product: str = Form(...)):
        authorize(request)
        state = await reserve_files((file or []) + (files or []), product=product)
        if state.get('status') == 'queued':
            tasks.add_task(service.execute, state['id'])
        return state

    @router.post('/jobs', status_code=202)
    async def create(request: Request, tasks: BackgroundTasks, file: list[UploadFile] | None = File(None),
                     files: list[UploadFile] | None = File(None),
                     month: str = Form(...), sync_time: str = Form(''), limited_config: str = Form('{}')):
        authorize(request)
        try:
            config = json.loads(limited_config)
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        state = await reserve_files((file or []) + (files or []), month=month, sync_time=sync_time, limited_config=config)
        if state.get('status', 'queued') == 'queued':
            tasks.add_task(service.execute, state['id'])
        return state

    @router.get('/jobs/{token}')
    def job(token: str):
        return invoke(service.job, token)

    @router.post('/jobs/{token}/resume', status_code=202)
    async def resume(token: str, request: Request, tasks: BackgroundTasks):
        authorize(request)
        state = await run_in_threadpool(invoke, service.resume, token)
        tasks.add_task(service.execute, token)
        return state

    @router.post('/jobs/{token}/cancel')
    async def cancel(token: str, request: Request):
        authorize(request)
        return await run_in_threadpool(invoke, service.cancel, token)

    @router.post('/jobs/{token}/manual-candidates')
    async def manual_candidates(token: str, request: Request):
        authorize(request)
        return await run_in_threadpool(invoke, service.manual_candidates, token)

    @router.get('/jobs/{token}/download')
    def download(token: str):
        path = invoke(service.result, token)
        return FileResponse(path, filename=f'{service.job(token)["month"]}_点评分析总表.xlsx', headers={'Cache-Control': 'no-store'})

    @router.get('/jobs/{token}/preview')
    def preview(token: str, sheet: str = '甲店问题主题门店', offset: int = 0):
        return invoke(service.preview, token, sheet, offset)

    @router.get('/jobs/{token}/limited-review')
    def limited_review(token: str):
        invoke(service.result, token)
        data = json.loads((service.directory(token) / 'analysis.json').read_text(encoding='utf-8'))
        return {'stats': data['meta']['limited_stats'], 'rows': data['limited_attribution']}

    return router

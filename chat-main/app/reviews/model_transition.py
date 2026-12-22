"""Explicit, job-local permission to reuse validated results from one prior model.

The manifest is an administrator-created operational record, never model output.
Original checkpoints retain their original model, fingerprint, and bytes.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import threading


class ModelTransition:
    def __init__(self, directory, manifest, manifest_hash, save_json):
        self.directory = directory
        self.manifest = manifest
        self.manifest_hash = manifest_hash
        self.source_model = manifest['source_model']
        self.target_model = manifest['target_model']
        self.save_json = save_json
        self.lock = threading.Lock()
        self.reused = {}

    @classmethod
    def load(cls, directory, config, save_json):
        directory = Path(directory).resolve()
        path = directory / 'model-transition.json'
        if not path.exists():
            return None
        try:
            raw = path.read_bytes()
            manifest = json.loads(raw)
            job = json.loads((directory / 'job.json').read_bytes())
            original_hash = hashlib.sha256((directory / 'input.xlsx').read_bytes()).hexdigest()
            if (not isinstance(manifest, dict) or type(manifest.get('version')) is not int
                    or manifest['version'] != 1
                    or not re.fullmatch(r'[a-f0-9]{32}', directory.name)
                    or manifest.get('job_id') != directory.name or job.get('id') != directory.name
                    or manifest.get('input_sha256') != original_hash
                    or job.get('input_sha256') != original_hash
                    or manifest.get('target_model') != config['model']
                    or not isinstance(manifest.get('source_model'), str)
                    or not manifest['source_model'].strip()
                    or manifest['source_model'] == config['model']
                    or manifest.get('api_base') != config['base_url']
                    or config.get('analysis_mode') not in (None, 'batched_reviews')):
                raise ValueError()
            allowed = manifest.get('checkpoints')
            if not isinstance(allowed, dict) or any(
                    not isinstance(name, str) or not re.fullmatch(r'model-batches/[0-9]{5,}\.json', name)
                    or not isinstance(value, str) or not re.fullmatch(r'[a-f0-9]{64}', value)
                    for name, value in allowed.items()):
                raise ValueError()
            return cls(directory, manifest, hashlib.sha256(raw).hexdigest(), save_json)
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            raise ValueError('点评模型切换记录与当前任务、原文件或模型不一致，已停止以保留原有进度。') from None

    def cached_checkpoint(self, path, fingerprints):
        """Authenticate bytes and the original request before normal validation."""
        path = Path(path).absolute()
        name = path.relative_to(self.directory).as_posix()
        expected = self.manifest['checkpoints'].get(name)
        if expected is None:
            return None
        try:
            if path.resolve() != path:
                raise ValueError()
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != expected:
                raise ValueError()
            checkpoint = json.loads(raw)
            if (not isinstance(checkpoint, dict)
                    or checkpoint.get('model') != self.source_model
                    or not isinstance(checkpoint.get('fingerprint'), str)
                    or (fingerprints is not None and checkpoint['fingerprint'] not in fingerprints)
                    or not isinstance(checkpoint.get('result'), dict)):
                raise ValueError()
            return checkpoint
        except (OSError, ValueError, TypeError):
            raise ValueError('已保存的点评批次与模型切换记录不一致，已停止并保留原批次，请联系管理员。') from None

    def validate_plan(self, numbers):
        # Malformed IDs/files must not silently disappear while the scheduler
        # reconstructs batch boundaries and then get recomputed under new names.
        planned = {f'model-batches/{number:05d}.json' for number in numbers}
        if not self.manifest['checkpoints'].keys() <= planned:
            raise ValueError('已保存的点评批次边界与当前资料不一致，已停止并保留原批次，请联系管理员。')
        for name in self.manifest['checkpoints']:
            self.cached_checkpoint(self.directory / name, None)

    def record_validated(self, path, checkpoint, review_count):
        """Record provenance only after the caller's current validator succeeds."""
        name = Path(path).resolve().relative_to(self.directory).as_posix()
        with self.lock:
            self.reused[name] = {'sha256': self.manifest['checkpoints'][name],
                                 'source_model': self.source_model,
                                 'source_fingerprint': checkpoint['fingerprint'],
                                 'review_count': review_count}
            self.save_json(self.directory / 'model-transition-reuse.json', {
                'version': 1, 'manifest_sha256': self.manifest_hash,
                'job_id': self.manifest['job_id'], 'input_sha256': self.manifest['input_sha256'],
                'source_model': self.source_model, 'target_model': self.target_model,
                'checkpoints': dict(self.reused)})

    def metrics(self):
        with self.lock:
            return {'model_transition_source_model': self.source_model,
                    'model_transition_target_model': self.target_model,
                    'model_transition_manifest_sha256': self.manifest_hash,
                    'model_reused_batches': len(self.reused),
                    'model_reused_reviews': sum(row['review_count'] for row in self.reused.values())}

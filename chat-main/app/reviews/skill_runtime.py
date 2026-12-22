"""Load the versioned business skill for each analysis, including its audit hash."""
import hashlib
import json
from pathlib import Path

SKILL_PATH = Path(__file__).parent / 'skills/monthly-analysis/SKILL.md'


def load_skill():
    content = SKILL_PATH.read_text(encoding='utf-8')
    if '# 点评分析运行规范' not in content:
        raise ValueError('点评分析 skill 缺失或无效，不能开始分析。')
    return content, {'skill_loaded': True, 'skill_name': 'wuyu-monthly-review-analysis',
                     'skill_sha256': hashlib.sha256(content.encode()).hexdigest()}


def source_fingerprint(reviews):
    fields = ['评价ID', '评价时间', '评分', '品牌', '门店', '评价原文', '原始行号']
    data = [[r.get(k) for k in fields] for r in reviews]
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, default=str).encode()).hexdigest()


def analysis_prompt(system):
    content, metadata = load_skill()
    return system + '\n\n' + content, metadata

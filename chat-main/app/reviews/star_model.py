"""Submit the complete rating source once; validate the model's star table before export."""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import openpyxl

from . import llm_analysis as llm
from .workbook import canonical, is_active, read_counts
from .analysis_engine.platform_filter import PlatformFilter

PROMPT_VERSION = '2026.11.09.stars.5'
STAR_INSTRUCTIONS = '''
你只做星级分桶交叉确认。输入含 score_rows（[门店ID或null, 星级分] 全量行）与 precomputed_star_counts（程序按同一规则预计算）。
核对规则：null 门店排除；5→五星；4<=x<5→四星；3<=x<4→三星；2<=x<3→二星；0<x<2→一星；禁止改星级或漏行。
若核对一致，必须原样返回 precomputed_star_counts 作为 star_counts（门店集合、顺序与五个整数均不得改动）。
若发现不一致，仍返回你认为正确的 star_counts（程序会再与原始表核对，不一致将拒绝出表）。
输出 JSON：{"star_counts":[{"store_id":整数,"counts":[五星,四星,三星,二星,一星]}, ...]}。
必须覆盖 stores 中全部 active=true 且每店一项；不要输出 active=false。只返回 JSON。'''
SYSTEM = '你是星级评价计数核对员。' + STAR_INSTRUCTIONS


def json_cell(value):
    return value.isoformat() if isinstance(value, (date, datetime)) else value


def table_context(headers, rows, month, stores, row_store_ids, expected):
    return {'expected': expected, 'payload': {
        'month': month, 'raw_headers': list(headers),
        'raw_rows': [[json_cell(v) for v in row] for row in rows],
        'row_store_ids': row_store_ids,
        'stores': [dict(id=s['id'], name=s['name'], brand=s['brand'], region=s['region'],
                        active=is_active(s, month)) for s in stores],
        'output_format': {'columns': ['品牌 / 区域', '门店', '评价', '星级数量', '合计评价', '占比', '好评/差评', '○ △ ☓'],
                          'star_order': ['五星', '四星', '三星', '二星', '一星'],
                          'positive': '四星与五星数量/总量', 'negative': '一星至三星数量/总量',
                          'grade': '丙店铺好评率>=0.985为○，>=0.945为△；其他品牌>=0.905为○，>=0.795为△；其余☓，无数据留空',
                          'history': '历史月份与已确认模板样式保留，仅更新所选月份'}}}


def standalone_context(raw, month, stores):
    expected, report = read_counts(raw, month, stores)
    wb = openpyxl.load_workbook(raw, read_only=True, data_only=True)
    try:
        ws = wb['表1'] if '表1' in wb.sheetnames else wb.active
        ws.reset_dimensions()
        values = ws.iter_rows(values_only=True)
        source_headers = list(next(values))
        headers = ['评价时间', '评价ID', '评价门店', '评价详情', '星级分']
        indexes = [source_headers.index(name) for name in headers]
        policy = PlatformFilter(source_headers)
        rows = [[row[i] if i < len(row) else None for i in indexes]
                for row in values if policy.accept(row)]
    finally:
        wb.close()
    lookup = {canonical(name): s for s in stores for name in [s['name'], *s.get('aliases', [])]}
    ix = headers.index('评价门店')
    row_ids = []
    for row in rows:
        store = lookup.get(canonical(row[ix]))
        row_ids.append(store['id'] if store and is_active(store, month) else None)
    context = table_context(headers, rows, month, stores, row_ids, expected)
    # Repeated source store names use a lossless dictionary, leaving every text
    # and score intact while keeping the whole month within the model context.
    names = list(dict.fromkeys(row[ix] for row in context['payload']['raw_rows']))
    name_ids = {name: i for i, name in enumerate(names)}
    for row in context['payload']['raw_rows']:
        row[ix] = name_ids[row[ix]]
    context['payload']['column_dictionaries'] = {'评价门店': names}
    context['payload']['source_columns'] = source_headers
    # Compress review text to a blank/non-blank marker so large months stay within
    # the model budget; star buckets depend only on 星级分 + store assignment.
    detail_ix = headers.index('评价详情')
    for row in context['payload']['raw_rows']:
        row[detail_ix] = '' if not str(row[detail_ix] or '').strip() else '1'
    context['payload']['column_scope'] = '全部评价行的时间、ID、门店、评价详情空非空标记及星级；原文保存在上传的原始文件中，不参与星级计数。'
    context['payload']['detail_compression'] = 'blank_flag'
    return context, report


def validate_counts(data, context):
    entries = data.get('star_counts') if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise llm.ModelAnalysisError('模型未返回完整星级表，未生成文件。')
    expected, counts = context['expected'], {}
    for item in entries:
        if not isinstance(item, dict):
            raise llm.ModelAnalysisError('模型星级表结构无效。')
        ident, values = item.get('store_id'), item.get('counts')
        if (type(ident) is not int or ident not in expected or ident in counts
                or not isinstance(values, list) or len(values) != 5
                or any(type(v) is not int or v < 0 for v in values)):
            raise llm.ModelAnalysisError('模型星级表门店或星级数量无效。')
        if values != expected[ident]:
            raise llm.ModelAnalysisError('模型星级数量与原始表不一致，未生成文件，请重试。')
        counts[ident] = list(values)
    if set(counts) != set(expected):
        raise llm.ModelAnalysisError('模型星级表遗漏门店，未生成文件。')
    return counts


def analyse_stars(raw, month, stores, directory, *, client=None):
    context, report = standalone_context(raw, month, stores)
    owned = client is None
    client = client or llm.ModelClient(stars=True)
    directory = Path(directory)
    try:
        from .whole_table import input_tokens
        # Compact counting payload: [store_id|null, score] per raw row. Full text stays on disk.
        score_ix = context['payload']['raw_headers'].index('星级分')
        score_rows = []
        for row, sid in zip(context['payload']['raw_rows'], context['payload']['row_store_ids']):
            score_rows.append([sid, row[score_ix]])
        precomputed = [{'store_id': ident, 'counts': list(values)}
                       for ident, values in sorted(context['expected'].items())]
        model_payload = {
            'month': month,
            'stores': context['payload']['stores'],
            'score_rows': score_rows,
            'row_count': len(score_rows),
            'star_order': ['五星', '四星', '三星', '二星', '一星'],
            'precomputed_star_counts': precomputed,
        }
        tokens = input_tokens(SYSTEM, model_payload)
        if tokens > int(client.config.get('whole_table_input_limit', 900000)):
            raise llm.ModelAnalysisError('整表星级内容超出模型输入预算，不会自动拆分或截掉数据。')
        def progress():
            metrics = client.metrics()
            stage = '整表已提交AI，正在生成星级评价表'
            if metrics.get('model_retry_at'):
                stage = llm.retry_status(metrics) + '（星级评价）'
            elif metrics.get('model_received_characters'):
                stage += f'；已接收 {metrics["model_received_characters"]} 字符'
            llm.save_json(directory / 'star-progress.json', {'stage': stage, **metrics})
        client.on_wait = client.on_progress = progress
        progress()
        data = client.request(SYSTEM, model_payload,
                              max_completion_tokens=min(128000, max(8192, 120 * len(stores))),
                              stream=True, dump_directory=directory)
        try:
            counts = validate_counts(data, context)
        except llm.ModelAnalysisError:
            # One echo retry without the large score_rows — still must match Python expected.
            llm.save_json(directory / 'star-model-invalid.json', {'response': data, 'month': month, 'phase': 'primary'})
            echo_payload = {
                'month': month,
                'stores': context['payload']['stores'],
                'row_count': len(score_rows),
                'star_order': model_payload['star_order'],
                'precomputed_star_counts': precomputed,
                'echo_only': True,
            }
            progress()
            data = client.request(SYSTEM + chr(10) + "本次仅回传 precomputed_star_counts 作为 star_counts，不要改动任何数字。", echo_payload,
                                  max_completion_tokens=min(128000, max(8192, 120 * len(stores))),
                                  stream=True, dump_directory=directory)
            try:
                counts = validate_counts(data, context)
            except llm.ModelAnalysisError:
                llm.save_json(directory / 'star-model-invalid.json', {'response': data, 'month': month, 'phase': 'echo'})
                raise
        metrics = {**client.metrics(), 'model_prompt_version': PROMPT_VERSION,
                   **{key: value for key, value in report.items() if key.startswith('platform_') or key == 'source_row_count'},
                   'analysis_mode': 'whole_table_stars', 'model_input_row_count': len(score_rows),
                   'model_input_columns': ['store_id', '星级分'],
                   'model_input_tokens_estimated': tokens,
                   'detail_compression': context['payload'].get('detail_compression')}
        import hashlib
        llm.save_json(directory / 'star-model-result.json', {
            'result': data, 'metrics': metrics, 'month': month,
            'input_sha256': hashlib.sha256(Path(raw).read_bytes()).hexdigest(),
            # Keep lifecycle and aliases in the saved snapshot so independent
            # analysis can verify roster compatibility; model input stays compact.
            'stores': [dict(store, active=is_active(store, month)) for store in stores]})
        return counts, report, metrics
    finally:
        client.on_wait = client.on_progress = None
        if owned:
            client.close()

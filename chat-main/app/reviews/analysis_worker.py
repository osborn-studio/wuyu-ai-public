"""Build fixed-layout review workbooks from model analysis and source statistics."""
import hashlib
import json
import math
from collections import Counter, defaultdict
from pathlib import Path
import sys

import openpyxl

from .analysis_engine import dianping_sentence_analysis as engine
from .full_analysis import ASSETS, ENGINE, VERSION, AnalysisService, sheets_for, limited_sheet_name
from .workbook import canonical, is_active, seed_stores, star_bucket, validate_archive
from .limited import validate_config
from .llm_analysis import analyse_reviews
from .analysis_engine.platform_filter import PLATFORM_FILTER_VERSION
from .review_sources import RATINGS, file_hash


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def validate_rows(headers, rows, month):
    indexes = {name: headers.index(name) for name in ['评价门店', '评价详情', '星级分', '评价时间', '评价ID']}
    ids = set()
    for index, row in enumerate(rows, 2):
        value = row[indexes['评价ID']]
        ident = str(value).strip() if value is not None else ''
        date = engine.parse_review_date(row[indexes['评价时间']])
        if not ident or ident in ids:
            raise ValueError(f'第 {index} 行评价ID为空或重复，请先核对原始数据。')
        ids.add(ident)
        if not date or date.strftime('%Y-%m') != month:
            raise ValueError(f'第 {index} 行评价时间无效或不属于 {month}，请上传单月数据。')
        if not str(row[indexes['评价门店']] or '').strip():
            raise ValueError(f'第 {index} 行缺少评价门店。')
        try:
            star_bucket(row[indexes['星级分']])
        except ValueError as error:
            raise ValueError(f'第 {index} 行：{error}') from None
    if not rows:
        raise ValueError('原始文件没有评价记录。')
    return indexes


def current_stars(headers, rows, month, mapping):
    indexes = {h: headers.index(h) for h in ['评价门店', '星级分']}
    stores = defaultdict(Counter)
    brands = defaultdict(Counter)
    for row in rows:
        raw = str(row[indexes['评价门店']]).strip()
        brand = engine.brand_from_store(raw)
        region, name = mapping[engine.normalise_name(raw)][1:]
        bucket = star_bucket(row[indexes['星级分']])
        stores[(brand, region, name)][bucket] += 1
        brands[brand][bucket] += 1
    values = [['本月原始评价全量统计', None, None, month, None, '文本为空仍纳入星级；未知区域不推断', None, None],
              ['品牌 / 区域', '门店', '评价', month, '合计评价', '占比', '好评/差评', '○ △ ☓']]
    def append(label, name, brand, counts):
        total = sum(counts.values())
        positive = (counts[0]+counts[1])/total
        high, low = (0.985, 0.945) if '丙店铺' in brand or '丙店铺' in brand else (0.905, 0.795)
        rating = '○' if positive >= high else '△' if positive >= low else '☓'
        for i, star in enumerate(['五星', '四星', '三星', '二星', '一星']):
            values.append([label if i == 0 else None, name if i == 0 else None, star, counts[i],
                           total if i == 0 else None, counts[i]/total,
                           positive if i == 0 else 1-positive if i == 2 else None, rating if i == 0 else None])
    for brand in sorted(brands):
        append(brand, brand+'-全店铺', brand, brands[brand])
        for (b, region, name), counts in sorted(stores.items()):
            if b == brand:
                append(region, name, brand, counts)
    return values, {b: sum(c.values()) for b, c in brands.items()}, len(stores)


def fixed_star_rows(headers, rows, month, mapping, baseline_rows, *, star_snapshot=None):
    index = {h: headers.index(h) for h in ['评价门店', '星级分']}
    stores = defaultdict(Counter)
    brands = defaultdict(Counter)
    locations = {}
    for row in rows if star_snapshot is None else []:
        mapped = mapping[engine.normalise_name(str(row[index['评价门店']]).strip())]
        brand, region, name = mapped
        key = canonical(name)
        bucket = star_bucket(row[index['星级分']])
        stores[key][bucket] += 1
        brands[brand][bucket] += 1
        locations[key] = (brand, region, name)

    if star_snapshot is not None:
        if star_snapshot.get('month') != month:
            raise ValueError('第一步星级结果的月份不一致，请重新生成星级评价。')
        roster = {s['id']: s for s in star_snapshot['stores']}
        for item in star_snapshot['result']['star_counts']:
            store = roster[item['store_id']]
            name, brand, region = store['name'], store['brand'], store['region']
            counts = Counter(dict(enumerate(item['counts'])))
            key = canonical(name)
            stores[key] = counts
            brands[brand].update(counts)
            locations[key] = (brand, region, name)

    values = [list(row[:8]) + [None] * max(0, 8 - len(row)) for row in baseline_rows]
    label = f'{int(month[-2:])}月'
    values[0][3] = values[1][3] = label
    known = set()

    def fill(start, counts, brand):
        total = sum(counts.values())
        positive = (counts[0] + counts[1]) / total if total else 0
        high, low = (0.985, 0.945) if '丙店铺' in brand or '丙店铺' in brand else (0.905, 0.795)
        rating = ('○' if positive >= high else '△' if positive >= low else '☓') if total else None
        for offset in range(5):
            item = values[start + offset]
            item[3] = counts[offset]
            item[4] = total if offset == 0 else None
            item[5] = counts[offset] / total if total else 0
            item[6] = positive if offset == 0 else 1 - positive if offset == 2 and total else None
            item[7] = rating if offset == 0 else None

    for start, row in enumerate(values):
        if row[2] != '五星' or not row[1]:
            continue
        name = str(row[1])
        brand = engine.brand_from_store(name)
        if '全店铺' in name:
            counts = brands.get(brand, Counter())
        else:
            key = canonical(name)
            known.add(key)
            counts = stores.get(key, Counter())
        fill(start, counts, brand)

    for key in sorted(stores.keys() - known):
        brand, region, name = locations[key]
        start = len(values)
        values.extend([[region if offset == 0 else None, name if offset == 0 else None, star,
                        None, None, None, None, None]
                       for offset, star in enumerate(['五星', '四星', '三星', '二星', '一星'])])
        fill(start, stores[key], brand)
    return values, {brand: sum(counts.values()) for brand, counts in brands.items()}, len(stores)


def analyse(directory, *, client=None):
    state = json.loads((directory / 'job.json').read_text(encoding='utf-8'))
    raw = directory / 'input.xlsx'
    if state.get('originals'):
        source = AnalysisService(directory.parent, recover=False).read_import(directory, state)
        if source.counts['anomaly']:
            raise ValueError('原始点评存在异常，请核对来源账本后重新提交。')
        reviews, headers, rows, platform_report = source.reviews, source.headers, source.rows, source.platform_report
    else:
        validate_archive(raw)
        reviews, headers, rows, platform_report = engine.load_reviews(raw, {}, with_filter_report=True)
    _, _, baseline_stars = engine.read_mapping_and_star(ASSETS / 'baseline.xlsx')
    if state.get('star_template'):
        baseline_stars=state['star_template']['values']
    if not baseline_stars:
        raise ValueError('固定基准缺少星级分析。')
    roster = state.get('store_roster')
    known = {canonical(name): store for store in (roster if roster is not None else seed_stores(ASSETS.parent / 'star-template.xlsx'))
             for name in [store['name'], *store.get('aliases', [])]}
    validate_rows(headers, rows, state['month'])
    # IDs are source text, including numeric source IDs, not floating point display values.
    for i, header in enumerate(headers):
        if header in {'评价ID', '门店美团ID'}:
            for row in rows:
                if row[i] is not None:
                    row[i] = str(row[i])
    mapping = {}
    names = {}
    for row in rows:
        name = str(row[headers.index('评价门店')]).strip()
        key = canonical(name)
        known_store = known.get(key)
        names.setdefault(key, name)
        mapping[engine.normalise_name(name)] = (engine.brand_from_store(name),
            known_store['region'] if known_store else '未划分门店', known_store['name'] if known_store else names[key])
    for review in reviews:
        mapped = mapping[engine.normalise_name(review['原始评价门店'])]
        review.update(组织类型=mapped[0], 区域=mapped[1], 门店=mapped[2])
    config = validate_config(state.get('limited_config'), state['month'])
    result, limited_stats, attribution = (analyse_reviews(reviews, config, directory, client=client)
                                          if client is not None else analyse_reviews(reviews, config, directory))
    snapshot = state.get('star_snapshot')
    if (snapshot and platform_report['platform_excluded_count']
            and snapshot.get('metrics', {}).get('platform_filter_version') != PLATFORM_FILTER_VERSION):
        snapshot = None
    if snapshot and snapshot.get('input_sha256') != file_hash(raw):
        raise ValueError('第一步星级结果与当前原始文件不一致，请重新生成星级评价。')
    star_rows = rows
    if roster is not None:
        name_column = headers.index('评价门店')
        star_rows = [row for row in rows if (store := known.get(canonical(str(row[name_column]).strip())))
                     and is_active(store, state['month'])]
    stars, brand_counts, store_count = fixed_star_rows(headers, star_rows, state['month'], mapping, baseline_stars, star_snapshot=snapshot)
    warnings = []
    if platform_report['platform_excluded_count']:
        warnings.append(f'来源筛选：仅保留平台为“点评”的 {len(rows)} 条记录，已排除非点评来源 {platform_report["platform_excluded_count"]} 条；上传原件保留。')
    if config.get('test_only'):
        warnings.append('此报告使用自动测试参数，仅验证流程；限定词尚未由业务确认。')
    if len(reviews) != len(rows):
        warnings.append(f'{len(rows)-len(reviews)} 条空文本评价只参与星级统计。')
    if len(star_rows) != len(rows):
        warnings.append(f'按当前门店维护规则，{len(rows)-len(star_rows)} 条停用、未开放或未登记门店评价未计入星级；点评文本仍参与语义分析。')
    limited_notice = '本月无期间限定产品统计。' if config.get('skip') else ''
    if not config.get('skip') and not result['limited_overall']:
        limited_notice = '本月无相关产品评价。'
    unknown = sorted({value[2] for value in mapping.values() if value[1] == '未划分门店'})
    if unknown:
        warnings.append(f'{len(unknown)} 家门店区域未确认，已纳入点评语义统计并标为未划分门店。'
                        + ('星级表沿用第一步已确认门店的统计口径。' if snapshot else ''))
    result['meta'].update(sync_at=state['sync_time'], month=state['month'], input_count=len(rows),
                          **platform_report,
                          all_brand_counts=brand_counts, store_count=store_count, warnings=warnings,
                          unknown_region_stores=unknown, engine_version=VERSION,
                          limited_mode='recomputed', limited_notice=limited_notice,
                          limited_status='skipped' if config.get('skip') else 'calculated',
                          limited_config=config, limited_stats=limited_stats)
    result['meta']['sheets'] = sheets_for(config)
    result['meta']['limited_sheet_name'] = limited_sheet_name(config)
    if state.get('star_template'):
        result['meta']['star_template_version']=state['star_template']['version']
        result['meta']['star_template_sha256']=state['star_template']['sha256']
    if snapshot:
        star_source = ('local_star_result' if snapshot['metrics'].get('analysis_mode') == 'local_stars'
                       else 'first_step_model_result')
        result['meta'].update(star_source=star_source, star_job_token=snapshot['token'],
                              star_model=snapshot['metrics']['model'])
    elif roster is not None:
        result['meta'].update(star_source='current_store_roster')
    if roster is not None:
        result['meta'].update(star_roster_count=len(roster),star_excluded_count=len(rows)-len(star_rows))
    result['source'] = {'raw_headers': headers, 'raw_rows': rows, 'star_values': stars}
    result['source']['original_rows']={str(r['评价ID']):r['原始行号'] for r in reviews}
    result['mapping'] = mapping
    result['limited_attribution'] = attribution
    result['meta']['resource_sha256'] = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in [ASSETS / 'baseline.xlsx', ENGINE / 'dianping_sentence_analysis.py',
                  Path(__file__), Path(__file__).with_name('limited.py'), Path(__file__).with_name('llm_analysis.py'),
                  Path(__file__).with_name('topic_groups.py'), Path(__file__).with_name('presentation.py'),
                  Path(__file__).with_name('dynamic_counts.py'),
                  ENGINE / 'build_dianping_semantic_split_workbook.mjs', ENGINE / 'apply_dianping_rich_text.mjs',
                  ENGINE / 'platform_filter.py']}
    write_json(directory / 'analysis.json', result)
    write_json(directory / 'metrics.json', result['meta'])


def validate_limited_sheet(wb, data, formulas=None):
    config = data['meta'].get('limited_config') or {}
    if not config or config.get('skip'):
        return 0
    brand = config.get('brand', '示例甲店')
    sheet_name = limited_sheet_name(config)
    sheet = wb[sheet_name]
    if sheet['A1'].value != brand + '｜期间限定产品评价':
        raise ValueError('限定页标题与所选品牌不一致。')
    external = brand not in {'示例甲店', '乙店'}
    detail_name = sheet_name if external else ('甲店差评明细' if brand == '示例甲店' else '乙店差评明细')
    overall = data['limited_overall']
    stores = {row['门店']: row for row in data['limited_store']}
    links = 0

    def check_link(cell, row, store=None):
        nonlocal links
        if not row['差评']:
            return
        from .dynamic_counts import initial_link_location
        formula_cell = formulas[cell.parent.title][cell.coordinate] if formulas is not None else cell
        location = initial_link_location(formula_cell, wb, detail_name, '商品', row['主题'], store)
        if not location:
            raise ValueError('限定页差评缺少原文跳转。')
        target_name, address = location.rsplit('!', 1)
        if target_name.strip("'") != detail_name:
            raise ValueError('限定页差评跳转到错误品牌。')
        target = wb[detail_name]
        index = target[address].row
        name, theme = target.cell(index, 1).value, target.cell(index, 4 if external else 5).value
        ident = str(target.cell(index, 5 if external else 9).value)
        if (store is not None and store != name) or theme != row['主题'] or not any(
                r['品牌'] == brand and r['门店'] == name and r['主题'] == theme and str(r['评价ID']) == ident
                for r in data['negative_details']):
            raise ValueError('限定页差评未匹配对应品牌、门店、主题及评价。')
        links += 1

    for index, row in enumerate(overall, 5):
        if row['品牌'] != brand or [sheet.cell(index, c).value for c in range(1, 6)] != [
                row['主题'], row['好评'], row['中立'], row['差评'], row['评价数']]:
            raise ValueError('限定页品牌汇总与分析结果不一致。')
        check_link(sheet.cell(index, 9), row)
    seen = set()
    for index in range(len(overall) + 9, len(overall) + 9 + len(stores)):
        name = sheet.cell(index, 1).value
        row = stores.get(name)
        if not row or name in seen or row['品牌'] != brand or [sheet.cell(index, c).value for c in range(2, 7)] != [
                row['主题'], row['好评'], row['中立'], row['差评'], row['评价数']]:
            raise ValueError('限定页门店汇总与分析结果不一致。')
        seen.add(name)
        check_link(sheet.cell(index, 10), row, name)
    return links


def excel_text(value):
    """XML readers normalize CRLF/CR to LF; preserve every other character."""
    return value.replace('\r\n', '\n').replace('\r', '\n') if isinstance(value, str) else value


def validate_star_layout(star_sheet, expected_stars):
    """Check every source value after approved regional grouping and merging."""
    from .layout import regional_row_layout

    if star_sheet.max_row != len(expected_stars) or star_sheet.max_column != 8:
        raise ValueError('星级分析行列结构与固定母版不一致。')
    merges = {str(item) for item in star_sheet.merged_cells.ranges}
    if 'F1:H1' not in merges:
        raise ValueError('星级分析首行说明格式与固定样式不一致。')
    template = openpyxl.Workbook()
    try:
        for row in expected_stars:
            template.active.append(row)
        order, regions = regional_row_layout(template.active)
        mapping = {old: new for new, old in enumerate(order, 1)}
        expected_rows = [(list(expected_stars[row-1]) + [None] * 8)[:8] for row in order]
        for key, members in regions.items():
            first = mapping[members[0]['row']]
            last = mapping[members[-1]['row'] + 4]
            if f'A{first}:A{last}' not in merges:
                raise ValueError(f'星级分析区域合并未完整覆盖门店：{key[1]}。')
            label = template.active.cell(members[0]['row'], 1).value
            for row in range(first, last + 1):
                expected_rows[row-1][0] = None
            expected_rows[first-1][0] = str(label if label is not None else key[1])
    finally:
        template.close()
    for index, expected in enumerate(expected_rows, 1):
        actual = [star_sheet.cell(index, column).value for column in range(1, 9)]
        if any(
            not math.isclose(a, b, rel_tol=1e-12, abs_tol=1e-12)
            if isinstance(a, (int, float)) and isinstance(b, (int, float)) and (isinstance(a, float) or isinstance(b, float))
            else a != b
            for a, b in zip(actual, expected)
        ):
            raise ValueError(f'星级分析第 {index} 行与分析结果不一致。')


def validate_result(directory, *, staged=False):
    data = json.loads((directory / 'analysis.json').read_text(encoding='utf-8'))
    output = directory / ('delivery-staged.xlsx' if staged else 'delivery.xlsx')
    wb = openpyxl.load_workbook(output, data_only=True)
    formulas = openpyxl.load_workbook(output, data_only=False)
    try:
        if wb.sheetnames != sheets_for(data['meta'].get('limited_config')):
            raise ValueError('最终工作表名称或顺序不符合已确认格式。')
        expected_stars = data['source'].get('star_values')
        if expected_stars:
            validate_star_layout(wb['星级分析'], expected_stars)
        errors = []
        for sheet in wb:
            for row in sheet:
                errors.extend(f'{sheet.title}!{c.coordinate}' for c in row if c.data_type == 'e')
        if errors:
            raise ValueError('最终工作簿包含错误单元格：'+', '.join(errors[:10]))
        if 'major_brand_summary' in data:
            for brand, prefix in [('示例甲店','甲店'),('乙店','乙店')]:
                sheet = wb[prefix+'评价分析']
                actual = [(r[0].value,r[1].value,*(c.value for c in r[2:6]))
                          for r in sheet.iter_rows(min_row=8,max_col=6) if r[0].value is not None]
                expected = [(r['大类'],r['主题'],r['好评'],r['中立'],r['差评'],r['评价数'])
                            for r in data['major_brand_summary'] if r['品牌']==brand]
                if actual != expected:
                    raise ValueError(prefix+'大主题数量或顺序与本月归组不一致。')
                negatives = [r for r in data['negative_details'] if r['品牌']==brand]
                if sheet['E5'].value != len(negatives) or sheet['G5'].value != len({str(r['评价ID']) for r in negatives}):
                    raise ValueError(prefix+'差评评论数与差评主题关联数不一致。')
        raw = wb['表1']
        if raw.max_row-1 != data['meta']['input_count']:
            raise ValueError('原始评价输出条数不一致。')
        if data['meta'].get('platform_filter_applied'):
            source = data['source']
            platform_column = next(i for i, name in enumerate(source['raw_headers']) if name.strip() == '平台')
            allowed = {'点评', ''} if 'source_import_counts' in data['meta'] else {'点评'}
            if any(str(row[platform_column] or '').strip() not in allowed for row in source['raw_rows']):
                raise ValueError('最终评价表包含非点评来源，未通过平台筛选校验。')
            output_column = next((cell.column for cell in raw[1] if str(cell.value or '').strip() == '平台'), None)
            if output_column is None:
                raise ValueError('最终工作簿缺少“平台”列，无法校验点评来源。')
            if any(str(raw.cell(i+2, output_column).value or '').strip() != str(row[platform_column] or '').strip()
                   for i, row in enumerate(source['raw_rows'])):
                raise ValueError('最终工作簿包含非点评来源。')
            if ('source_import_counts' not in data['meta'] and
                    data['meta']['source_row_count'] != data['meta']['input_count'] + data['meta']['platform_excluded_count']):
                raise ValueError('平台筛选前后条数不一致。')
        if 'source_import_counts' in data['meta']:
            counts = data['meta']['source_import_counts']
            ledger = json.loads((directory / 'source-ledger.json').read_text(encoding='utf-8'))
            if (Counter(r['outcome'] for r in ledger) != Counter(counts)
                    or len(ledger) != data['meta']['source_row_count'] or counts['imported'] != raw.max_row - 1):
                raise ValueError('来源账本与表1记录数不一致。')
            input_headers = data['source']['raw_headers']
            columns = {cell.value: cell.column for cell in raw[1]}
            for header in ('评价详情', *RATINGS):
                if header not in input_headers:
                    continue
                index = input_headers.index(header)
                if header not in columns or any(
                    excel_text(raw.cell(i, columns[header]).value) != excel_text(row[index] if row[index] != '' else None)
                    for i, row in enumerate(data['source']['raw_rows'], 2)
                ):
                    raise ValueError(f'最终工作簿的{header}与来源不一致。')
        id_col = next(c.column for c in raw[1] if c.value == '评价ID')
        original = [row[data['source']['raw_headers'].index('评价ID')] for row in data['source']['raw_rows']]
        if [raw.cell(i+2, id_col).value for i in range(len(original))] != original:
            raise ValueError('最终评价ID与原始文件不一致。')
        if '门店美团ID' in data['source']['raw_headers']:
            column = next(c.column for c in raw[1] if c.value == '门店美团ID')
            source_column = data['source']['raw_headers'].index('门店美团ID')
            if [raw.cell(i+2, column).value for i in range(len(original))] != [r[source_column] for r in data['source']['raw_rows']]:
                raise ValueError('最终门店ID与原始文件不一致。')
        limited = data['meta']['limited_stats']
        if not limited.get('skipped'):
            if limited['candidate_count'] != limited['included_count']+limited['pending_count']+limited['excluded_count']:
                raise ValueError('限定产品归属数量不一致。')
            if sum(limited['star_buckets']) != limited['valid_score_count']:
                raise ValueError('限定产品星级桶数量不一致。')
            for overall in data['limited_overall']:
                for metric in ['好评', '中立', '差评', '评价数']:
                    if overall[metric] != sum(r[metric] for r in data['limited_store'] if r['主题'] == overall['主题']):
                        raise ValueError('期间限定品牌与门店汇总不一致。')
        links = validate_limited_sheet(wb, data, formulas)
        for brand, sheet_name, detail_name in (
            ('示例甲店', '甲店主题汇总', '甲店差评明细'),
            ('乙店', '乙店主题汇总', '乙店差评明细'),
        ):
            sheet = wb[sheet_name]
            actual = {}
            for row in sheet.iter_rows(min_row=5):
                row_brand, category, theme, store = [c.value for c in row[:4]]
                if not row_brand:
                    continue
                if row_brand != brand:
                    raise ValueError(f'{sheet_name} 包含其他品牌门店。')
                key = (category, theme, store)
                if key in actual:
                    raise ValueError(f'{sheet_name} 包含重复主题门店行：{key}。')
                actual[key] = tuple(c.value for c in row[4:9]) + (row[9].value or '',)
                if not row[6].value:
                    continue
                from .dynamic_counts import initial_link_location
                location = initial_link_location(formulas[sheet_name][row[10].coordinate], wb,
                                                 detail_name, category, theme, store)
                if not location:
                    raise ValueError('负面主题缺少差评链接。')
                target_sheet, cell = location.rsplit('!', 1)
                if target_sheet.strip("'") != detail_name:
                    raise ValueError('差评链接指向了其他品牌。')
                target = wb[detail_name]
                target_row = target[cell].row
                vals = [target.cell(target_row, i).value for i in (1, 4, 5)]
                if vals != [store, category, theme]:
                    raise ValueError('差评链接未精确匹配品牌/门店/大类/主题。')
                links += 1
            expected = {
                (r['大类'], r['主题'], r['门店']):
                (r['好评'], r['中立'], r['差评'], r['评价数'], r['差评占比'], r['典型差评'])
                for r in data['store_summary'] if r['品牌'] == brand
            }
            if actual.keys() != expected.keys() or any(
                values[:4] != expected[key][:4]
                or not math.isclose(values[4], expected[key][4], rel_tol=0, abs_tol=1e-9)
                or excel_text(values[5]) != excel_text(expected[key][5])
                for key, values in actual.items()
            ):
                raise ValueError(f'{sheet_name} 与本品牌门店主题汇总不一致。')
        metrics = data['meta']
        metrics.update(validated_sheet_count=len(wb.sheetnames), validated_issue_links=links,
                       output_sha256=file_hash(output))
        write_json(directory / 'metrics.json', metrics)
    finally:
        wb.close()
        formulas.close()


if __name__ == '__main__':
    directory = Path(sys.argv[1])
    try:
        if '--validate' in sys.argv or '--validate-staged' in sys.argv:
            validate_result(directory, staged='--validate-staged' in sys.argv)
        else:
            analyse(directory)
    except Exception as error:
        write_json(directory / 'error.json', {'error': str(error),
                   'failure_kind': getattr(error, 'failure_kind', 'internal'),
                   'retryable': bool(getattr(error, 'retryable', False)),
                   'retry_limit': getattr(error, 'retry_limit', 8),
                   'retry_after': getattr(error, 'retry_after', None)})
        raise

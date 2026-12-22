"""Content-addressed originals and a physical-row reconciliation ledger."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
import hashlib

import openpyxl
from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool

from .analysis_engine import dianping_sentence_analysis as engine
from .analysis_engine.platform_filter import PLATFORM_FILTER_VERSION, PlatformFilter, matching_sheets
from .workbook import ReviewInputError, star_bucket, validate_archive

CHUNK = 1024 * 1024
# Bump when a change affects row eligibility, deduplication or source-to-review mapping.
IMPORT_VERSION = 1
MAX_FILE = 32 * CHUNK
MAX_TOTAL = 128 * CHUNK
MAX_FILES = 16
RATINGS = ('星级分', '口味分', '环境分', '服务分')


def file_hash(path):
    with path.open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


async def stage_uploads(files, staging):
    """Copy the spooled multipart fields in bounded chunks before reserving a job."""
    originals, receipts = {}, []
    total = 0
    try:
        if not 1 <= len(files) <= MAX_FILES:
            raise HTTPException(422, '请上传 1 至 16 份 .xlsx 原始评价文件。')
        for index, upload in enumerate(files, 1):
            location = (upload.filename or '').replace('\\', '/')
            filename = Path(location).name
            if Path(filename).suffix.lower() != '.xlsx':
                raise HTTPException(422, '请上传 .xlsx 原始评价文件。')
            path = staging / f'{index}.xlsx'
            digest = hashlib.sha256()
            size = 0
            with path.open('xb') as target:
                while chunk := await upload.read(CHUNK):
                    size += len(chunk)
                    total += len(chunk)
                    if size > MAX_FILE or total > MAX_TOTAL:
                        raise HTTPException(413, '单份文件不得超过 32MB，合计不得超过 128MB。')
                    digest.update(chunk)
                    await run_in_threadpool(target.write, chunk)
            if not size:
                raise HTTPException(413, '原始文件不能为空。')
            ident = digest.hexdigest()
            if ident not in originals:
                await run_in_threadpool(validate_archive, path)
                originals[ident] = path
            else:
                path.unlink()
            receipts.append({'file_id': ident, 'filename': filename, 'source_location': location,
                             'multipart_position': index, 'size': size})
        return sorted(originals.items()), receipts
    finally:
        for upload in files:
            await upload.close()


@dataclass
class Imported:
    month: str
    headers: list
    rows: list
    reviews: list
    ledger: list
    counts: dict
    platform_report: dict


def import_sources(originals, month=''):
    headers, ledger, entries, months = [], [], [], set()
    platform_counts = Counter()
    platform_applied = False
    excluded_platform = 0
    for file_id, path in originals:
        try:
            book = openpyxl.load_workbook(path, read_only=True, data_only=True, keep_links=False)
        except (OSError, ValueError, KeyError, SyntaxError, openpyxl.utils.exceptions.InvalidFileException):
            raise ReviewInputError('Excel 文件缺少有效工作簿结构，请重新导出 .xlsx。') from None
        try:
            sheets = matching_sheets(book)
            if not sheets:
                raise ReviewInputError('原始文件缺少评价表头。')
            for sheet, start, names in sheets:
                named = [name for name in names if name]
                if len(set(named)) != len(named):
                    raise ReviewInputError(f'工作表 {sheet.title} 存在重复表头。')
                headers.extend(name for name in named if name not in headers)
                platform = PlatformFilter(names)
                platform_applied |= platform.column is not None
                for number, cells in enumerate(sheet.iter_rows(min_row=start + 1), start + 1):
                    if not any(cell.value is not None for cell in cells):
                        continue
                    values = dict.fromkeys(named)
                    values.update((name, engine.json_value(cell.value)) for name, cell in zip(names, cells) if name)
                    ident = str(values.get('评价ID') if values.get('评价ID') is not None else '')
                    text = '' if values.get('评价详情') is None else str(values['评价详情'])
                    ratings = {key: values.get(key) for key in RATINGS if key in names}
                    date = engine.parse_review_date(values.get('评价时间'))
                    row_month = date.strftime('%Y-%m') if date else None
                    location = {'file_id': file_id, 'sheet': sheet.title, 'row': number}
                    item = {**location, 'id': ident, 'text_sha256': hashlib.sha256(text.encode()).hexdigest(),
                            'ratings': ratings}
                    ledger.append(item)
                    accepted = platform.accept([cell.value for cell in cells])
                    if not accepted and str(values.get('平台') or '').strip():
                        excluded_platform += 1
                        item.update(outcome='excluded', reason='platform')
                        continue
                    if row_month:
                        months.add(row_month)
                    issue = None
                    if month and row_month and month != row_month:
                        item.update(outcome='excluded', reason='other_month')
                        continue
                    if not accepted:
                        issue = 'missing_platform'
                    elif any(cell.data_type == 'e' for cell in cells):
                        issue = 'excel_error'
                    elif any(cell.value is not None and (i >= len(names) or not names[i])
                             for i, cell in enumerate(cells)):
                        issue = 'missing_header'
                    elif not ident.strip() or not str(values.get('评价门店') or '').strip() or not date:
                        issue = 'missing_id_store_or_date'
                    else:
                        try:
                            star_bucket(values.get('星级分'))
                        except ValueError:
                            issue = 'invalid_star'
                    item.update(outcome='anomaly' if issue else 'imported',
                                reason=issue or ('text' if text.strip() else 'star_only'))
                    entries.append((item, location, values, text))
                if platform.column is not None:
                    platform_counts.update(platform.counts)
        finally:
            book.close()
    if not month:
        if len(months) != 1:
            raise ReviewInputError('无法确定唯一评价月份，请选择本次导入月份。')
        month = next(iter(months))

    by_id = defaultdict(list)
    for item, location, values, text in entries:
        if item['id'].strip():
            by_id[item['id'].strip()].append((item, location, values, text))
    for matches in by_id.values():
        if len(matches) < 2:
            continue
        first, location, values, text = matches[0]
        signature = (text, first['ratings'], values.get('评价门店'), values.get('评价时间'), values.get('品牌'))
        if any(item['outcome'] == 'anomaly' or
               (body, item['ratings'], row.get('评价门店'), row.get('评价时间'), row.get('品牌')) != signature
               for item, _, row, body in matches):
            for item, _, _, _ in matches:
                item.update(outcome='anomaly', reason='conflicting_id', first_source=location)
        else:
            for item, _, _, _ in matches[1:]:
                item.update(outcome='duplicate', reason='identical_id', first_source=location)

    rows, reviews = [], []
    for item, location, values, text in entries:
        if item['outcome'] != 'imported':
            continue
        # Preserve the legacy table-1 column layout, including additional source columns.
        rows.append([values.get(name) for name in headers])
        if text.strip():
            store = str(values['评价门店']).strip()
            reviews.append({'品牌': engine.brand_from_store(store), '组织类型': '待确认', '区域': '待确认',
                            '门店': store, '原始评价门店': store, '评价时间': str(values['评价时间']),
                            '评分': float(values['星级分']), '评价ID': item['id'], '原始工作表': location['sheet'],
                            '原始评分': item['ratings'], '原始行号': location['row'],
                            '原始文件ID': location['file_id'], '评价原文': text})
    tally = Counter(item['outcome'] for item in ledger)
    counts = {key: tally[key] for key in ('imported', 'excluded', 'duplicate', 'anomaly')}
    report = {'platform_filter_version': PLATFORM_FILTER_VERSION,
              'platform_filter_applied': platform_applied, 'source_row_count': len(ledger),
              'platform_included_count': len(ledger) - excluded_platform,
              'platform_excluded_count': excluded_platform, 'platform_counts': dict(platform_counts),
              'source_import_counts': counts}
    return Imported(month, headers, rows, reviews, ledger, counts, report)


def archived_sources(directory, state):
    originals = [(entry['sha256'], directory / 'originals' / (entry['sha256'] + '.xlsx'))
                 for entry in state['originals']]
    for expected, path in originals:
        if file_hash(path) != expected:
            raise ReviewInputError('归档原件与任务版本不一致，请重新提交。')
    return originals

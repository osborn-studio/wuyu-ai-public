"""One channel policy shared by star counting, model inputs and report exports."""
from collections import Counter

PLATFORM_FILTER_VERSION = '2026.11.09.1'


class PlatformFilter:
    def __init__(self, headers):
        columns = [i for i, name in enumerate(headers) if str(name or '').strip() == '平台']
        if len(columns) > 1:
            raise ValueError('原始表存在重复的“平台”列，无法确定点评来源。')
        self.column = columns[0] if columns else None
        self.source_count = self.included_count = 0
        self.counts = Counter()

    def accept(self, row):
        if not any(value is not None for value in row):
            return False
        self.source_count += 1
        value = row[self.column] if self.column is not None and self.column < len(row) else None
        platform = str(value or '').strip()
        self.counts[platform or '空白'] += 1
        included = self.column is None or platform == '点评'
        self.included_count += int(included)
        return included

    def report(self):
        return {'platform_filter_version': PLATFORM_FILTER_VERSION,
                'platform_filter_applied': self.column is not None,
                'source_row_count': self.source_count,
                'platform_included_count': self.included_count,
                'platform_excluded_count': self.source_count - self.included_count,
                'platform_counts': dict(self.counts) if self.column is not None else {}}


def select_rows(headers, rows, start_row=2, *, sheet=None):
    policy = PlatformFilter(headers)
    selected = []
    for number, row in enumerate(rows, start_row):
        if policy.accept(row):
            selected.append((number, row))
        elif (sheet is not None and policy.column is not None and any(value is not None for value in row)
              and not str(row[policy.column] or '').strip()):
            raise ValueError(f'工作表 {sheet} 第 {number} 行缺少评价平台，无法确定是否为点评。')
    if policy.column is not None and not selected:
        raise ValueError('筛选后没有平台为“点评”的评价记录，请检查上传文件的“平台”列。')
    return selected, policy.report()


REQUIRED_HEADERS = {"评价门店", "评价详情", "星级分", "评价时间", "评价ID"}


def matching_sheets(book):
    matches = []
    for sheet in book.worksheets:
        sheet.reset_dimensions()
        scan = sheet.iter_rows(max_row=30, values_only=True)
        try:
            for number, row in enumerate(scan, 1):
                headers = [str(value).strip() if value is not None else '' for value in row]
                if REQUIRED_HEADERS.issubset(headers):
                    matches.append((sheet, number, headers))
                    break
        finally:
            scan.close()
    return matches


def read_source(source):
    """Select the only review sheet (cover/report tabs are not merged into it)."""
    from io import BytesIO
    import openpyxl

    book = openpyxl.load_workbook(BytesIO(source) if isinstance(source, bytes) else source,
                                  read_only=True, data_only=True, keep_links=False)
    try:
        matches = matching_sheets(book)
        if not matches:
            raise ValueError('原始文件缺少评价表头。')
        if len(matches) > 1:
            names = '、'.join(sheet.title for sheet, _, _ in matches)
            raise ValueError(f'原始文件有多个评价工作表（{names}），请确认并上传单个评价表。')
        sheet, number, headers = matches[0]
        for name in REQUIRED_HEADERS | {'平台'}:
            if headers.count(name) > 1:
                raise ValueError(f'工作表 {sheet.title} 存在重复的“{name}”列。')
        rows, cell_errors = [], {}
        for index, row in enumerate(sheet.iter_rows(min_row=number+1), number+1):
            if any(cell.value is not None for cell in row[len(headers):]):
                raise ValueError(f'工作表 {sheet.title} 第 {index} 行存在无表头数据。')
            errors = [cell.coordinate for cell in row if cell.data_type == 'e']
            if errors:
                cell_errors[index] = '、'.join(errors)
            values = [cell.value for cell in row[:len(headers)]]
            rows.append(values + [None] * (len(headers) - len(values)))
        selected, report = select_rows(headers, rows, number+1, sheet=sheet.title)
        for index, _ in selected:
            if index in cell_errors:
                raise ValueError(f'工作表 {sheet.title} 第 {index} 行存在 Excel 错误单元格（{cell_errors[index]}）。')
        return sheet.title, headers, selected, report
    finally:
        book.close()


def workbook_filter_report(source):
    return read_source(source)[3]

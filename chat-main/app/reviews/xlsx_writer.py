"""Write the approved JS report layout with bounded ranges and shared styles."""
from copy import copy
import json
from pathlib import Path
import re
import sys

from openpyxl import Workbook
from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.cell.text import InlineFont
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils.cell import range_boundaries, get_column_letter
from openpyxl.worksheet.hyperlink import Hyperlink
from openpyxl.worksheet.table import Table, TableStyleInfo


def color(value):
    return str(value).lstrip('#')


def bounds(ws, address):
    if re.fullmatch(r'[A-Z]+:[A-Z]+', address):
        first, last = address.split(':')
        return range_boundaries(f'{first}1:{last}{max(ws.max_row, 1)}')
    return range_boundaries(address)


def apply_format(ws, address, values):
    min_col, min_row, max_col, max_row = bounds(ws, address)
    values = dict(values)
    if 'columnWidth' in values:
        for index in range(min_col, max_col + 1):
            ws.column_dimensions[get_column_letter(index)].width = values['columnWidth']
        values.pop('columnWidth')
    if 'rowHeight' in values:
        for index in range(min_row, max_row + 1):
            ws.row_dimensions[index].height = values['rowHeight']
        values.pop('rowHeight')
    if not values:
        return
    for row in ws.iter_rows(min_row=min_row, max_row=max_row, min_col=min_col, max_col=max_col):
        for cell in row:
            if 'font' in values:
                font = copy(cell.font)
                for key, value in values['font'].items():
                    setattr(font, {'size': 'sz'}.get(key, key), color(value) if key == 'color' else value)
                cell.font = font
            if 'fill' in values:
                cell.fill = PatternFill('solid', fgColor=color(values['fill']))
            alignment = {key: values[key] for key in ['horizontalAlignment', 'verticalAlignment', 'wrapText'] if key in values}
            if alignment:
                updated = copy(cell.alignment)
                for key, value in alignment.items():
                    setattr(updated, {'horizontalAlignment': 'horizontal', 'verticalAlignment': 'vertical'}.get(key, key), value)
                cell.alignment = updated
            if 'numberFormat' in values:
                cell.number_format = values['numberFormat']
            if 'borders' in values:
                border = copy(cell.border)
                for key, value in values['borders'].items():
                    if key == 'insideHorizontal':
                        if cell.row == max_row:
                            continue
                        key = 'bottom'
                    setattr(border, key, Side(style=value['style'], color=color(value['color'])))
                cell.border = border


def rich_text(text, terms):
    usable = sorted({term for term in terms if term and term in text}, key=len, reverse=True)
    if not usable:
        return text
    runs = []
    cursor = 0
    for match in re.finditer('|'.join(map(re.escape, usable)), text):
        if match.start() > cursor:
            runs.append(text[cursor:match.start()])
        runs.append(TextBlock(InlineFont(b=True, color='FFFF0000'), match.group()))
        cursor = match.end()
    if cursor < len(text):
        runs.append(text[cursor:])
    return CellRichText(runs)


def write(plan_path, analysis_path, output):
    plan = json.loads(Path(plan_path).read_text(encoding='utf-8'))
    data = json.loads(Path(analysis_path).read_text(encoding='utf-8'))
    if plan.get('version') != 1:
        raise ValueError('不支持的表格布局版本。')
    workbook = Workbook()
    workbook.remove(workbook.active)
    for layout in plan['sheets']:
        ws = workbook.create_sheet(layout['name'])
        ws.sheet_view.showGridLines = layout['showGridLines']
        ws.freeze_panes = f'A{layout["frozenRows"] + 1}' if layout['frozenRows'] else None
        for operation in layout['operations']:
            kind, address = operation['kind'], operation['address']
            if kind in {'values', 'formulas'}:
                min_col, min_row, _, _ = bounds(ws, address)
                for row_index, row in enumerate(operation['value'], min_row):
                    for col_index, value in enumerate(row, min_col):
                        cell = ws.cell(row_index, col_index)
                        if kind == 'formulas':
                            match = re.fullmatch(r'=HYPERLINK\("#\'([^\']+)\'!([A-Z]+\d+)","([^"]+)"\)', value)
                            if not match:
                                raise ValueError('不支持的表格公式：' + value)
                            sheet, target, label = match.groups()
                            cell.value = label
                            cell.hyperlink = Hyperlink(ref=cell.coordinate, location=f"'{sheet}'!{target}", display=label)
                        else:
                            cell.value = value
                            if isinstance(value, str):
                                cell.data_type = 's'
            elif kind == 'merge':
                ws.merge_cells(address)
            elif kind == 'format':
                value = operation['value']
                for key in reversed(operation['keys']):
                    value = {key: value}
                apply_format(ws, address, value)
            elif kind == 'table':
                table = Table(displayName=operation['name'], ref=address)
                table.tableStyleInfo = TableStyleInfo(name=operation.get('style', 'TableStyleLight9'), showRowStripes=True)
                ws.add_table(table)
            else:
                raise ValueError('不支持的表格操作：' + kind)
    for brand, name in [('示例甲店', '甲店差评明细'), ('乙店', '乙店差评明细')]:
        index = {(str(row['评价ID']), row['门店'], row['大类'], row['主题']): row for row in data['negative_details'] if row['品牌'] == brand}
        ws = workbook[name]
        for row in ws.iter_rows(min_row=5):
            item = index.get((str(row[8].value), row[0].value, row[3].value, row[4].value))
            if item:
                row[7].value = rich_text(item['评价原文'], item.get('高亮词') or [])
    for ws in workbook:
        if ws.title.endswith('期间限定总计'):
            for row in ws.iter_rows(min_row=5):
                original=str(row[2].value or '')
                row[2].value=rich_text(original,str(row[3].value or '').split('、'))
                ws.row_dimensions[row[0].row].height=min(409,max(48,sum(max(1,(len(line)+59)//60) for line in original.split('\n'))*14+8))
    from .presentation import apply as apply_presentation
    apply_presentation(workbook, data)
    from .dynamic_counts import install, cache_values, replace_workbook
    caches = install(workbook, data)
    temporary = Path(output).with_suffix('.writing.xlsx')
    workbook.save(temporary)
    workbook.close()
    cache_values(temporary, caches)
    replace_workbook(temporary, output)
    print(json.dumps({'outputPath': str(output), 'sheets': workbook.sheetnames}, ensure_ascii=False))


if __name__ == '__main__':
    write(*sys.argv[1:4])

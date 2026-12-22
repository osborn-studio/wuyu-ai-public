"""Link editable negative details to summaries; preserve initial formula caches.

The report's JS layout supplies the cells and styles. Only complete, validated
negative assignments may drive these formulas. Cached values are initial source
controls, never a replacement for recalculation in the user's spreadsheet app.
"""
from collections import Counter
from pathlib import Path
import re
import xml.etree.ElementTree as ET
import zipfile

from openpyxl.workbook.properties import CalcProperties
from openpyxl.utils import get_column_letter
from .presentation import parent_theme

NS = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
RN = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'


def quote(value, *, criteria=False):
    value = str(value)
    if criteria:
        value = value.replace('~', '~~').replace('*', '~*').replace('?', '~?')
    return '"' + value.replace('"', '""') + '"'


def key(*parts):
    return ''.join(f'{len(str(p))}:{p}' for p in parts)


def count_expression(detail_name, last, category, theme, store=None):
    rr = lambda col: f"'{detail_name}'!${col}$5:${col}${last}"
    base = f'COUNTIFS({rr("D")},{quote(category,criteria=True)},{rr("E")},{quote(theme,criteria=True)},{rr("I")},"<>"'
    return base + (f',{rr("A")},{quote(store,criteria=True)})' if store is not None else ')')


def link_expression(detail_name, last, category, theme, store=None):
    parts = (category, theme) if store is None else (store, category, theme)
    rr = f"'{detail_name}'!${'M' if store is None else 'L'}$5:${'M' if store is None else 'L'}${last}"
    return (f'IF({count_expression(detail_name,last,category,theme,store)}=0,"",'
            f'HYPERLINK("#\'{detail_name}\'!A"&(MATCH({quote(key(*parts),criteria=True)},{rr},0)+4),"查看差评"))')


def initial_link_location(cell, workbook, detail_name, category, theme, store=None):
    """Validate an initial link without treating a static hyperlink as dynamic.

    Formula semantics are exercised separately in native Excel acceptance.
    This check ties the exact generated expression to an existing source row.
    """
    if cell.hyperlink and cell.hyperlink.location:
        return cell.hyperlink.location
    if cell.data_type != 'f':
        return None
    bounds = re.search(r'\$I\$5:\$I\$(\d+)', cell.value)
    if not bounds:
        return None
    last = int(bounds[1])
    if last < workbook[detail_name].max_row or cell.value != '='+link_expression(detail_name,last,category,theme,store):
        return None
    for row in workbook[detail_name].iter_rows(min_row=5, max_col=9):
        if row[8].value and (row[3].value,row[4].value)==(category,theme) and (store is None or row[0].value==store):
            return f"'{detail_name}'!A{row[0].row}"
    return None


def install(workbook, data):
    if data.get('meta', {}).get('detail_mode') != 'full_negative_assignments':
        return {}
    caches = {}

    def formula(sheet, address, expression, cached):
        cell = sheet[address]
        cell.hyperlink = None
        cell.value = '=' + expression
        caches.setdefault(sheet.title, {})[address] = cached

    for brand, prefix in [('示例甲店', '甲店'), ('乙店', '乙店')]:
        detail_name = prefix + '差评明细'
        details = workbook[detail_name]
        rows = [row for row in details.iter_rows(min_row=5, max_col=11) if row[8].value]
        actual = Counter((row[0].value, row[3].value, row[4].value) for row in rows)
        expected = {(row['门店'], row['大类'], row['主题']): row['差评']
                    for row in data.get('store_summary', []) if row['品牌'] == brand and row['差评']}
        if dict(actual) != expected:
            raise ValueError('完整差评底表与门店汇总不一致：' + brand)
        ids = [(str(row[8].value), row[0].value, row[3].value, row[4].value) for row in rows]
        if len(ids) != len(set(ids)):
            raise ValueError('差评底表存在重复评价主题关联。')
        last = max(105, details.max_row + 100)
        rr = lambda col: f"'{detail_name}'!${col}$5:${col}${last}"
        details['L4'], details['M4'] = '门店主题定位键', '品牌主题定位键'
        details.column_dimensions['L'].hidden = details.column_dimensions['M'].hidden = True
        first_store, first_brand = {}, {}
        major_seen, review_seen = set(), set()
        for row in rows:
            n = row[0].row
            store, category, theme = row[0].value, row[3].value, row[4].value
            # Length-prefix keys avoid delimiter collisions in store/theme names.
            piece = lambda col: f'LEN({col}{n})&":"&{col}{n}'
            formula(details, f'L{n}', f'IF(I{n}="","",{piece("A")}&{piece("D")}&{piece("E")})', key(store,category,theme))
            formula(details, f'M{n}', f'IF(I{n}="","",{piece("D")}&{piece("E")})', key(category,theme))
            first_store.setdefault((store, category, theme), n)
            first_brand.setdefault((category, theme), n)
            if 'major_brand_summary' in data:
                parent = parent_theme(theme,brand,category,data.get('parent_topic_groups', []))
                details[f'N{n}'] = parent
                ident = (row[8].value, store, category, parent)
                expression = (f'IF(I{n}="","",IF(COUNTIFS($I$5:I{n},I{n},$A$5:A{n},A{n},'
                              f'$D$5:D{n},D{n},$N$5:N{n},N{n})=1,1,0))')
                formula(details,f'O{n}',expression,0 if ident in major_seen else 1)
                major_seen.add(ident)
                formula(details,f'P{n}',f'IF(I{n}="","",{piece("D")}&{piece("N")})',key(category,parent))
                review_key = str(row[8].value)
                formula(details,f'Q{n}',f'IF(I{n}="","",IF(COUNTIF($I$5:I{n},I{n})=1,1,0))',
                        0 if review_key in review_seen else 1)
                review_seen.add(review_key)
        if 'major_brand_summary' in data:
            for col,title in [('N','大主题'),('O','大主题去重差评'),('P','大主题定位键'),('Q','文本差评评论去重')]:
                details[col+'4'] = title
                details.column_dimensions[col].hidden = True

        def count(category, theme, store=None):
            return count_expression(detail_name,last,category,theme,store)

        def link(sheet, address, category, theme, store=None):
            parts = (category, theme) if store is None else (store, category, theme)
            target = first_brand.get(parts) if store is None else first_store.get(parts)
            expression = link_expression(detail_name,last,category,theme,store)
            formula(sheet, address, expression, '查看差评' if target is not None else '')

        def counts(sheet, row, negative_col, total_col, ratio_col, category, theme, store=None):
            number = sum(n for (s,c,t),n in actual.items() if (c,t)==(category,theme) and (store is None or s==store))
            total = float(sheet[f'{total_col}{row}'].value or 0)
            formula(sheet, f'{negative_col}{row}', count(category,theme,store), number)
            # Revoked negative assignments become neutral; the denominator stays fixed.
            from openpyxl.utils.cell import column_index_from_string, get_column_letter
            start = get_column_letter(column_index_from_string(negative_col)-2)
            neutral = get_column_letter(column_index_from_string(negative_col)-1)
            neutral_value = float(sheet[f'{neutral}{row}'].value or 0)
            formula(sheet, f'{neutral}{row}', f'{neutral_value+number}-{negative_col}{row}', neutral_value)
            formula(sheet, f'{total_col}{row}', f'SUM({start}{row}:{negative_col}{row})', total)
            formula(sheet, f'{ratio_col}{row}', f'IF({total_col}{row}=0,0,{negative_col}{row}/{total_col}{row})', number/total if total else 0)

        main = workbook[prefix+'评价分析']
        formula(main, 'E5', f'COUNTIF({rr("I")},"<>")', len(rows))
        if 'major_brand_summary' in data:
            formula(main,'G5',f'SUM({rr("Q")})',len(review_seen))
            denominator = main['A5'].value or 0
            formula(main,'H5','IF(A5=0,0,G5/A5)',len(review_seen)/denominator if denominator else 0)
        for row in list(main.iter_rows(min_row=8, max_col=10)):
            if row[0].value is None or row[1].value is None:
                continue
            n, category, theme = row[0].row, row[0].value, row[1].value
            if 'major_brand_summary' in data:
                negative = float(main[f'E{n}'].value or 0)
                neutral = float(main[f'D{n}'].value or 0)
                total = float(main[f'F{n}'].value or 0)
                expression = f'SUMIFS({rr("O")},{rr("D")},{quote(category,criteria=True)},{rr("N")},{quote(theme,criteria=True)})'
                formula(main,f'E{n}',expression,negative)
                formula(main,f'D{n}',f'{neutral+negative}-E{n}',neutral)
                formula(main,f'F{n}',f'SUM(C{n}:E{n})',total)
                formula(main,f'G{n}',f'IF(F{n}=0,0,E{n}/F{n})',negative/total if total else 0)
                formula(main,f'J{n}',f'IF(E{n}=0,"",HYPERLINK("#\'{detail_name}\'!A"&(MATCH({quote(key(category,theme),criteria=True)},{rr("P")},0)+4),"查看差评"))',
                        '查看差评' if negative else '')
            else:
                counts(main,n,'E','F','G',category,theme)
                link(main,f'J{n}',category,theme)
        for name, problem in [(prefix+'主题汇总',False),(prefix+'问题主题门店',True),(prefix+'门店汇总',True)]:
            if name not in workbook:
                continue
            sheet = workbook[name]
            for row in list(sheet.iter_rows(min_row=5, max_col=11)):
                store = row[3 if problem else 0].value
                if not store:
                    continue
                n, category, theme = row[0].row, row[1].value, row[2].value
                counts(sheet,n,*('G','H','I') if problem else ('F','G','H'),category,theme,store)
                link(sheet,f'{"K" if problem else "J"}{n}',category,theme,store)
        config = data.get('meta',{}).get('limited_config') or {}
        limited_name = data.get('meta',{}).get('limited_sheet_name', '甲店期间限定')
        if config.get('brand','示例甲店') == brand and limited_name in workbook:
            sheet = workbook[limited_name]
            for n in range(5,5+len(data.get('limited_overall',[]))):
                theme = sheet.cell(n,1).value
                counts(sheet,n,'D','E','F','商品',theme)
                link(sheet,f'I{n}','商品',theme)
            start = len(data.get('limited_overall',[]))+9
            for n in range(start,start+len(data.get('limited_store',[]))):
                store, theme = sheet.cell(n,1).value,sheet.cell(n,2).value
                counts(sheet,n,'E','F','G','商品',theme,store)
                link(sheet,f'J{n}','商品',theme,store)
        labels = {item['id']:item for item in data.get('review_sentiments',[]) if item['brand']==brand}
        for name,header_row,id_header,is_limited in [('表1',1,'评价ID',False),(prefix+'期间限定总计',4,'评价ID',True)]:
            if name not in workbook or not labels:
                continue
            sheet = workbook[name]
            if is_limited:
                sheet['A2'] = '按本月确认词检索、评价ID去重；保留原文，复用本次产品语义结果显示评价属性，按星级模板门店顺序排列。'
            headers = {cell.value:cell.column for cell in sheet[header_row] if cell.value}
            id_col = headers.get(id_header)
            if id_col is None:
                continue
            label_col = headers.get('评价属性') or max(headers.values(),default=0)+1
            sheet.cell(header_row,label_col,'评价属性')
            sheet.column_dimensions[get_column_letter(label_col)].width = 16
            from copy import copy
            from openpyxl.worksheet.table import TableColumn
            sheet.cell(header_row,label_col)._style = copy(sheet.cell(header_row,label_col-1)._style)
            for table in sheet.tables.values():
                if not table.tableColumns:
                    table._initialise_columns()
                    for entry in table.tableColumns:
                        entry.name = str(sheet.cell(header_row,entry.id).value)
                if not any(column.name == '评价属性' for column in table.tableColumns):
                    table.tableColumns.append(TableColumn(id=label_col,name='评价属性'))
                table.ref = f'A{header_row}:{get_column_letter(label_col)}{sheet.max_row}'
                if table.autoFilter:
                    table.autoFilter.ref = table.ref
            for n in range(header_row+1,sheet.max_row+1):
                ident = str(sheet.cell(n,id_col).value)
                item = labels.get(ident)
                if not item:
                    continue
                value = item['limited_sentiment' if is_limited else 'sentiment']
                if value == '差评':
                    expression = f'COUNTIF({rr("I")},{quote(ident,criteria=True)})'
                    if is_limited:
                        theme = '期间限定-'+str(config.get('product',''))
                        expression = f'COUNTIFS({rr("I")},{quote(ident,criteria=True)},{rr("E")},{quote(theme,criteria=True)})'
                    formula(sheet,f'{get_column_letter(label_col)}{n}',f'IF({expression}>0,"差评","中立")','差评')
                else:
                    sheet.cell(n,label_col,value)
    workbook.calculation = CalcProperties(fullCalcOnLoad=True, forceFullCalc=True)
    return caches


def cache_values(path, caches):
    """Keep formula XML and its independently controlled initial values together."""
    if not caches:
        return
    path = Path(path)
    q = lambda name: '{'+NS+'}'+name
    with zipfile.ZipFile(path) as source:
        files = {name:source.read(name) for name in source.namelist()}
    book = ET.fromstring(files['xl/workbook.xml'])
    rels = ET.fromstring(files['xl/_rels/workbook.xml.rels'])
    targets = {r.get('Id'):r.get('Target') for r in rels}
    for sheet in book.find(q('sheets')):
        values = caches.get(sheet.get('name'))
        if not values:
            continue
        target = targets[sheet.get('{'+RN+'}id')]
        name = 'xl/'+target.lstrip('/').removeprefix('xl/')
        root = ET.fromstring(files[name])
        found = set()
        for cell in root.iter(q('c')):
            address = cell.get('r')
            if address not in values:
                continue
            assert cell.find(q('f')) is not None
            cached = values[address]
            value = cell.find(q('v'))
            if value is None:
                value = ET.SubElement(cell,q('v'))
            value.text = str(cached)
            if isinstance(cached,str):
                cell.set('t','str')
            else:
                cell.attrib.pop('t',None)
            found.add(address)
        if found != values.keys():
            raise ValueError('公式缓存单元格缺失。')
        files[name] = ET.tostring(root,encoding='utf-8',xml_declaration=True)
    temp = path.with_suffix('.cached.xlsx')
    with zipfile.ZipFile(temp,'w',zipfile.ZIP_DEFLATED) as target:
        for name,value in files.items():
            target.writestr(name,value)
    replace_workbook(temp, path)


def replace_workbook(source, destination):
    """A newly closed XLSX may still be held briefly on Windows."""
    import time
    for retry in range(7):
        try:
            source.replace(destination)
            return
        except PermissionError:
            if retry == 6:
                raise
            time.sleep(0.05 * 2**retry)

"""Keep source-level detail while presenting model-authored parent topics."""
from collections import defaultdict
from copy import copy

from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import TableColumn


def parent_theme(theme, brand=None, category=None, groups=()):
    # The model supplies both levels. Do not guess products from a keyword list.
    for group in groups:
        if (group['brand'], group['category'], group['theme']) == (brand, category, theme):
            return group['parent']
    return str(theme).split(' / ', 1)[0].strip()


def presentation_data(rows, reviews, engine):
    groups = {}
    for row in rows:
        key = row['品牌'], row['大类'], row['主题']
        groups[key] = {'brand': key[0], 'category': key[1], 'theme': key[2],
                       'parent': row.get('大主题') or parent_theme(row['主题']),
                       'order': row.get('大主题顺序', 10000)}
    major = [{**row, '主题':groups[(row['品牌'], row['大类'], row['主题'])]['parent']} for row in rows]
    major = engine.aggregate_review_topics(major)
    summary = engine.summarise(major,['品牌','大类','主题'])
    order = {(g['brand'], g['category'], g['parent']): g['order'] for g in groups.values()}
    category_order = {'商品': 0, '环境': 1, '服务': 2, '其他': 3}
    summary.sort(key=lambda r: (r['品牌'], category_order.get(r['大类'], 4),
                               order[(r['品牌'], r['大类'], r['主题'])], r['主题']))
    by_id = defaultdict(list)
    limited = defaultdict(list)
    for row in rows:
        by_id[(row['品牌'],str(row['评价ID']))].append(row['极性'])
        if row.get('期间限定'):
            limited[(row['品牌'],str(row['评价ID']))].append(row['极性'])
    def label(values):
        return '差评' if '差评' in values else '好评' if '好评' in values else '中立' if values else '未分析'
    return {
        'major_brand_summary': summary,
        'parent_topic_groups': list(groups.values()),
        'review_sentiments':[{'brand':r['品牌'],'id':str(r['评价ID']),
                              'sentiment':label(by_id[(r['品牌'],str(r['评价ID']))]),
                              'limited_sentiment':label(limited[(r['品牌'],str(r['评价ID']))])} for r in reviews],
    }


def apply(workbook, data):
    """Apply presentation before installing formulas so cached values agree."""
    if 'major_brand_summary' not in data:
        return
    for brand,prefix in [('示例甲店','甲店'),('乙店','乙店')]:
        ws = workbook[prefix+'评价分析']
        ws['A2'] = '同一评论在同一大主题仅计一次，负面优先；跨主题可分别计数。撤销差评转中立，主题总数不变。星级按原评分统计。'
        ws['A4'], ws['E4'], ws['B7'] = '有文本评价', '差评主题关联数', '大主题'
        for address, text in [('G4', '文本差评评论数'), ('H4', '文本差评占比')]:
            ws[address] = text
            ws[address]._style = copy(ws['E4']._style)
        for address in ('G5', 'H5'):
            ws[address]._style = copy(ws['E5']._style)
        ws['H5'].number_format = '0.0%'
        ws['F7'] = '主题评论数'
        ws['H7'], ws['I7'] = '典型好评（节选）', '典型差评（节选）'
        ws.row_dimensions[4].height = 34
        styles = [copy(ws.cell(8,col)._style) for col in range(1,11)]
        rows = [row for row in data['major_brand_summary'] if row['品牌'] == brand]
        if ws.max_row >= 8:
            ws.delete_rows(8,ws.max_row-7)
        for index,item in enumerate(rows,8):
            def excerpt(value):
                text = str(value or '').replace('\r',' ').replace('\n',' ')
                return text[:64]+'…' if len(text)>64 else text
            values = [item['大类'],item['主题'],item['好评'],item['中立'],item['差评'],item['评价数'],
                      item['差评占比'],excerpt(item.get('典型好评')),excerpt(item.get('典型差评')),'']
            ws.row_dimensions[index].height = 56
            for col,value in enumerate(values,1):
                cell = ws.cell(index,col,value)
                if isinstance(value,str):
                    cell.data_type='s'
                cell._style = copy(styles[col-1])
        for table in ws.tables.values():
            table.ref = f'A7:J{max(8,len(rows)+7)}'
            if table.autoFilter:
                table.autoFilter.ref = table.ref
            if table.tableColumns:
                table.tableColumns[1].name = '大主题'
                table.tableColumns[5].name = '主题评论数'
                table.tableColumns[7].name = '典型好评（节选）'
                table.tableColumns[8].name = '典型差评（节选）'
        for name in [prefix+'主题汇总',prefix+'门店汇总',prefix+'问题主题门店']:
            if name not in workbook:
                continue
            detail = workbook[name]
            # Keep the fine-topic column addresses used by existing links.
            col = max(cell.column for cell in detail[4] if cell.value)+1
            detail.cell(4,col,'大主题')
            detail.cell(4,col)._style=copy(detail.cell(4,3)._style)
            detail.column_dimensions[detail.cell(4,col).column_letter].width = 22
            for table in detail.tables.values():
                if not table.tableColumns:
                    table._initialise_columns()
                    for entry in table.tableColumns:
                        entry.name = str(detail.cell(4,entry.id).value)
                table.tableColumns.append(TableColumn(id=col,name='大主题'))
                table.ref = f'A4:{get_column_letter(col)}{max(5,detail.max_row)}'
                if table.autoFilter:
                    table.autoFilter.ref = table.ref
            for row in range(5,detail.max_row+1):
                theme = detail.cell(row,3).value
                if theme:
                    detail.cell(row,col,parent_theme(theme,brand,detail.cell(row,2).value,data.get('parent_topic_groups', [])))
                    detail.cell(row,col)._style=copy(detail.cell(row,3)._style)
        workbook[prefix+'差评明细']['A2'] = '每行是一条评价与细分主题的差评关联。撤销该行后差评转中立，总评论数不变；同一大主题仍有其他差评关联时，主表仍计为差评。原文保留在表1。'
    # Source rows without semantic evidence remain explicit, including empty text.
    raw = workbook['表1']
    headers = {cell.value: cell.column for cell in raw[1] if cell.value}
    if '评价ID' in headers:
        col = headers.get('评价属性') or max(headers.values())+1
        raw.cell(1,col,'评价属性')
        labels = {item['id']: item['sentiment'] for item in data.get('review_sentiments', [])}
        for row in range(2,raw.max_row+1):
            raw.cell(row,col,labels.get(str(raw.cell(row,headers['评价ID']).value),'未分析'))

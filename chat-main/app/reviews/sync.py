"""Synchronize roster rows without reserializing historical worksheet cells."""
from copy import deepcopy
from datetime import date
from pathlib import Path
import re
import xml.etree.ElementTree as ET
from zipfile import ZipFile

import openpyxl
from openpyxl.utils import get_column_letter as col
from openpyxl.utils.datetime import to_excel

from .workbook import N, ReviewInputError, canonical, groups, month_columns, tag, worksheet_part


XML_PREFIX = r'(?:[A-Za-z_][\w.-]*:)?'


def insert_before_close(xml, element, content):
    # Preserve existing worksheet XML bytes; appended nodes carry their own
    # namespace declarations, including when the source uses an explicit prefix.
    pattern = rf'</{XML_PREFIX}{element}\s*>'
    result, count = re.subn(pattern, lambda match: content + match[0], xml, count=1)
    if count != 1:
        raise ReviewInputError('模板工作表缺少必要结构：' + element)
    return result


def merge_xml(ref):
    return ET.tostring(ET.Element(tag('mergeCell'), {'ref': ref}), encoding='unicode')


def append_blank_month(source,output,month):
    """Restore a missing trailing month, copying layout but never old counts."""
    if Path(source).resolve()==Path(output).resolve():raise ReviewInputError('不能覆盖上传原文件。')
    wb=openpyxl.load_workbook(source)
    try:
        sheet=wb.active;months=month_columns(sheet)
        if not months or month<=max(months):raise ReviewInputError('仅能补齐末尾缺失的所选月份；其他历史月份须保留。')
        last=max(months.values());target=last+6
        with ZipFile(source) as archive:
            infos=archive.infolist();parts={i.filename:archive.read(i) for i in infos};comment=archive.comment
        sheet_part=worksheet_part(parts)
        xml=parts[sheet_part].decode('utf-8');tree=ET.fromstring(xml)
        additions={}
        year,number=map(int,month.split('-'))
        anchor=int(to_excel(date(year+1,1,1) if number==12 else date(year,number+1,1)))
        headings=[f'{number}月','合计评价','占比','好评/差评','○ △ ☓']
        for row in tree.find('x:sheetData',N):
            r=int(row.get('r'));cells={c.get('r'):c for c in row};new=[]
            for offset in range(5):
                donor=cells.get(f'{col(last+offset)}{r}')
                cell=ET.Element(tag('c'),{'r':f'{col(target+offset)}{r}'})
                if donor is not None and donor.get('s') is not None:cell.set('s',donor.get('s'))
                if r==1 and offset==0:ET.SubElement(cell,tag('v')).text=str(anchor)
                elif r==2:
                    cell.set('t','inlineStr');ET.SubElement(ET.SubElement(cell,tag('is')),tag('t')).text=headings[offset]
                new.append(ET.tostring(cell,encoding='unicode'))
            additions[r]=''.join(new)
        xml=re.sub(rf'(<{XML_PREFIX}row\b[^>]*\br="(\d+)"[^>]*>)(.*?)(</{XML_PREFIX}row\s*>)',
                   lambda m:m[1]+m[3]+additions.get(int(m[2]),'')+m[4],xml,flags=re.DOTALL)
        new_merges=[]
        for merged in tree.find('x:mergeCells',N):
            c1,r1,c2,r2=openpyxl.utils.cell.range_boundaries(merged.get('ref'))
            if last<=c1<=c2<=last+4:new_merges.append(f'{col(c1+6)}{r1}:{col(c2+6)}{r2}')
        xml=insert_before_close(xml,'mergeCells',''.join(merge_xml(ref) for ref in new_merges))
        xml=re.sub(rf'(<{XML_PREFIX}mergeCells\b[^>]*\bcount=")(\d+)(")',lambda m:m[1]+str(int(m[2])+len(new_merges))+m[3],xml,count=1)
        xml=re.sub(rf'(<{XML_PREFIX}dimension\b[^>]*\bref=")[^"]+("[^>]*/>)',lambda m:m[1]+f'A1:{col(target+4)}{sheet.max_row}'+m[2],xml,count=1)
        widths=[]
        for offset in range(6):
            for column in tree.find('x:cols',N):
                if int(column.get('min'))<=last+offset<=int(column.get('max')):
                    copied=deepcopy(column);copied.set('min',str(target+offset));copied.set('max',str(target+offset))
                    widths.append(ET.tostring(copied,encoding='unicode'));break
        xml=insert_before_close(xml,'cols',''.join(widths))
        parts[sheet_part]=xml.encode('utf-8')
        with ZipFile(output,'w') as archive:
            archive.comment=comment
            for info in infos:archive.writestr(info,parts[info.filename])
    finally:wb.close()


def sync_workbook(source, output, stores, regions, *, renames=None):
    """Write a separate template version, including future stores as blank rows."""
    if Path(source).resolve() == Path(output).resolve():
        raise ReviewInputError('同步工作簿不能覆盖原底表。')
    wb = openpyxl.load_workbook(source)
    try:
        if wb.sheetnames != ['星级分析']:
            raise ReviewInputError('固定模板只能包含星级分析工作表。')
        sheet = wb.active
        existing = groups(sheet)
        months = month_columns(sheet)
        with ZipFile(source) as archive:
            infos = archive.infolist()
            parts = {info.filename: archive.read(info) for info in infos}
            comment = archive.comment
        sheet_part = worksheet_part(parts)
        xml = parts[sheet_part].decode('utf-8')
        tree = ET.fromstring(xml)
        rows = {int(row.get('r')): row for row in tree.find('x:sheetData', N)}
        names = {canonical(g['name']) for g in existing if not g['summary']}
        end = sheet.max_row
        additions = []
        merges = []
        roster = {canonical(s['name']): s for s in stores}
        renames = {canonical(old): canonical(new) for old, new in (renames or {}).items()}
        replaced_rows = {}
        for group in existing:
            if group['summary']:
                continue
            old_key = canonical(group['name'])
            store = roster.get(renames.get(old_key, old_key))
            if store and store['name'] == group['name'] and store['region'] == group['region']:
                continue
            if any(cell.value is not None for row in sheet.iter_rows(
                    min_row=group['row'], max_row=group['row'] + 4, min_col=4) for cell in row) or (
                    store and store.get('locked')):
                raise ReviewInputError('不能移除或修改已有历史数据的门店，请保留归档记录：' + group['name'])
            if store:
                row = deepcopy(rows[group['row']])
                for column, value in [('A', store['region']), ('B', store['name'])]:
                    address = column + str(group['row'])
                    cell = next((c for c in row if c.get('r') == address), None)
                    if cell is None:
                        cell = ET.SubElement(row, tag('c'), {'r': address})
                    for child in list(cell):
                        cell.remove(child)
                    cell.set('t', 'inlineStr')
                    ET.SubElement(ET.SubElement(cell, tag('is')), tag('t')).text = value
                row[:] = sorted(row, key=lambda c: openpyxl.utils.cell.column_index_from_string(
                    re.match(r'[A-Z]+', c.get('r'))[0]))
                replaced_rows[group['row']] = ET.tostring(row, encoding='unicode')
                names.discard(old_key)
                names.add(canonical(store['name']))
                continue
            for number in range(group['row'], group['row'] + 5):
                row = deepcopy(rows[number])
                for cell in row:
                    # Preserve region headings, which may also classify later stores.
                    if re.match(r'[A-Z]+', cell.get('r'))[0] == 'A':
                        continue
                    cell.attrib.pop('t', None)
                    for child in list(cell):
                        cell.remove(child)
                replaced_rows[number] = ET.tostring(row, encoding='unicode')

        def append_block(item, summary=False):
            nonlocal end
            candidates = [g for g in existing if g['summary'] == summary]
            donor = min(candidates, key=lambda g: (
                g['brand'] != item['brand'], g['region'] != item.get('region')))
            start = end + 1
            end += 5
            for offset, star in enumerate(['五星', '四星', '三星', '二星', '一星']):
                row = deepcopy(rows[donor['row'] + offset])
                row.set('r', str(start + offset))
                for cell in row:
                    column = re.match(r'[A-Z]+', cell.get('r'))[0]
                    cell.set('r', column + str(start + offset))
                    cell.attrib.pop('t', None)
                    for child in list(cell):
                        cell.remove(child)
                values = {'C': star}
                if offset == 0:
                    values.update(A='平均' if summary else item['region'], B=item['name'])
                for column, value in values.items():
                    address = column + str(start + offset)
                    cell = next((c for c in row if c.get('r') == address), None)
                    if cell is None:
                        cell = ET.SubElement(row, tag('c'), {'r': address})
                    cell.set('t', 'inlineStr')
                    ET.SubElement(ET.SubElement(cell, tag('is')), tag('t')).text = value
                row[:] = sorted(row, key=lambda c: openpyxl.utils.cell.column_index_from_string(
                    re.match(r'[A-Z]+', c.get('r'))[0]))
                additions.append(ET.tostring(row, encoding='unicode'))
            merges.extend([f'A{start}:A{end}', f'B{start}:B{end}'])
            for column in months.values():
                merges.extend([f'{col(column+1)}{start}:{col(column+1)}{end}',
                               f'{col(column+4)}{start}:{col(column+4)}{end}',
                               f'{col(column+3)}{start}:{col(column+3)}{start+1}',
                               f'{col(column+3)}{start+2}:{col(column+3)}{end}'])

        for store in stores:
            if not store.get('deleted') and canonical(store['name']) not in names:
                append_block(store)
                names.add(canonical(store['name']))
        summaries = {g['name'] for g in existing if g['summary']}
        for region in regions:
            if (region['name'] not in summaries and region.get('brand') and
                    region['name'].startswith(region['brand'])):
                append_block(region, summary=True)
                summaries.add(region['name'])
        if replaced_rows:
            xml = re.sub(rf'<{XML_PREFIX}row\b[^>]*\br="(\d+)"[^>]*>.*?</{XML_PREFIX}row\s*>',
                         lambda m: replaced_rows.get(int(m[1]), m[0]), xml, flags=re.DOTALL)
        if additions:
            xml = insert_before_close(xml, 'sheetData', ''.join(additions))
            xml = re.sub(rf'(<{XML_PREFIX}dimension\b[^>]*\bref=")[^"]+("[^>]*/>)',
                         lambda m: m[1] + f'A1:{col(sheet.max_column)}{end}' + m[2], xml, count=1)
            merge_text = ''.join(merge_xml(ref) for ref in merges)
            xml = insert_before_close(xml, 'mergeCells', merge_text)
            xml = re.sub(rf'(<{XML_PREFIX}mergeCells\b[^>]*\bcount=")(\d+)(")',
                         lambda m: m[1] + str(int(m[2]) + len(merges)) + m[3], xml, count=1)
        parts[sheet_part] = xml.encode('utf-8')
        with ZipFile(output, 'w') as archive:
            archive.comment = comment
            for info in infos:
                original_attrs = info.external_attr
                archive.writestr(info, parts[info.filename])
                info.external_attr = original_attrs
    finally:
        wb.close()

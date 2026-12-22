"""Read raw reviews; patch only the selected month/new rows in template OOXML.

No workbook-wide reserialization: old cells, styles, cached values and package
parts remain untouched. New formulas include deterministic cached results.
"""
from __future__ import annotations

import math
import posixpath
import re
import unicodedata
from collections import Counter
from copy import deepcopy
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED, BadZipFile
import xml.etree.ElementTree as ET

import openpyxl
from .analysis_engine.platform_filter import PlatformFilter
from openpyxl.utils import get_column_letter as col
from openpyxl.utils.cell import column_index_from_string
from openpyxl.utils.datetime import from_excel, to_excel

NS = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
ET.register_namespace('', NS)
N = {'x': NS}
def tag(s): return '{'+NS+'}'+s


def worksheet_part(parts):
    """Resolve the named worksheet through OOXML package relationships."""
    workbook = ET.fromstring(parts['xl/workbook.xml'])
    sheets = workbook.find('x:sheets', N)
    if sheets is None or len(sheets) != 1 or sheets[0].get('name') != '星级分析':
        raise ReviewInputError('固定模板只能包含星级分析工作表。')
    ident = sheets[0].get('{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id')
    relationships = ET.fromstring(parts['xl/_rels/workbook.xml.rels'])
    for relationship in relationships:
        if relationship.get('Id') == ident:
            if (relationship.get('TargetMode') == 'External'
                    or not relationship.get('Type', '').endswith('/worksheet')):
                break
            target = relationship.get('Target', '')
            path = posixpath.normpath(target.lstrip('/') if target.startswith('/') else posixpath.join('xl', target))
            if path in parts:
                return path
            break
    raise ReviewInputError('模板缺少有效的星级分析工作表部件。')


def register_worksheet_namespaces(namespaces):
    prefixes = {prefix for prefix, _ in namespaces}
    for prefix, uri in namespaces:
        if re.fullmatch(r'ns\d+', prefix):
            # ElementTree reserves nsN; select a nonconflicting output alias,
            # keeping the original declaration for mc:Ignorable below.
            prefix = 'compat_' + prefix
            while prefix in prefixes:
                prefix += '_'
        ET.register_namespace(prefix, uri)


def serialize_worksheet(tree, namespaces):
    """Retain namespace declarations also referenced only by mc:Ignorable."""
    register_worksheet_namespaces(namespaces)
    serialized = ET.tostring(tree, encoding='utf-8', xml_declaration=True).decode('utf-8')
    opening = re.search(r'<(?:[A-Za-z_][\w.-]*:)?worksheet\b[^>]*>', serialized)[0]
    missing = ''.join(f' xmlns:{p}="{uri}"' for p, uri in namespaces if p and f'xmlns:{p}=' not in opening)
    return serialized.replace(opening, opening[:-1] + missing + '>', 1).encode('utf-8')

BRANDS = ('示例甲店', '乙店', '丙店铺')
REGIONS = ('示例甲店区域1', '示例甲店区域2', '示例甲店区域3', '示例甲店区域4', '乙店', '丙店铺', '未划分门店')
PAIRS = []


class ReviewInputError(ValueError):
    def __init__(self, message, report=None):
        super().__init__(message)
        self.report = report or {}


def normalize(name):
    text = unicodedata.normalize('NFKC', str(name or '')).strip()
    text = text.replace('乙店连锁','乙店')
    return re.sub(r'[\s·•・]', '', text).lower()


# 宁波万象城店与宁波万象汇店为两家独立门店，禁止作为别名合并。
# 未登记的门店由 read_counts 列入网页排除提醒，不借用近似门店归属。
ALIASES = {normalize(a):normalize(b) for a,b in PAIRS}


def canonical(name):
    key = normalize(name)
    return ALIASES.get(key,key)


def valid_month(value):
    if not isinstance(value,str) or not re.fullmatch(r'20\d{2}-(0[1-9]|1[0-2])',value):
        raise ReviewInputError('月份必须为 YYYY-MM，例如 2026-09。')
    return value


def star_bucket(score):
    if score is None or isinstance(score,bool): raise ValueError('无效星级分')
    try: number = float(score)
    except (ValueError,TypeError): raise ValueError('无效星级分') from None
    if not math.isfinite(number) or not 0<number<=5: raise ValueError('星级分须大于0且不超过5')
    return 0 if number==5 else 5-max(1,int(number))


def validate_archive(path):
    try:
        with ZipFile(path) as z:
            infos=z.infolist()
            if len(infos)>2000 or sum(x.file_size for x in infos)>128*1024*1024:
                raise ReviewInputError('Excel 解压内容过大，请拆分文件。')
            if len({x.filename for x in infos})!=len(infos):raise ReviewInputError('Excel ZIP存在重复成员。')
            if any(x.flag_bits&1 for x in infos):raise ReviewInputError('不支持加密 Excel。')
            if '[Content_Types].xml' not in z.namelist():raise ReviewInputError('不是有效的 xlsx 文件。')
            for x in infos:
                if x.filename.endswith('.xml'):
                    with z.open(x) as xml_part:
                        tail = b''
                        while chunk := xml_part.read(1024 * 1024):
                            data = tail + chunk
                            if b'<!DOCTYPE' in data or b'<!ENTITY' in data:
                                raise ReviewInputError('不支持包含外部实体的 Excel。')
                            tail = data[-8:]  # Retain enough to detect a declaration across chunks.
    except (BadZipFile,RuntimeError):raise ReviewInputError('无法读取 Excel，请上传未加密的 .xlsx。') from None


def groups(sheet):
    result=[]; region='未划分门店'
    for row in range(3,sheet.max_row+1):
        a,b,c=(sheet.cell(row,n).value for n in (1,2,3))
        if a and a!='平均':region=str(a)
        if c!='五星' or not b:continue
        summary=a=='平均'
        brand='示例甲店' if str(b).startswith('甲店') else '乙店' if str(b).startswith('乙店') else '丙店铺'
        result.append(dict(row=row,name=str(b),brand=brand,region=region,summary=summary))
    return result


def seed_stores(template):
    wb=openpyxl.load_workbook(template,read_only=False,data_only=False)
    try:
        return [dict(id=i+1,name=g['name'],brand=g['brand'],region=g['region'],aliases=[],start_month='2000-01')
                for i,g in enumerate(g for g in groups(wb['星级分析']) if not g['summary'])]
    finally:wb.close()


def month_columns(sheet):
    result={}
    for c in range(4,sheet.max_column+1,6):
        label=sheet.cell(2,c).value; anchor=sheet.cell(1,c).value
        match=re.fullmatch(r'(\d{1,2})月',str(label))
        if not match:raise ReviewInputError('固定底表月份结构异常。')
        if isinstance(anchor,(int,float)):anchor=from_excel(anchor)
        if not isinstance(anchor,(date,datetime)):raise ReviewInputError('固定底表缺少有效年份。')
        m=int(match[1]); year=anchor.year-(m>anchor.month)
        key=f'{year:04d}-{m:02d}'
        if key in result:raise ReviewInputError('底表存在重复月份。')
        result[key]=c
    return result


def populated_months(template):
    wb=openpyxl.load_workbook(template,data_only=False)
    try:
        sheet=wb['星级分析'];starts=[g['row'] for g in groups(sheet) if not g['summary']]
        return [month for month,column in month_columns(sheet).items()
                if any(sheet.cell(row+i,column).value is not None for row in starts for i in range(5))]
    finally:wb.close()


def is_active(store,month):
    return store['start_month']<=month and (not store.get('end_month') or month<store['end_month'])


def read_counts(raw, month, stores):
    validate_archive(raw)
    index={}
    for s in stores:
        for name in [s['name'],*s.get('aliases',[])]:
            key=canonical(name)
            if key in index and index[key]['id']!=s['id']:raise ReviewInputError('门店别名存在冲突，请先维护门店。')
            index[key]=s
    counts={s['id']:[0]*5 for s in stores if is_active(s,month)}
    unknown=Counter(); reasons={}; preopening=Counter(); ids=set(); errors=[]; raw_count=0; blanks=0
    wb=openpyxl.load_workbook(raw,read_only=True,data_only=True)
    try:
        ws=wb['表1'] if '表1' in wb.sheetnames else wb.active
        ws.reset_dimensions()
        rows=ws.iter_rows(values_only=True); headers=next(rows,())
        required=['评价时间','评价ID','评价门店','评价详情','星级分']
        if any(headers.count(h)!=1 for h in required):raise ReviewInputError('原始表缺少唯一的必需列：'+ '、'.join(required))
        ix={h:headers.index(h) for h in required}
        try:policy=PlatformFilter(headers)
        except ValueError as error:raise ReviewInputError(str(error)) from None
        for rn,row in enumerate(rows,2):
            if rn>200001:raise ReviewInputError('原始表超过20万行。')
            if not any(v is not None for v in row):continue
            raw_count+=1
            if not policy.accept(row):continue
            def get(h):return row[ix[h]] if ix[h]<len(row) else None
            try:
                stamp=get('评价时间')
                if not isinstance(stamp,(date,datetime)):
                    stamp=datetime.fromisoformat(str(stamp).strip().replace('/','-').replace('年','-').replace('月','-').replace('日',''))
                if stamp.strftime('%Y-%m')!=month:raise ValueError('评价时间不在所选月份')
                ident=str(get('评价ID') or '').strip()
                if not ident or ident in ids:raise ValueError('评价ID缺失或重复')
                ids.add(ident)
                bucket=star_bucket(get('星级分'))
                name=str(get('评价门店') or '').strip()
                if not name:raise ValueError('评价门店为空')
                if not str(get('评价详情') or '').strip():blanks+=1
                store=index.get(canonical(name))
                if store and month<store['start_month']:
                    preopening[store['id']]+=1
                elif not store or not is_active(store,month):
                    unknown[name]+=1
                    reasons[name]=('未登记，未纳入统计' if not store else
                                   ('已删除/归档，自' if store.get('deleted') else '已停用，自')+store['end_month']+'起不统计')
                else:counts[store['id']][bucket]+=1
            except (ValueError,TypeError) as e:
                if len(errors)<30:errors.append({'row':rn,'reason':str(e)})
    finally:wb.close()
    report={'raw_count':raw_count,'matched_count':sum(sum(v) for v in counts.values()),
            'blank_text_count':blanks,'excluded_count':sum(unknown.values())+sum(preopening.values())+policy.report()['platform_excluded_count'],
            'unmatched':[{'name':k,'count':v,'reason':reasons[k]} for k,v in sorted(unknown.items())],
            'preopening':[{'name':s['name'],'count':preopening[s['id']],'start_month':s['start_month']}
                          for s in stores if preopening[s['id']]],
            'errors':errors,'month':month,**policy.report()}
    if policy.column is not None and not policy.included_count:
        raise ReviewInputError('筛选后没有平台为“点评”的评价记录，请检查上传文件的“平台”列。',report)
    if errors:raise ReviewInputError('原始数据存在异常，请修正后重新上传。',report)
    if not raw_count:raise ReviewInputError('原始文件没有评价数据。',report)
    return counts,report


def build_workbook(base,raw,output,month,stores,*,model_counts=None):
    valid_month(month)
    counts,report=read_counts(raw,month,stores)
    if model_counts is not None:
        if model_counts != counts:raise ReviewInputError('AI星级结果与原始数据不一致，未生成文件。')
        counts={ident:list(values) for ident,values in model_counts.items()}
    wb=openpyxl.load_workbook(base,data_only=False)
    ws=wb['星级分析']; gs=groups(ws); months=month_columns(ws)
    active=[s for s in stores if is_active(s,month)]
    by_name={canonical(s['name']):s for s in stores}
    positions={canonical(g['name']):g['row'] for g in gs if not g['summary']}
    with ZipFile(base) as z:parts={x:z.read(x) for x in z.namelist()}
    # Fixed uploaded template has a single sheet, keep all other package parts.
    if wb.sheetnames!=['星级分析']:raise ReviewInputError('固定模板只能包含星级分析工作表。')
    sheet_part=worksheet_part(parts)
    original_sheet=parts[sheet_part].decode('utf-8')
    namespaces=re.findall(r'xmlns(?::([\w]+))?="([^"]+)"',original_sheet.split('><dimension',1)[0])
    register_worksheet_namespaces(namespaces)
    xml=ET.fromstring(parts[sheet_part])
    data=xml.find('x:sheetData',N); merges=xml.find('x:mergeCells',N)
    rows={int(x.get('r')):x for x in data}
    cells={c.get('r'):c for r in data for c in r}
    last=max(months.values()); target=months.get(month,last+6)
    if month not in months and month<max(months):raise ReviewInputError('不能在历史中间插入缺失月份，请按月份顺序生成。')
    original_max=ws.max_row

    def ensure_row(r):
        if r not in rows:rows[r]=ET.SubElement(data,tag('row'),{'r':str(r)})
        return rows[r]

    def setcell(r,c,value=None,formula=None,style_ref=None):
        address=f'{col(c)}{r}'
        cell=cells.get(address)
        if cell is None:
            cell=ET.SubElement(ensure_row(r),tag('c'),{'r':address})
            ref=cells.get(style_ref or '')
            if ref is not None and 's' in ref.attrib:cell.set('s',ref.get('s'))
            cells[address]=cell
        for child in list(cell):cell.remove(child)
        cell.attrib.pop('t',None)
        if formula is not None:
            ET.SubElement(cell,tag('f')).text=formula
            if isinstance(value,str):cell.set('t','str')
            ET.SubElement(cell,tag('v')).text=str(value)
        elif isinstance(value,str):
            cell.set('t','inlineStr'); ET.SubElement(ET.SubElement(cell,tag('is')),tag('t')).text=value
        elif value is not None:ET.SubElement(cell,tag('v')).text=str(value)
        return cell

    def merge(ref):
        if not any(x.get('ref')==ref for x in merges):ET.SubElement(merges,tag('mergeCell'),{'ref':ref})

    # Extend new month using original last month's styles and merge layout.
    if month not in months:
        for r in range(1,original_max+1):
            for offset in range(5):setcell(r,target+offset,style_ref=f'{col(last+offset)}{r}')
        for m in list(merges):
            a,b=m.get('ref').split(':'); c1,r1=openpyxl.utils.cell.coordinate_from_string(a); c2,r2=openpyxl.utils.cell.coordinate_from_string(b)
            n1,n2=column_index_from_string(c1),column_index_from_string(c2)
            if last<=n1<=n2<=last+4:merge(f'{col(n1+6)}{r1}:{col(n2+6)}{r2}')
        columns=xml.find('x:cols',N)
        for offset in range(6):
            src=last+offset; dst=target+offset
            for cc in list(columns):
                if int(cc.get('min'))<=src<=int(cc.get('max')):
                    new=deepcopy(cc);new.set('min',str(dst));new.set('max',str(dst));columns.append(new);break
        year,mon=map(int,month.split('-'))
        following=date(year+1,1,1) if mon==12 else date(year,mon+1,1)
        setcell(1,target,int(to_excel(following)))
        for i,heading in enumerate([f'{mon}月','合计评价','占比','好评/差评','○ △ ☓']):setcell(2,target+i,heading)

    # Append store groups, never insert rows into historical references.
    end=original_max
    for s in active:
        key=canonical(s['name'])
        if key in positions:continue
        start=end+1;end+=5;positions[key]=start
        for offset in range(5):
            r=start+offset; source=original_max-4+offset
            rr=ensure_row(r)
            for k,v in rows[source].attrib.items():
                if k!='r':rr.set(k,v)
            for c in range(1,target+5):setcell(r,c,style_ref=f'{col(c if c<=last+4 else last+(c-target))}{source}')
            setcell(r,3,['五星','四星','三星','二星','一星'][offset])
        setcell(start,1,s['region']);setcell(start,2,s['name'])
        merge(f'A{start}:A{end}');merge(f'B{start}:B{end}')
        for c in range(4,target+1,6):
            for off in (1,4):merge(f'{col(c+off)}{start}:{col(c+off)}{end}')
            merge(f'{col(c+3)}{start}:{col(c+3)}{start+1}');merge(f'{col(c+3)}{start+2}:{col(c+3)}{end}')
        gs.append(dict(row=start,name=s['name'],brand=s['brand'],region=s['region'],summary=False))

    cache={}
    def put(r,c,val,formula=None):
        cache[f'{col(c)}{r}']=val;setcell(r,c,val,formula)
    def grade(r,brand,p):
        hi,lo=(.985,.945) if brand=='丙店铺' else (.905,.795)
        put(r,target+4,'○' if p>=hi else '△' if p>=lo else '☓',f'IF({col(target+3)}{r}>={hi},"○",IF({col(target+3)}{r}>={lo},"△","☓"))')
    for g in gs:
        if g['summary']:continue
        r=g['row'];s=by_name[canonical(g['name'])]
        if not is_active(s,month):
            for rr in range(r,r+5):
                for cc in range(target,target+5):setcell(rr,cc)
            continue
        bucket=counts[s['id']];total=sum(bucket)
        for i,count in enumerate(bucket):
            put(r+i,target,count)
            put(r+i,target+2,count/total if total else 0,f'IF({col(target+1)}{r}=0,0,{col(target)}{r+i}/{col(target+1)}{r})')
        put(r,target+1,total,f'SUM({col(target)}{r}:{col(target)}{r+4})')
        positive=sum(bucket[:2])/total if total else 0
        put(r,target+3,positive,f'SUM({col(target+2)}{r}:{col(target+2)}{r+1})')
        put(r+2,target+3,sum(bucket[2:])/total if total else 0,f'SUM({col(target+2)}{r+2}:{col(target+2)}{r+4})')
        grade(r,g['brand'],positive)
    for g in gs:
        if not g['summary']:continue
        r=g['row']
        members=[positions[canonical(s['name'])] for s in active
                 if s['brand']==g['brand'] and ('全店铺' in g['name'] or s['region']==g['name'])]
        for offset in range(5):
            for c in (target,target+2):
                refs=[f'{col(c)}{rr+offset}' for rr in members]
                value=sum(cache[x] for x in refs)/len(refs) if refs else 0
                formula='AVERAGE('+','.join(refs)+')' if refs else '0'
                if c==target:
                    value=float(Decimal(str(value)).quantize(Decimal('.01'),rounding=ROUND_HALF_UP));formula=f'ROUND({formula},2)'
                put(r+offset,c,value,formula)
        for offset,c in [(0,target+1),(0,target+3),(2,target+3)]:
            refs=[f'{col(c)}{rr+offset}' for rr in members]
            value=sum(cache[x] for x in refs)/len(refs) if refs else 0
            formula='AVERAGE('+','.join(refs)+')' if refs else '0'
            if c==target+1:value=float(Decimal(str(value)).quantize(Decimal('.01'),rounding=ROUND_HALF_UP));formula=f'ROUND({formula},2)'
            put(r+offset,c,value,formula)
        grade(r,g['brand'],cache[f'{col(target+3)}{r}'])
    for r in data:r[:]=sorted(r,key=lambda c:column_index_from_string(re.match('[A-Z]+',c.get('r'))[0]))
    data[:]=sorted(data,key=lambda r:int(r.get('r')))
    merges.set('count',str(len(merges)))
    xml.find('x:dimension',N).set('ref',f'A1:{col(max(ws.max_column,target+4))}{end}')
    parts[sheet_part]=serialize_worksheet(xml,namespaces)
    # A stale dependency chain does not cover newly appended cells. Let Excel
    # rebuild it, while keeping every formula and saved result in the sheet.
    parts.pop('xl/calcChain.xml',None)
    parts['xl/_rels/workbook.xml.rels']=re.sub(rb'<Relationship\b[^>]*Type="[^"]*/calcChain"[^>]*/>',b'',parts['xl/_rels/workbook.xml.rels'])
    parts['[Content_Types].xml']=re.sub(rb'<Override\b[^>]*PartName="/xl/calcChain.xml"[^>]*/>',b'',parts['[Content_Types].xml'])
    wb.close()
    output=Path(output)
    if output.resolve() in (Path(base).resolve(),Path(raw).resolve()):raise ReviewInputError('输出不能覆盖输入文件。')
    with ZipFile(output,'w',ZIP_DEFLATED) as z:
        for name,content in parts.items():z.writestr(name,content)
    check=openpyxl.load_workbook(output,data_only=True)
    try:
        total=sum(check.active.cell(positions[canonical(s['name'])],target+1).value for s in active)
        if total!=report['matched_count'] or total+report['excluded_count']!=report['raw_count']:
            raise ReviewInputError('输出合计与原始评价数减排除数不一致。')
        for coordinate,want in cache.items():
            got=check.active[coordinate].value
            if got!=want and not (isinstance(want,(int,float)) and math.isclose(got,want,abs_tol=1e-12)):
                raise ReviewInputError('输出缓存校验不一致。')
    finally:check.close()
    report.update(store_count=len(active),no_data_stores=[s['name'] for s in active if not sum(counts[s['id']])],
                  model_cost=0,model_used=False,sync_time='未提供统一同步时间')
    return report


def project_history(source,output,stores,month=None):
    """Produce a download view, never truncate the persistent master or old jobs.

    Patch OOXML to preserve native styles, cached historical formulas and merges.
    Only periods affected by lifecycle changes have their summaries recalculated.
    """
    if month is not None:valid_month(month)
    if Path(source).resolve()==Path(output).resolve():raise ReviewInputError('历史视图不能覆盖底表。')
    wb=openpyxl.load_workbook(source,data_only=False)
    cached=openpyxl.load_workbook(source,data_only=True)
    try:
        sheet=wb['星级分析'];values=cached['星级分析'];months=month_columns(sheet);gs=groups(sheet)
        if month is not None and month not in months:raise ReviewInputError('所选月份尚无保存的表格，请先上传该月原始点评。')
        limit=months[month]+4 if month else sheet.max_column
        with ZipFile(source) as z:parts={name:z.read(name) for name in z.namelist()}
        sheet_part=worksheet_part(parts)
        original=parts[sheet_part].decode('utf-8')
        namespaces=re.findall(r'xmlns(?::([\w]+))?="([^"]+)"',original.split('><dimension',1)[0])
        register_worksheet_namespaces(namespaces)
        xml=ET.fromstring(original);data=xml.find('x:sheetData',N)
        rows={int(r.get('r')):r for r in data};cells={c.get('r'):c for r in data for c in r}
        roster={canonical(s['name']):s for s in stores}
        def write(r,c,value=None,formula=None):
            address=f'{col(c)}{r}';cell=cells.get(address)
            if cell is None:
                if r not in rows:rows[r]=ET.SubElement(data,tag('row'),{'r':str(r)})
                cell=ET.SubElement(rows[r],tag('c'),{'r':address});cells[address]=cell
            for child in list(cell):cell.remove(child)
            cell.attrib.pop('t',None)
            if formula is not None:
                ET.SubElement(cell,tag('f')).text=formula
                if isinstance(value,str):cell.set('t','str')
                ET.SubElement(cell,tag('v')).text=str(value)
            elif value is not None:ET.SubElement(cell,tag('v')).text=str(value)
        for period,c in months.items():
            if c>limit:continue
            changed=False
            for g in gs:
                if g['summary']:continue
                store=roster.get(canonical(g['name']))
                if store and not is_active(store,period):
                    for r in range(g['row'],g['row']+5):
                        for cc in range(c,c+5):
                            if sheet.cell(r,cc).value is not None:changed=True
                            write(r,cc)
            if not changed:continue
            for summary in [g for g in gs if g['summary']]:
                members=[g['row'] for g in gs if not g['summary'] and
                         g['brand']==summary['brand'] and ('全店铺' in summary['name'] or g['region']==summary['name']) and
                         canonical(g['name']) in roster and is_active(roster[canonical(g['name'])],period) and
                         values.cell(g['row'],c).value is not None]
                r=summary['row']
                if not members:
                    for rr in range(r,r+5):
                        for cc in range(c,c+5):write(rr,cc)
                    continue
                coordinates=[(i,cc) for i in range(5) for cc in (c,c+2)]+[(0,c+1),(0,c+3),(2,c+3)]
                positive=None
                for offset,cc in coordinates:
                    refs=[f'{col(cc)}{rr+offset}' for rr in members]
                    nums=[values[ref].value for ref in refs]
                    if not all(isinstance(v,(float,int)) for v in nums):raise ReviewInputError('历史公式缺少有效缓存，不能安全更新汇总。')
                    value=sum(nums)/len(nums);formula='AVERAGE('+','.join(refs)+')'
                    if cc in (c,c+1):
                        value=float(Decimal(str(value)).quantize(Decimal('.01'),rounding=ROUND_HALF_UP));formula=f'ROUND({formula},2)'
                    write(r+offset,cc,value,formula)
                    if (offset,cc)==(0,c+3):positive=value
                hi,lo=(.985,.945) if summary['brand']=='丙店铺' else (.905,.795)
                write(r,c+4,'○' if positive>=hi else '△' if positive>=lo else '☓',f'IF({col(c+3)}{r}>={hi},"○",IF({col(c+3)}{r}>={lo},"△","☓"))')
        # Remove later-period cells and layout from the download, not merely hide.
        for row in data:
            for cell in list(row):
                if column_index_from_string(re.match('[A-Z]+',cell.get('r'))[0])>limit:row.remove(cell)
            row[:]=sorted(row,key=lambda cell:column_index_from_string(re.match('[A-Z]+',cell.get('r'))[0]))
            if 'spans' in row.attrib:row.set('spans',f'1:{limit}')
        merges=xml.find('x:mergeCells',N)
        for item in list(merges):
            if openpyxl.utils.cell.range_boundaries(item.get('ref'))[2]>limit:merges.remove(item)
        merges.set('count',str(len(merges)))
        columns=xml.find('x:cols',N)
        for item in list(columns):
            if int(item.get('min'))>limit:columns.remove(item)
            elif int(item.get('max'))>limit:item.set('max',str(limit))
        xml.find('x:dimension',N).set('ref',f'A1:{col(limit)}{sheet.max_row}')
        if month is not None:
            from .layout import arrange_regional_rows
            arrange_regional_rows(xml, sheet)
        parts[sheet_part]=serialize_worksheet(xml,namespaces)
        parts.pop('xl/calcChain.xml',None)
        parts['xl/_rels/workbook.xml.rels']=re.sub(rb'<Relationship\b[^>]*Type="[^"]*/calcChain"[^>]*/>',b'',parts['xl/_rels/workbook.xml.rels'])
        parts['[Content_Types].xml']=re.sub(rb'<Override\b[^>]*PartName="/xl/calcChain.xml"[^>]*/>',b'',parts['[Content_Types].xml'])
        with ZipFile(output,'w',ZIP_DEFLATED) as z:
            for name,content in parts.items():z.writestr(name,content)
    finally:wb.close();cached.close()

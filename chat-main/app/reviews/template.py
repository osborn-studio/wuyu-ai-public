"""Validate editable versions of the fixed horizontal star workbook."""
import re
from zipfile import ZipFile
import xml.etree.ElementTree as ET

import openpyxl
from openpyxl.utils import get_column_letter

from .workbook import BRANDS, ReviewInputError, canonical, groups, month_columns, validate_archive, valid_month


def validate_formula(formula,label,allow_ranges=False):
    formula=str(formula)
    if allow_ranges:
        # Defined names may contain local print areas/titles, but not arbitrary
        # sheet-qualified expressions or external workbook references.
        area=r"(?:'星级分析'|星级分析)!\$?(?:[A-Z]+\$?\d+:\$?[A-Z]+\$?\d+|[A-Z]+:\$?[A-Z]+|\d+:\$?\d+|[A-Z]+\$?\d+)"
        if re.fullmatch(area+r'(?:,'+area+r')*',formula):return
    functions=set(re.findall(r'([A-Za-z_][A-Za-z_0-9.]*)\s*\(',formula))
    if any(x.upper() not in {'IF','SUM','AVERAGE','ROUND','IFERROR','COUNT','COUNTIF','MAX','MIN'} for x in functions) or any(x in formula for x in ('[',']','!','|')):
        raise ReviewInputError('模板包含不支持的外部或复杂公式：'+label)


def validate_template(path,base,stores):
    try:return _validate_template(path,base,stores)
    except ReviewInputError:raise
    except Exception as e:raise ReviewInputError('模板文件损坏或结构无法识别，请下载最新模板后调整再上传。') from e


def inspect_template(path,base,stores,month=None,initial=False):
    try:return _validate_template(path,base,stores,True,month,initial)
    except ReviewInputError:raise
    except Exception as e:raise ReviewInputError('模板文件损坏或结构无法识别，请下载最新模板后调整再上传。') from e


def valid_region(name,brand):
    if brand not in BRANDS or not isinstance(name,str) or not name.strip() or len(name)>120:
        raise ReviewInputError('请填写有效的品牌及地区名称（最多120字）。')
    if name!='未划分门店' and (not name.startswith(brand) or '全店铺' in name):
        raise ReviewInputError('地区名称须以对应品牌开头，例如“示例甲店区域7”。')
    return name.strip()


def _validate_template(path,base,stores,sync=False,month=None,initial=False):
    if month:valid_month(month)
    validate_archive(path)
    with ZipFile(path) as z:
        for name in z.namelist():
            if any(part in name.lower() for part in ('vbaproject','externallinks/','embeddings/','activex/')):
                raise ReviewInputError('模板不能包含宏、外部链接或嵌入对象。')
            if name.endswith('.rels'):
                relationship=z.read(name)
                if b'<!DOCTYPE' in relationship or b'<!ENTITY' in relationship:raise ReviewInputError('模板关系文件包含不支持的实体。')
                if any(r.get('TargetMode')=='External' for r in ET.fromstring(relationship)):
                    raise ReviewInputError('模板不能包含外部链接。')
        workbook_xml=z.read('xl/workbook.xml')
        if b'<!DOCTYPE' in workbook_xml or b'<!ENTITY' in workbook_xml:raise ReviewInputError('模板包含不支持的实体。')
        for defined in ET.fromstring(workbook_xml).iter('{http://schemas.openxmlformats.org/spreadsheetml/2006/main}definedName'):
            validate_formula(defined.text or '',defined.get('name','命名公式'),allow_ranges=True)
    wb=old=None
    try:
        wb=openpyxl.load_workbook(path);old=openpyxl.load_workbook(base)
        if wb.sheetnames!=['星级分析']:raise ReviewInputError('请保留唯一的“星级分析”工作表。')
        ws=wb.active
        if ws.max_row>10000 or ws.max_column>1200:raise ReviewInputError('模板行列超出支持范围。')
        months=month_columns(ws);previous=month_columns(old.active)
        missing_months=set() if initial else set(previous)-set(months)
        restore=bool(sync and month and missing_months=={month} and months and month>max(months))
        if not months or list(months)!=sorted(months) or (missing_months and not restore):
            raise ReviewInputError('模板月份须按顺序排列，不能移除已保存的月份。请下载最新模板修改。')
        for period,c in months.items():
            reference=previous.get(period,next(iter(previous.values())))
            if [ws.cell(2,c+i).value for i in range(1,5)]!=[old.active.cell(2,reference+i).value for i in range(1,5)]:
                raise ReviewInputError('请保留合计评价、占比、好评/差评及评级列的名称和顺序。')
        gs=groups(ws);old_groups=groups(old.active)
        if initial:
            stores_in_file=[g for g in gs if not g['summary']]
            if not stores_in_file:raise ReviewInputError('首次上传的模板至少需要一家有效门店及完整的五星到一星结构。')
            brands_in_file={g['brand'] for g in stores_in_file}
            regions_in_file={g['region'] for g in stores_in_file}
            old_groups=[g for g in old_groups if g['summary'] and
                        (g['name'] in regions_in_file or ('全店铺' in g['name'] and g['brand'] in brands_in_file))]
        starts={g['row'] for g in gs}
        for row in range(3,ws.max_row+1):
            if ws.cell(row,2).value is not None and row not in starts:
                raise ReviewInputError('门店或汇总行结构无效，请保留五星到一星的五行结构：B'+str(row))
        names=[canonical(g['name']) for g in gs if not g['summary']]
        roster={canonical(s['name']):s for s in stores}
        unknown=[{k:g[k] for k in ('name','brand','region')} for g in gs if not g['summary'] and canonical(g['name']) not in roster]
        if unknown and not sync:raise ReviewInputError('请先确认新门店的预计开放月份：'+'、'.join(g['name'] for g in unknown))
        if len(names)!=len(set(names)):raise ReviewInputError('模板存在重复门店。')
        required={canonical(g['name']) for g in old_groups if not g['summary']}
        missing=[{'name':g['name']} for g in old_groups if not g['summary'] and canonical(g['name']) not in set(names)]
        if missing and not sync:raise ReviewInputError('模板缺少门店：'+'、'.join(g['name'] for g in missing)+'。请通过门店维护停用或删除，以保留历史。')
        summaries=[g['name'] for g in gs if g['summary']]
        old_summaries={g['name'] for g in old_groups if g['summary']}
        if len(summaries)!=len(set(summaries)) or not old_summaries<=set(summaries) or (not sync and set(summaries)!=old_summaries):
            raise ReviewInputError('请保留原模板的品牌和区域平均汇总行。')
        regions={}
        for g in gs:
            if g['summary'] and g['name'] not in old_summaries and not (initial and '全店铺' in g['name']):
                regions[valid_region(g['name'],g['brand'])]=g['brand']
            elif not g['summary']:
                if len(g['name'])>120 or not (g['name'].startswith(g['brand']) or (g['brand']=='丙店铺' and '丙店铺' in g['name'])):
                    raise ReviewInputError('门店全名须包含对应品牌：'+g['name'])
                regions[valid_region(g['region'],g['brand'])]=g['brand']
        merges={str(m) for m in ws.merged_cells.ranges}
        for g in gs:
            r=g['row']
            if [ws.cell(r+i,3).value for i in range(5)]!=['五星','四星','三星','二星','一星']:
                raise ReviewInputError('每家门店必须保留五星到一星的五行结构。')
            if not g['summary']:
                store=roster.get(canonical(g['name']))
                if store and (g['brand']!=store['brand'] or g['region']!=store['region']):
                    raise ReviewInputError('模板门店品牌或区域与门店维护不一致：'+g['name'])
            required_merges={f'B{r}:B{r+4}'}
            for c in months.values():
                required_merges.update({f'{get_column_letter(c+1)}{r}:{get_column_letter(c+1)}{r+4}',
                    f'{get_column_letter(c+4)}{r}:{get_column_letter(c+4)}{r+4}',
                    f'{get_column_letter(c+3)}{r}:{get_column_letter(c+3)}{r+1}',
                    f'{get_column_letter(c+3)}{r+2}:{get_column_letter(c+3)}{r+4}'})
            if not required_merges<=merges:raise ReviewInputError('模板合并结构不兼容，请保留门店五行及月度五列结构。')
            for merged in ws.merged_cells.ranges:
                if merged.max_row<r or merged.min_row>r+4:continue
                if any(merged.min_col<=c+4 and merged.max_col>=c for c in months.values()) and str(merged) not in required_merges:
                    raise ReviewInputError('模板统计单元格存在多余或跨行合并，请保留原月度合并结构。')
        for row in ws:
            for cell in row:
                if cell.data_type=='f':
                    validate_formula(cell.value,cell.coordinate)
        if sync:return {'names':set(names),'new_stores':unknown,'missing_stores':missing,'restored_months':[month] if restore else [],
                         'regions':[{'name':name,'brand':brand} for name,brand in regions.items()]}
        return set(names)
    except ReviewInputError:raise
    except Exception as e:raise ReviewInputError('模板结构无法识别，请下载最新模板后调整再上传。') from e
    finally:
        if wb:wb.close()
        if old:old.close()

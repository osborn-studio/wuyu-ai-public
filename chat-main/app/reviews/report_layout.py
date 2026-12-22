"""Apply the approved tab layout without rebuilding report data or formula caches."""
from pathlib import Path
import copy,json,re,zipfile,xml.etree.ElementTree as E,io
from xml.sax.saxutils import quoteattr
from openpyxl.formula.translate import Translator
from openpyxl.formula.tokenizer import Tokenizer
from .layout import arrange_regional_rows

ORDER=['星级分析','表1','甲店评价分析','甲店门店汇总','甲店主题汇总','甲店差评明细','甲店品牌关键词','甲店期间限定','甲店期间限定总计',
       '乙店评价分析','乙店门店汇总','乙店主题汇总','乙店差评明细','乙店品牌关键词']
RENAMES={'甲店问题主题门店':'甲店主题汇总','乙店问题主题门店':'乙店主题汇总','期间限定全量评论':'甲店期间限定总计','乙店期间限定全量评论':'乙店期间限定总计'}
EXCLUDE={'差评复核对照','判定口径','判断口径'}
NS='http://schemas.openxmlformats.org/spreadsheetml/2006/main'
RN='http://schemas.openxmlformats.org/officeDocument/2006/relationships'
PN='http://schemas.openxmlformats.org/package/2006/relationships'
CT='http://schemas.openxmlformats.org/package/2006/content-types'
E.register_namespace('',NS);E.register_namespace('r',RN)
q=lambda n:'{'+NS+'}'+n
def text(cell,shared):
    if cell is None:return ''
    if cell.get('t')=='inlineStr':return ''.join(t.text or '' for t in cell.iter(q('t')))
    v=cell.find(q('v'))
    if v is None:return ''
    return shared[int(v.text)] if cell.get('t')=='s' else v.text or ''
def settext(cell,value):
    for child in list(cell):cell.remove(child)
    cell.set('t','inlineStr');inline=E.SubElement(cell,q('is'));E.SubElement(inline,q('t'),{'{http://www.w3.org/XML/1998/namespace}space':'preserve'}).text=value
def summary_role(headers):
    """Identify content independently of old/new display names."""
    if list(headers[:3]) == ['门店', '大类', '主题']:
        return 'store'
    if list(headers[:4]) == ['品牌', '大类', '主题', '门店']:
        return 'topic'
    return None


def rename_location(value, renames):
    match = re.match(r"^(#?)(?:'((?:[^']|'')+)'|([^!]+))!", value)
    if not match:
        return value
    name = match[2].replace("''", "'") if match[2] is not None else match[3]
    if name not in renames:
        return value
    target = renames[name]
    if match[2] is not None:
        target = "'" + target.replace("'", "''") + "'"
    return match[1] + target + '!' + value[match.end():]


def rename_refs(value, renames=None):
    """Rename original references once; never rewrite criteria or display text."""
    renames = {name: target for name, target in (RENAMES if renames is None else renames).items()
               if name != target}
    if not any(name in value for name in renames):
        return value
    leading = value.startswith('=')
    tokens = Tokenizer(value if leading else '=' + value).items
    previous = None
    for token in tokens:
        if token.type == 'OPERAND' and token.subtype == 'RANGE':
            token.value = rename_location(token.value, renames)
        elif (token.type == 'OPERAND' and token.subtype == 'TEXT' and previous is not None
              and previous.type == 'FUNC' and previous.subtype == 'OPEN'
              and previous.value.upper().removesuffix('(').split('.')[-1] == 'HYPERLINK'):
            target = token.value[1:-1].replace('""', '"')
            if target.startswith('#'):
                token.value = '"' + rename_location(target, renames).replace('"', '""') + '"'
        if token.type != 'WHITE-SPACE':
            previous = token
    return ('=' if leading else '') + ''.join(token.value for token in tokens)
NAMESPACES={}
NAMESPACE_HINTS={
    'x14ac':'http://schemas.microsoft.com/office/spreadsheetml/2009/9/ac',
    'xr':'http://schemas.microsoft.com/office/spreadsheetml/2014/revision',
    'xr2':'http://schemas.microsoft.com/office/spreadsheetml/2015/revision2',
    'xr3':'http://schemas.microsoft.com/office/spreadsheetml/2016/revision3',
    'x15':'http://schemas.microsoft.com/office/spreadsheetml/2010/11/main',
    'xr6':'http://schemas.microsoft.com/office/spreadsheetml/2016/revision6',
    'xr10':'http://schemas.microsoft.com/office/spreadsheetml/2016/revision10',
}
def xml(data):
    root=E.fromstring(data)
    NAMESPACES[root]=[item for event,item in E.iterparse(io.BytesIO(data),events=('start-ns',))]
    return root
def dump(root):
    namespaces=dict(NAMESPACES.get(root,[]))
    for element in root.iter():
        for key,value in element.attrib.items():
            if key.endswith('}Ignorable'):
                for prefix in value.split():
                    if prefix not in namespaces and prefix in NAMESPACE_HINTS:namespaces[prefix]=NAMESPACE_HINTS[prefix]
    for prefix,uri in namespaces.items():
        if not re.fullmatch(r'ns\d+',prefix):E.register_namespace(prefix,uri)
    data=E.tostring(root,encoding='utf-8',xml_declaration=True).replace(b'\r',b'&#13;')
    # Excel's mc:Ignorable values refer to namespace prefixes even when no node
    # uses them. ElementTree drops those declarations unless restored explicitly.
    start=data.find(b'<',data.find(b'?>')+2);end=data.find(b'>',start)
    declarations=[]
    for prefix,uri in namespaces.items():
        attribute='xmlns'+(':'+prefix if prefix else '')
        if (attribute+'=').encode() not in data[start:end]:declarations.append(' '+attribute+'='+quoteattr(uri))
    if declarations:data=data[:end]+''.join(declarations).encode()+data[end:]
    return data
def apply(source,output,layout_workbook=None,*,strict_template=True):
    source,output=Path(source),Path(output)
    requested_order=ORDER
    if layout_workbook:
        import openpyxl
        approval=openpyxl.load_workbook(layout_workbook,read_only=True,data_only=True)
        authored=list(approval.active.values);approval.close()
        requested_order=[r[1] for r in sorted(authored,key=lambda r:r[2])]
        assert requested_order==ORDER,'导出顺序与已确认布局不一致'
    if source.resolve()==output.resolve():raise ValueError('请另存新文件，保留原版。')
    with zipfile.ZipFile(source) as z:files={n:z.read(n) for n in z.namelist()}
    shared=[''.join(t.text or '' for t in s.iter(q('t'))) for s in xml(files['xl/sharedStrings.xml'])] if 'xl/sharedStrings.xml' in files else []
    book=xml(files['xl/workbook.xml']);sheets=book.find(q('sheets'));old_order=[s.get('name') for s in sheets]
    rels=xml(files['xl/_rels/workbook.xml.rels']);targets={r.get('Id'):r.get('Target') for r in rels}
    paths={s.get('name'):'xl/'+targets[s.get('{'+RN+'}id')].lstrip('/').removeprefix('xl/') for s in sheets}
    renames=dict(RENAMES);roles={}
    for name,entry in paths.items():
        match=re.fullmatch(r'(甲店|乙店)(主题汇总|门店汇总|问题主题门店)',name)
        if not match:continue
        header={cell.get('r'):text(cell,shared) for cell in xml(files[entry]).iter(q('c'))
                if re.fullmatch(r'[A-D]4',cell.get('r',''))}
        role=summary_role([header.get(column+'4') for column in 'ABCD'])
        if role is None:raise ValueError('汇总工作表表头无法确认内容类型：'+name)
        roles[name]=role
        renames[name]=match[1]+('门店汇总' if role=='store' else '主题汇总')
    final_names=[renames.get(name,name) for name in paths if name not in EXCLUDE]
    if len(final_names)!=len(set(final_names)):raise ValueError('汇总工作表类型重复，不能安全改名。')
    stars=xml(files[paths['星级分析']]);roster=[]
    import openpyxl
    formula_book=openpyxl.load_workbook(source,data_only=False,read_only=True)
    star_book=openpyxl.Workbook()
    try:
        # Materialize only the small star sheet: random access to a streaming
        # worksheet would repeatedly parse its XML for each store cell.
        for values in formula_book['星级分析'].values:star_book.active.append(values)
        arrange_regional_rows(stars,star_book.active)
        files[paths['星级分析']]=dump(stars)
        resolved_formulas={name:{c.coordinate:c.value for row in formula_book[name] for c in row if c.data_type=='f'}
                           for name,role in roles.items() if role=='store'}
    finally:
        formula_book.close();star_book.close()
    for row in stars.find(q('sheetData')):
        vals={re.sub(r'\d','',c.get('r')):text(c,shared) for c in row}
        if vals.get('C')=='五星' and vals.get('B') and vals['B'] not in roster:roster.append(vals['B'])
    rank={name:i for i,name in enumerate(roster)}
    if not rank:raise ValueError('星级模板未提供可识别的门店顺序。')
    sorted_rows={}
    for name,entry in paths.items():
        if name in EXCLUDE:continue
        root=xml(files[entry]);changed=False
        for view in root.findall(q('sheetViews')+'/'+q('sheetView')):
            view.set('tabSelected','1' if name=='星级分析' else '0');changed=True
        if roles.get(name)=='store':
            sd=root.find(q('sheetData'));data=[r for r in sd if int(r.get('r'))>=5]
            def store(row):return text(next((c for c in row if c.get('r')=='A'+row.get('r')),None),shared)
            unknown={store(r) for r in data if store(r) and store(r) not in rank}
            if unknown and strict_template:raise ValueError('门店汇总门店不在本次星级模板中：'+str(sorted(unknown)))
            ordered=sorted(data,key=lambda r:rank.get(store(r),10**9));moves={}
            for n,row in enumerate(ordered,5):
                oldn=int(row.get('r'));moves[oldn]=n;row.set('r',str(n))
                for cell in row:
                    oldaddr=cell.get('r');newaddr=re.sub(r'\d+',str(n),oldaddr);cell.set('r',newaddr)
                    f=cell.find(q('f'))
                    if f is not None:
                        resolved=resolved_formulas[name].get(oldaddr)
                        if resolved:
                            f.attrib.clear()
                            f.text=Translator(resolved,origin=oldaddr).translate_formula(newaddr).lstrip('=')
            sd[:]=[r for r in sd if int(r.get('r'))<5]+ordered
            for link in root.findall(q('hyperlinks')+'/'+q('hyperlink')):
                addr=link.get('ref','');m=re.fullmatch(r'([A-Z]+)(\d+)',addr)
                if m and int(m[2]) in moves:link.set('ref',m[1]+str(moves[int(m[2])]))
            sorted_rows[name]=sum(a!=b for a,b in moves.items());changed=True
        for f in root.iter(q('f')):
            if f.text:
                updated=rename_refs(f.text,renames)
                if updated!=f.text:f.text=updated;changed=True
        for link in root.iter(q('hyperlink')):
            if link.get('location'):
                updated=rename_location(link.get('location'),renames)
                if updated!=link.get('location'):link.set('location',updated);changed=True
        relationship_path=entry.rsplit('/',1)[0]+'/_rels/'+entry.rsplit('/',1)[1]+'.rels'
        if relationship_path in files:
            relationships=xml(files[relationship_path]);relationships_changed=False
            for link in relationships:
                target=link.get('Target','')
                if link.get('Type','').endswith('/hyperlink') and target.startswith('#'):
                    updated=rename_location(target,renames)
                    if updated!=target:link.set('Target',updated);relationships_changed=True
            if relationships_changed:files[relationship_path]=dump(relationships)
        if name in renames:
            title=next((c for c in root.iter(q('c')) if c.get('r')=='A1'),None)
            if title is not None:
                oldtitle=text(title,shared)
                if roles.get(name)=='store':newtitle=re.sub('门店主题汇总|主题汇总|门店汇总','门店汇总',oldtitle)
                elif roles.get(name)=='topic':newtitle=re.sub('问题主题门店分布|问题主题门店|门店汇总|主题汇总','主题汇总',oldtitle)
                elif '期间限定全量评论' in oldtitle:newtitle=oldtitle.replace('期间限定全量评论','期间限定总计（全量评论）')
                else:newtitle=oldtitle
                if newtitle!=oldtitle:settext(title,newtitle);changed=True
        if name in ('甲店评价分析','乙店评价分析'):
            note=next((c for c in root.iter(q('c')) if c.get('r')=='A2'),None)
            if note is not None and '差评复核对照' in text(note,shared):
                settext(note,'结合星级、口味、环境、服务评分与全文语义，仅计明确差评。歧义或不涉及的关联不计入主题统计；原始评价与星级数量保持原口径。');changed=True
        if changed:files[entry]=dump(root)
    removed_ids={s.get('{'+RN+'}id') for s in sheets if s.get('name') in EXCLUDE}
    removed_paths={paths[s.get('name')] for s in sheets if s.get('name') in EXCLUDE}
    for r in list(rels):
        if r.get('Id') in removed_ids or r.get('Type','').endswith('/calcChain'):rels.remove(r)
    for s in list(sheets):
        if s.get('name') in EXCLUDE:sheets.remove(s)
        else:s.set('name',renames.get(s.get('name'),s.get('name')))
    names={s.get('name'):s for s in sheets}
    extra_limited=[n for n in names if n not in ORDER and (n.endswith('期间限定') or n.endswith('期间限定总计'))]
    unexpected=set(names)-set(ORDER)-set(extra_limited)
    if unexpected:raise ValueError('存在未约定的工作表：'+str(unexpected))
    final_order=[n for n in requested_order if n in names]+extra_limited
    sheets[:]=[names[n] for n in final_order]
    for view in book.findall(q('bookViews')+'/'+q('workbookView')):view.set('activeTab','0');view.set('firstSheet','0')
    defined=book.find(q('definedNames'))
    if defined is not None:
        for item in list(defined):
            oldid=item.get('localSheetId')
            if oldid is not None:
                oldname=old_order[int(oldid)]
                if oldname in EXCLUDE:defined.remove(item);continue
                item.set('localSheetId',str(final_order.index(renames.get(oldname,oldname))))
            if item.text:item.text=rename_refs(item.text,renames)
    for path in removed_paths:
        files.pop(path,None);files.pop(path.rsplit('/',1)[0]+'/_rels/'+path.rsplit('/',1)[1]+'.rels',None)
    files.pop('xl/calcChain.xml',None)
    ct=xml(files['[Content_Types].xml'])
    for item in list(ct):
        if item.get('PartName','').lstrip('/') in removed_paths|{'xl/calcChain.xml'}:ct.remove(item)
    files['[Content_Types].xml']=dump(ct);files['xl/_rels/workbook.xml.rels']=dump(rels);files['xl/workbook.xml']=dump(book)
    output.parent.mkdir(exist_ok=True,parents=True)
    with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as z:
        for name,data in files.items():z.writestr(name,data)
    return {'file':str(output),'order':final_order,'moved_topic_rows':sorted_rows,'star_template_order_count':len(rank)}
if __name__=='__main__':
    import sys
    args=[a for a in sys.argv[1:] if a!='--allow-unlisted']
    print(json.dumps(apply(*args,strict_template='--allow-unlisted' not in sys.argv),ensure_ascii=False,indent=2))

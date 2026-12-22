from __future__ import annotations

from collections import Counter
from copy import deepcopy
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
import posixpath
import re
import shutil
import subprocess
from zipfile import ZIP_DEFLATED, ZipFile

from lxml import etree as ET
from openpyxl import Workbook
from openpyxl.formula.translate import Translator
from openpyxl.utils import column_index_from_string, get_column_letter, range_boundaries
from openpyxl.utils.datetime import to_excel

from .inputs import PayrollError, clean, identity


NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
XML = "http://www.w3.org/XML/1998/namespace"
Q = "{"+NS+"}"
COORDINATE = re.compile(r"^([A-Z]{1,3})([1-9]\d*)$")
SAFE_FUNCTIONS = {
    "ABS", "AND", "CONCATENATE", "COUNT", "COUNTA", "COUNTIF", "COUNTIFS",
    "DATE", "DATEDIF", "DAY", "DAYS", "EOMONTH", "IF", "IFERROR", "INT",
    "ISNUMBER", "MAX", "MIN", "MONTH", "NOT", "OR", "ROUND", "ROUNDUP",
    "ROUNDDOWN", "SUM", "SUMIF", "SUMIFS", "TEXT", "TODAY", "VLOOKUP", "YEAR",
    "YEARFRAC",
}
PART_LIMIT = 60 * 1024 * 1024


def xml(data):
    return ET.fromstring(data, parser=ET.XMLParser(resolve_entities=False, no_network=True, load_dtd=False))


def serialize(node):
    return ET.tostring(node, encoding="UTF-8", xml_declaration=True, standalone=True)


def coordinates(address):
    match = COORDINATE.fullmatch(address)
    if not match:
        raise PayrollError("模板单元格地址无效")
    return match[1], int(match[2])


def part_path(base, target):
    if target.startswith("/"):
        return target.lstrip("/")
    return posixpath.normpath(posixpath.join(base, target))


def checked_formula(formula, sheets):
    unquoted = re.sub(r'"(?:[^"]|"")*"', '""', formula)
    if any(c in unquoted for c in ("[", "]", "|", "\\", "#REF!", "://")):
        raise PayrollError("模板公式含外部或无效引用")
    functions = {m.upper().split(".")[-1] for m in re.findall(r"\b([A-Z_][A-Z_.\d]*)\s*\(", unquoted, re.I)}
    if disallowed := functions - SAFE_FUNCTIONS:
        raise PayrollError(f"模板使用未支持的公式函数：{', '.join(sorted(disallowed))}")
    for quoted, unquoted in re.findall(r"'([^']+)'!|([\w]+)!", unquoted):
        if (quoted or unquoted) not in sheets:
            raise PayrollError("模板公式引用了未知工作表")


class NativeWorkbook:
    """Edits only the target OOXML parts. Recalculation uses a separate, formula-only copy."""

    def __init__(self, path: Path):
        self.path = path
        with ZipFile(path) as z:
            files = z.infolist()
            if len(files) > 2500 or sum(f.file_size for f in files) > PART_LIMIT:
                raise PayrollError("模板解压后的大小超限")
            self.parts = {f.filename:z.read(f) for f in files}
        self.root = xml(self.parts["xl/workbook.xml"])
        if self.root.find(Q+"externalReferences") is not None:
            raise PayrollError("模板含外部工作簿链接，请先提供五表本地模板")
        setting = self.root.find(Q+"workbookPr")
        if setting is not None and setting.get("date1904") in {"1", "true"}:
            raise PayrollError("模板须使用 Excel 1900 日期系统")
        self.rels = xml(self.parts["xl/_rels/workbook.xml.rels"])
        target = {n.get("Id"): n.get("Target") for n in self.rels}
        self.targets = {s.get("name"): part_path("xl", target[s.get("{"+REL+"}id")]) for s in self.root.find(Q+"sheets")}
        names = list(self.targets)
        if len(names) != 5 or [names[0],*names[2:]] != ["汇总表","people-List","考勤","工资单"] or not re.fullmatch(r"(?:[1-9]|1[0-2])月薪酬", names[1]):
            raise PayrollError("请选择包含汇总表、当月薪酬、people-List、考勤、工资单的五表 XLSM 模板")
        self.salary = names[1]
        self.sheets = {n:xml(self.parts[p]) for n,p in self.targets.items()}
        self.styles = xml(self.parts["xl/styles.xml"])
        self.xfs = self.styles.find(Q+"cellXfs")
        self.shared = []
        if "xl/sharedStrings.xml" in self.parts:
            self.shared = list(xml(self.parts["xl/sharedStrings.xml"]))
        self.rows = {}
        self.cells = {}
        for name in names:
            self.index(name)
        self.expand_shared_formulas()
        self.style_cache = {}

    def set_salary_month(self, month: int):
        """Retarget the salary sheet in memory while preserving workbook part order."""
        if type(month) is not int or not 1 <= month <= 12:
            raise PayrollError("薪酬模板月份必须为 1 至 12")
        old, new = self.salary, f"{month}月薪酬"
        if old == new:
            return
        reference = re.compile(rf"'{re.escape(old)}'!|(?<![\w']){re.escape(old)}!")

        def replace(expression):
            # Excel string literals are values, not sheet references.
            parts = re.split(r'("(?:[^"]|"")*")', expression)
            return "".join(part if index % 2 else reference.sub(
                lambda match: f"'{new}'!" if match[0].startswith("'") else new+"!", part)
                for index, part in enumerate(parts))

        def formulas(root):
            changed = False
            for node in root.iter():
                if (isinstance(node.tag, str) and node.text and
                        ET.QName(node).localname in {"f", "formula", "formula1", "formula2", "definedName"}):
                    updated = replace(node.text)
                    if updated != node.text:
                        node.text = updated
                        changed = True
            return changed

        for sheet in self.root.find(Q+"sheets"):
            if sheet.get("name") == old:
                sheet.set("name", new)
        formulas(self.root)
        for root in self.sheets.values():
            formulas(root)
        # Chart and other OOXML formulas can also refer to the salary sheet.
        live_parts = {"xl/workbook.xml", *self.targets.values()}
        for path, content in self.parts.items():
            if not path.endswith(".xml") or path in live_parts:
                continue
            root = xml(content)
            changed = formulas(root)
            if path == "docProps/app.xml":
                titles = root.find("{http://schemas.openxmlformats.org/officeDocument/2006/extended-properties}TitlesOfParts")
                if titles is not None:
                    for node in titles.iter():
                        if node.text == old:
                            node.text = new
                            changed = True
            if changed:
                self.parts[path] = serialize(root)
        # Calc cache capture relies on these mappings keeping the original order.
        for attribute in ("targets", "sheets", "rows", "cells"):
            mapping = getattr(self, attribute)
            setattr(self, attribute, {new if key == old else key: value for key, value in mapping.items()})
        self.salary = new

    def expand_shared_formulas(self):
        # Excel compresses repeated formulas into an anchor and empty followers.
        # Expand in place before copying/subsetting rows, preserving their caches.
        for sheet, cells in self.cells.items():
            shared = [(ref, cell.find(Q+"f")) for ref, cell in cells.items()
                      if cell.find(Q+"f") is not None and cell.find(Q+"f").get("t") == "shared"]
            anchors = {}
            for ref, formula in shared:
                group = formula.get("si")
                if not group:
                    raise PayrollError(f"{sheet}!{ref} 共享公式缺少分组标识")
                if formula.text:
                    if group in anchors or not formula.get("ref"):
                        raise PayrollError(f"{sheet}!{ref} 共享公式的主公式或范围无效")
                    try:
                        bounds = range_boundaries(formula.get("ref"))
                        left, top, right, bottom = bounds
                        if not (1 <= left <= right <= 120 and 1 <= top <= bottom <= 800):
                            raise ValueError("invalid shared range")
                    except (TypeError, ValueError) as exc:
                        raise PayrollError(f"{sheet}!{ref} 共享公式范围无效") from exc
                    anchors[group] = (ref, formula.text, bounds)
            for ref, formula in shared:
                source = anchors.get(formula.get("si"))
                if source is None:
                    raise PayrollError(f"{sheet}!{ref} 共享公式缺少主公式")
                origin, expression, (left, top, right, bottom) = source
                col, row = coordinates(ref)
                if not (left <= column_index_from_string(col) <= right and top <= row <= bottom):
                    raise PayrollError(f"{sheet}!{ref} 不在共享公式范围内")
                try:
                    formula.text = Translator("="+expression, origin=origin).translate_formula(ref)[1:]
                except Exception as exc:
                    raise PayrollError(f"{sheet}!{ref} 共享公式无法展开") from exc
                for attr in ("t", "si", "ref"):
                    formula.attrib.pop(attr, None)

    def index(self, sheet):
        sheet_data = self.sheets[sheet].find(Q+"sheetData")
        self.rows[sheet] = {int(row.get("r")):row for row in sheet_data}
        self.cells[sheet] = {c.get("r"):c for row in sheet_data for c in row if c.tag == Q+"c"}
        if len(self.cells[sheet]) > 65_000:
            raise PayrollError(f"{sheet} 超出本版支持的单元格数量")
        for address in self.cells[sheet]:
            letter, row = coordinates(address)
            if row > 800 or column_index_from_string(letter) > 120:
                raise PayrollError(f"{sheet} 包含超出模板范围的单元格")

    def values(self, sheet, ref):
        cell = self.cells[sheet].get(ref)
        if cell is None:
            return None
        dtype = cell.get("t")
        v = cell.findtext(Q+"v")
        if dtype == "s":
            return self.string(self.shared[int(v)])
        if dtype == "inlineStr":
            return self.string(cell.find(Q+"is"))
        if dtype in ("str", "e") or v is None:
            return v
        if dtype == "b":
            return v == "1"
        try:
            return Decimal(v)
        except Exception:
            return v

    @staticmethod
    def string(node):
        return "".join(x.text or "" for x in node.iter(Q+"t")) if node is not None else ""

    def formula(self, sheet, ref):
        cell = self.cells[sheet].get(ref)
        return cell.findtext(Q+"f") if cell is not None else None

    def ensure(self, sheet, ref, style_from=None):
        if ref in self.cells[sheet]:
            return self.cells[sheet][ref]
        _, index = coordinates(ref)
        row = self.rows[sheet].get(index)
        if row is None:
            row = ET.SubElement(self.sheets[sheet].find(Q+"sheetData"), Q+"row", r=str(index))
            self.rows[sheet][index] = row
        cell = ET.SubElement(row, Q+"c", r=ref)
        if style_from is not None:
            src = self.cells[sheet].get(style_from)
            if src is not None and src.get("s") is not None:
                cell.set("s", src.get("s"))
        self.cells[sheet][ref] = cell
        return cell

    def put(self, sheet, ref, value=None, *, formula=None, style_from=None):
        cell = self.ensure(sheet, ref, style_from)
        for node in list(cell):
            if node.tag in {Q+"v",Q+"f",Q+"is"}:
                cell.remove(node)
        cell.attrib.pop("t",None)
        if formula is not None:
            ET.SubElement(cell,Q+"f").text = formula.removeprefix("=")
            return
        if value is None or value == "":
            return
        if isinstance(value,(date, datetime)):
            value=to_excel(value)
        if isinstance(value,bool):
            cell.set("t","b")
            ET.SubElement(cell,Q+"v").text = str(int(value))
        elif isinstance(value,(int,float,Decimal)):
            ET.SubElement(cell,Q+"v").text = str(value)
        else:
            cell.set("t","inlineStr")
            node=ET.SubElement(ET.SubElement(cell,Q+"is"),Q+"t")
            node.set("{"+XML+"}space", "preserve")
            node.text = str(value)

    def people(self, sheet, col, start, aliases):
        result={}
        for row in sorted(self.rows[sheet]):
            if row < start:
                continue
            name=identity(self.values(sheet,f"{col}{row}"),aliases)
            if not name:
                continue
            if name in result:
                raise PayrollError(f"{sheet} 的 {name} 重复")
            result[name]=row
        return result

    def subset_rows(self, sheet, positions, wanted, start, terminal, *, keep_values=True):
        # Keep header and auxiliary data separate from the employee grid.
        impl = {r: row for r,row in self.rows[sheet].items() if r >= start}
        first = next(iter(positions.values()))
        extras = {r:[deepcopy(c) for c in row if column_index_from_string(coordinates(c.get("r"))[0])>terminal]
                  for r,row in impl.items()}
        for row in impl.values():
            row.getparent().remove(row)
        sheet_data = self.sheets[sheet].find(Q+"sheetData")
        for r, name in enumerate(wanted,start):
            old_r=positions.get(name, first)
            source=impl[old_r]
            dest=ET.SubElement(sheet_data,Q+"row",**{**source.attrib,"r":str(r)})
            for c in source:
                letter,_=coordinates(c.get("r"))
                if column_index_from_string(letter)>terminal:
                    continue
                duplicate=deepcopy(c)
                address=f"{letter}{r}"
                duplicate.set("r",address)
                formula=duplicate.find(Q+"f")
                if formula is not None and old_r!=r:
                    formula.text=Translator("="+formula.text,origin=c.get("r")).translate_formula(address)[1:]
                if (not keep_values or name not in positions) and formula is None:
                    for child in list(duplicate):
                        duplicate.remove(child)
                    duplicate.attrib.pop("t",None)
                dest.append(duplicate)
        self.index(sheet)
        for r, cells in extras.items():
            for aux in cells:
                target=self.ensure(sheet,aux.get("r"))
                target.getparent().replace(target,aux)
                self.cells[sheet][aux.get("r")]=aux

    def style(self, sheet, ref):
        c=self.cells[sheet].get(ref)
        return self.xfs[int(c.get("s",0))] if c is not None else self.xfs[0]

    @staticmethod
    def blank_style(xf):
        al=xf.find(Q+"alignment")
        return all(xf.get(k,"0")=="0" for k in ("fontId","fillId","borderId","numFmtId")) and (al is None or not al.get("horizontal"))

    @staticmethod
    def visible(xf):
        al=xf.find(Q+"alignment")
        return tuple(xf.get(k,"0") for k in ("fontId","fillId","borderId","numFmtId")), tuple(sorted(al.attrib.items())) if al is not None else ()

    def apply_style(self, cell, donor, *, lock=None, wrap=False, fmt=None):
        xf=deepcopy(donor)
        if lock is not None:
            protection=xf.find(Q+"protection")
            if protection is None:
                protection=ET.SubElement(xf,Q+"protection")
            protection.set("locked","1" if lock else "0")
            xf.set("applyProtection","1")
        if wrap:
            al=xf.find(Q+"alignment")
            if al is None:
                al=ET.SubElement(xf,Q+"alignment")
            al.set("wrapText","1")
            al.set("vertical","center")
            al.attrib.pop("shrinkToFit",None)
            xf.set("applyAlignment","1")
        if fmt is not None:
            xf.set("numFmtId",str(fmt))
            xf.set("applyNumberFormat","1")
        priority={Q+"alignment":0,Q+"protection":1,Q+"extLst":2}
        xf[:]=sorted(xf,key=lambda n:priority.get(n.tag,9))
        key=ET.tostring(xf)
        if key not in self.style_cache:
            self.style_cache[key]=str(len(self.xfs))
            self.xfs.append(xf)
        cell.set("s",self.style_cache[key])

    def optional_number_format(self):
        formats = self.styles.find(Q+"numFmts")
        if formats is None:
            formats = ET.Element(Q+"numFmts")
            self.styles.insert(0, formats)
        code = "General;-General;;@"
        for entry in formats:
            if entry.get("formatCode") == code:
                return int(entry.get("numFmtId"))
        index = max((int(entry.get("numFmtId")) for entry in formats), default=163) + 1
        index = max(164, index)
        ET.SubElement(formats, Q+"numFmt", numFmtId=str(index), formatCode=code)
        formats.set("count", str(len(formats)))
        return index

    def format_body(self, sheet, start, end, last_column, skip=()):
        for i in range(1,last_column+1):
            col=get_column_letter(i)
            if col in skip:
                continue
            refs=[f"{col}{r}" for r in range(start,end+1) if f"{col}{r}" in self.cells[sheet]]
            styles=[self.style(sheet,ref) for ref in refs]
            available=[xf for xf in styles if not self.blank_style(xf)]
            if not available:
                continue
            common=Counter(self.visible(xf) for xf in available).most_common(1)[0][0]
            donor=next(xf for xf in available if self.visible(xf)==common)
            for ref,xf in zip(refs,styles):
                if self.blank_style(xf):
                    self.apply_style(self.cells[sheet][ref],donor)

    def protect(self, sheet, editable):
        root=self.sheets[sheet]
        existing=root.find(Q+"sheetProtection")
        if existing is not None:
            root.remove(existing)
        element=ET.Element(Q+"sheetProtection", sheet="1", objects="1", scenarios="1",
                           selectLockedCells="0",selectUnlockedCells="0",sort="0",autoFilter="0")
        root.insert(root.index(root.find(Q+"sheetData"))+1,element)
        for ref,c in self.cells[sheet].items():
            self.apply_style(c,self.style(sheet,ref),lock=c.find(Q+"f") is not None or not editable(ref))

    def unlock_all(self):
        """Make the HR master fully editable, including blank cells and formulas."""
        for protection in list(self.root.findall(Q+"workbookProtection")):
            self.root.remove(protection)
        for root in self.sheets.values():
            for tag in ("sheetProtection", "protectedRanges"):
                for element in list(root.findall(Q+tag)):
                    root.remove(element)
        # Include style zero and row/column styles so empty cells are unlocked too.
        for container in ("cellXfs", "cellStyleXfs"):
            entries=self.styles.find(Q+container)
            if entries is None:
                continue
            for xf in entries:
                protection=xf.find(Q+"protection")
                if protection is None:
                    protection=ET.SubElement(xf,Q+"protection")
                protection.set("locked","0")
                protection.set("hidden","0")
                xf.set("applyProtection","1")
                priority={Q+"alignment":0,Q+"protection":1,Q+"extLst":2}
                xf[:]=sorted(xf,key=lambda node:priority.get(node.tag,9))
        for protection in self.styles.iter(Q+"protection"):
            protection.set("locked","0")
            protection.set("hidden","0")
        self.style_cache.clear()

    def resize_condition(self, sheet, col, last):
        pattern=re.compile(rf"^{col}1:{col}(\d+)$")
        for rule in self.sheets[sheet].findall(Q+"conditionalFormatting"):
            refs=rule.get("sqref","").split()
            for i,ref in enumerate(refs):
                match=pattern.fullmatch(ref)
                if match and match[1]!="1048576":
                    refs[i]=f"{col}1:{col}{last}"
            rule.set("sqref"," ".join(refs))

    def columns(self, sheet, additions):
        root=self.sheets[sheet]
        cols=root.find(Q+"cols")
        if cols is None:
            cols=ET.Element(Q+"cols")
            root.insert(root.index(root.find(Q+"sheetData")),cols)
        for lo,hi,width in additions:
            for col in list(cols):
                mn,mx=int(col.get("min")),int(col.get("max"))
                if mx<lo or mn>hi:
                    continue
                if mn<lo:
                    part=deepcopy(col);part.set("max",str(lo-1));cols.append(part)
                if mx>hi:
                    part=deepcopy(col);part.set("min",str(hi+1));cols.append(part)
                cols.remove(col)
            ET.SubElement(cols,Q+"col",min=str(lo),max=str(hi),width=str(width), customWidth="1")
        cols[:]=sorted(cols,key=lambda c:int(c.get("min")))

    def validation(self,sheet,range_,kind,formula,operator=None):
        root=self.sheets[sheet]
        box=root.find(Q+"dataValidations")
        if box is None:
            box=ET.Element(Q+"dataValidations")
            later={"hyperlinks","printOptions","pageMargins","pageSetup","headerFooter","rowBreaks","colBreaks","drawing","legacyDrawing","extLst"}
            i=next((i for i,n in enumerate(root) if ET.QName(n).localname in later),len(root))
            root.insert(i,box)
        for child in list(box):
            if child.get("sqref","").split(":")[0]==range_.split(":")[0]:
                box.remove(child)
        dv=ET.SubElement(box,Q+"dataValidation",type=kind,sqref=range_,showErrorMessage="1",allowBlank="1")
        if operator:
            dv.set("operator",operator)
        ET.SubElement(dv,Q+"formula1").text=formula
        box.set("count",str(len(box)))

    def calc_copy(self, path: Path):
        temp=Workbook()
        temp.remove(temp.active)
        for sheet,cells in self.cells.items():
            ws=temp.create_sheet(sheet)
            for ref,cell in cells.items():
                f=cell.find(Q+"f")
                if f is not None:
                    if not f.text or f.get("t") in {"array","shared","dataTable"}:
                        raise PayrollError(f"{sheet}!{ref} 使用未支持的共享或数组公式")
                    checked_formula(f.text,self.sheets)
                    ws[ref]="="+f.text
                else:
                    val=self.values(sheet,ref)
                    if val is not None:
                        ws[ref]=float(val) if isinstance(val,Decimal) else val
                        if isinstance(val,str):
                            ws[ref].data_type="s"
        self.payslip_check_copy(temp)
        temp.save(path)

    def payslip_check_copy(self, book):
        """Recalculate the existing payslip formulas for each selectable employee."""
        audit=book.create_sheet("工资单验算")
        forms={ref:cell.findtext(Q+"f") for ref,cell in self.cells["工资单"].items() if cell.find(Q+"f") is not None}
        employees=self.people(self.salary,"B",3,{})
        lookup_pattern=re.compile(r"('"+re.escape(self.salary)+r"'!)\$?([A-Z]+)\$?(\d+):\$?([A-Z]+)\$?(\d+)")
        for index,name in enumerate(employees):
            offset=40*index
            audit[f"F{7+offset}"]=name
            audit[f"F{7+offset}"].data_type="s"
            for ref,expr in forms.items():
                # Relative references refer to the current slip block; payroll references stay fixed.
                relative=lookup_pattern.sub(lambda m:f"{m[1]}${m[2]}${m[3]}:${m[4]}${m[5]}",expr.replace("$",""))
                col,row=coordinates(ref)
                destination=f"{col}{row+offset}"
                audit[destination]=Translator("="+relative,origin=ref).translate_formula(destination)

    def capture_caches(self, recalculated):
        with ZipFile(recalculated) as z:
            strings=list(xml(z.read("xl/sharedStrings.xml"))) if "xl/sharedStrings.xml" in z.namelist() else []
            for index,sheet in enumerate(self.sheets,1):
                recalc=xml(z.read(f"xl/worksheets/sheet{index}.xml"))
                cache={c.get("r"):c for c in recalc.iter(Q+"c")}
                for ref,cell in self.cells[sheet].items():
                    if cell.find(Q+"f") is None:
                        continue
                    updated=cache.get(ref)
                    if updated is None:
                        raise PayrollError(f"{sheet}!{ref} 重算结果缺失")
                    kind=updated.get("t","n")
                    value=updated.findtext(Q+"v")
                    if kind=="e":
                        raise PayrollError(f"{sheet}!{ref} 重算错误 {value}")
                    if kind=="s":
                        value=self.string(strings[int(value)]);kind="str"
                    elif kind=="inlineStr":
                        value=self.string(updated.find(Q+"is"));kind="str"
                    self.cache(sheet,ref,value,kind)
            audited={c.get("r"):c for c in xml(z.read("xl/worksheets/sheet6.xml")).iter(Q+"c")}
            for index,(name,r) in enumerate(self.people(self.salary,"B",3,{}).items()):
                for ref,salary_col in (("F12","BM"),("D20","S")):
                    col,row=coordinates(ref)
                    checked=audited.get(f"{col}{row+40*index}")
                    if checked is None or checked.get("t","n")!="n":
                        raise PayrollError(f"{name} 的工资单 {ref} 重算异常")
                    amount=Decimal(checked.findtext(Q+"v") or "0")
                    original=self.values(self.salary,f"{salary_col}{r}") or Decimal(0)
                    if not isinstance(original,Decimal) or abs(amount-original)>Decimal(".005"):
                        raise PayrollError(f"{name} 工资单 {ref} 与薪酬表 {salary_col}{r} 不一致")

    def cache(self,sheet,ref,value,kind):
        cell=self.cells[sheet][ref]
        for tag in ("v","is"):
            old=cell.find(Q+tag)
            if old is not None:
                cell.remove(old)
        if kind=="n":
            cell.attrib.pop("t",None)
        else:
            cell.set("t",kind)
        ET.SubElement(cell,Q+"v").text = value

    def save(self,path):
        for name,root in self.sheets.items():
            sd=root.find(Q+"sheetData")
            sd[:]=sorted(sd,key=lambda row:int(row.get("r")))
            for row in sd:
                row[:]=sorted(row, key=lambda c: (0,column_index_from_string(coordinates(c.get("r"))[0])) if c.tag==Q+"c" else (1,0))
            # Inline the used strings, then remove the table (it may contain other department staff).
            if self.shared:
                for c in root.iter(Q+"c"):
                    if c.get("t")!="s":
                        continue
                    v=c.find(Q+"v")
                    copy=deepcopy(self.shared[int(v.text)])
                    copy.tag=Q+"is";c.replace(v,copy);c.set("t","inlineStr")
            dim=root.find(Q+"dimension")
            coords=[coordinates(c.get("r")) for c in sd.iter(Q+"c")]
            if dim is not None and coords:
                last=max(coords,key=lambda p:column_index_from_string(p[0]))[0]
                dim.set("ref",f"A1:{last}{max(p[1] for p in coords)}")
            self.parts[self.targets[name]]=serialize(root)
        for suffix in ("sharedStrings","calcChain"):
            self.parts.pop(f"xl/{suffix}.xml",None)
            for rel in list(self.rels):
                if rel.get("Type","").endswith("/"+suffix):
                    self.rels.remove(rel)
        types=xml(self.parts["[Content_Types].xml"])
        for entry in list(types):
            if entry.get("PartName") in {"/xl/sharedStrings.xml","/xl/calcChain.xml"}:
                types.remove(entry)
        self.parts["[Content_Types].xml"]=serialize(types)
        cp=self.root.find(Q+"calcPr")
        if cp is not None:
            cp.set("calcMode","auto");cp.set("fullCalcOnLoad","1");cp.set("forceFullCalc","1")
        order={Q+"alignment":0,Q+"protection":1,Q+"extLst":2}
        for xf in self.xfs:
            xf[:]=sorted(xf,key=lambda child:order.get(child.tag,9))
        self.xfs.set("count",str(len(self.xfs)))
        self.parts["xl/styles.xml"]=serialize(self.styles)
        self.parts["xl/workbook.xml"]=serialize(self.root)
        self.parts["xl/_rels/workbook.xml.rels"]=serialize(self.rels)
        with ZipFile(path,"w",compression=ZIP_DEFLATED) as z:
            for name,data in self.parts.items():
                z.writestr(name,data)


def recalculate(books, folder: Path, soffice: str):
    executable=shutil.which(soffice)
    if not executable:
        raise PayrollError("本机未配置 LibreOffice Calc，请设置 PAYROLL_SOFFICE")
    inputs=folder/"calc-input"
    outputs=folder/"calc-output"
    inputs.mkdir();outputs.mkdir()
    paths=[]
    for i,book in enumerate(books):
        path=inputs/f"w{i}.xlsx"
        book.calc_copy(path)
        paths.append(path)
    command=[executable,f"-env:UserInstallation={(folder/'calc-profile').as_uri()}",
             "--headless","--convert-to","xlsx","--outdir",str(outputs),*map(str,paths)]
    try:
        subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, timeout=150, check=True)
    except (subprocess.SubprocessError,OSError) as exc:
        raise PayrollError("本地工作簿重算未完成") from exc
    for book,path in zip(books,paths):
        result=outputs/path.name
        if not result.is_file():
            raise PayrollError("重算未生成全部文件")
        book.capture_caches(result)

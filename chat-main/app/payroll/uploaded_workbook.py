"""Filter the uploaded OOXML package without rebuilding the user's workbook.

Employee coordinates stay fixed so absolute, cross-sheet and external formulas
retain their meaning. Removed records are erased before empty rows are hidden.
Only the summary and payslip display caches are refreshed on a disposable copy.
"""
from collections import Counter
from copy import deepcopy
from decimal import Decimal
from io import BytesIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from lxml import etree as ET
from openpyxl import Workbook
from openpyxl.formula.translate import Translator
from openpyxl.utils import column_index_from_string

from .inputs import NON_PERSON, PayrollError, clean
from .workbook import (NativeWorkbook, PART_LIMIT, Q, REL, checked_formula,
                       coordinates, part_path, recalculate, serialize, xml)


class UploadedWorkbook(NativeWorkbook):
    """Use the existing cell helpers without the calculation-template schema."""

    def __init__(self, path, salary):
        self.path = path
        self.salary = salary
        with ZipFile(path) as archive:
            if sum(item.file_size for item in archive.infolist()) > PART_LIMIT:
                raise PayrollError("工资文件解压后的大小超限。")
            self.parts = {item.filename: archive.read(item) for item in archive.infolist()}
        self.root = xml(self.parts["xl/workbook.xml"])
        self.rels = xml(self.parts["xl/_rels/workbook.xml.rels"])
        targets = {item.get("Id"): item.get("Target") for item in self.rels}
        self.targets = {item.get("name"): part_path("xl", targets[item.get("{"+REL+"}id")])
                        for item in self.root.find(Q+"sheets")}
        self.sheets = {name: xml(self.parts[target]) for name, target in self.targets.items()
                       if xml(self.parts[target]).find(Q+"sheetData") is not None}
        self.shared = list(xml(self.parts["xl/sharedStrings.xml"])) if "xl/sharedStrings.xml" in self.parts else []
        self.rows, self.cells = {}, {}
        self.removed = {name: set() for name in self.sheets}
        self.display_cells = set()
        for name in self.sheets:
            self.index(name)
        # Expand shared followers before removing a possible anchor, keeping caches.
        for name, cells in self.cells.items():
            shared = [(ref, cell.find(Q+"f")) for ref, cell in cells.items()
                      if cell.find(Q+"f") is not None and cell.find(Q+"f").get("t") == "shared"]
            anchors = {node.get("si"): (ref, node.text) for ref, node in shared if node.text}
            for ref, node in shared:
                origin, expression = anchors[node.get("si")]
                node.text = Translator("="+expression, origin=origin).translate_formula(ref)[1:]
                node.attrib.clear()

    def index(self, sheet):
        self.rows[sheet] = {int(row.get("r")): row for row in self.sheets[sheet].find(Q+"sheetData")}
        self.cells[sheet] = {cell.get("r"): cell for row in self.rows[sheet].values()
                             for cell in row if cell.tag == Q+"c"}

    def erase(self, sheet, row, first=1, last=16384):
        element = self.rows[sheet].get(row)
        if element is None:
            return
        for cell in list(element):
            if cell.tag != Q+"c":
                continue
            ref = cell.get("r")
            column = column_index_from_string(coordinates(ref)[0])
            if first <= column <= last:
                # Retain the cell's original style, but no formula, text or cache.
                for child in list(cell):
                    cell.remove(child)
                cell.attrib.pop("t", None)
                self.removed[sheet].add(ref)

    def hide_empty_rows(self, sheet, start):
        for number, row in self.rows[sheet].items():
            if number >= start and not any(self.values(sheet, cell.get("r")) is not None
                                          or cell.find(Q+"f") is not None for cell in row if cell.tag == Q+"c"):
                row.set("hidden", "1")

    def filter_people(self, sheet, column, start, wanted, *, last=16384):
        for row in self.rows[sheet]:
            name = clean(self.values(sheet, f"{column}{row}"))
            if row >= start and name and not NON_PERSON.match(name) and name not in wanted:
                self.erase(sheet, row, last=last)
            elif row >= start and name in wanted:
                self.rows[sheet][row].attrib.pop("hidden", None)
        self.hide_empty_rows(sheet, start)

    def set_selector(self, wanted):
        if "工资单" not in self.sheets or "F7" not in self.cells["工资单"]:
            return
        self.put("工资单", "F7", wanted[0])
        # A contiguous list outside the original printed slip avoids blank options
        # while keeping every employee formula at its original cell coordinates.
        start = max(self.rows["工资单"], default=40) + 2
        for offset, name in enumerate(wanted):
            row = start + offset
            self.put("工资单", f"F{row}", name)
            self.rows["工资单"][row].set("hidden", "1")
        names = self.root.find(Q+"definedNames")
        if names is None:
            names = ET.Element(Q+"definedNames")
            self.root.insert(self.root.index(self.root.find(Q+"sheets"))+1, names)
        for node in list(names):
            if node.get("name") == "EmployeeNames":
                names.remove(node)
        ET.SubElement(names, Q+"definedName", name="EmployeeNames").text = f"'工资单'!$F${start}:$F${start+len(wanted)-1}"
        self.validation("工资单", "F7", "list", "EmployeeNames")

    def filter_external_caches(self, wanted, all_names):
        for path, data in list(self.parts.items()):
            if not path.startswith("xl/externalLinks/") or not path.endswith(".xml"):
                continue
            root = xml(data)
            sheet_names = [node.get("val", "") for node in root.iter(Q+"sheetName")]
            for table in root.iter(Q+"sheetData"):
                # Excel may store a logical row in several row elements. Identify
                # its employee across every fragment before deleting all fragments.
                columns = Counter()
                fragments = {}
                for row in table:
                    fragments.setdefault(row.get("r"), []).append(row)
                for cell in table.iter(Q+"cell"):
                    if clean(cell.findtext(Q+"v")) in all_names:
                        columns[column_index_from_string(coordinates(cell.get("r"))[0])] += 1
                if not columns:
                    continue
                primary = columns.most_common(1)[0][0]
                identities = {}
                for row_number, rows in fragments.items():
                    for row in rows:
                        for cell in row:
                            if cell.tag == Q+"cell" and column_index_from_string(coordinates(cell.get("r"))[0]) == primary:
                                identities[row_number] = clean(cell.findtext(Q+"v"))
                sheet_id = int(table.get("sheetId", "0"))
                title = sheet_names[sheet_id] if sheet_id < len(sheet_names) else ""
                start = 6 if title == "考勤" else 3 if title == "people-List" or title.endswith("月薪酬") else 1
                for row, name in identities.items():
                    caption = "".join(name.lower().split())
                    if caption in {"姓名", "中文姓名", "姓名name", "name", "员工姓名", "員工姓名"}:
                        start = max(start, int(row)+1)
                for row_number, name in identities.items():
                    if int(row_number) >= start and name and name not in wanted and not NON_PERSON.match(name):
                        for row in fragments[row_number]:
                            table.remove(row)
            self.parts[path] = serialize(root)

    def filter_annotations(self, others):
        for sheet, target in self.targets.items():
            if sheet not in self.sheets:
                continue
            root = self.sheets[sheet]
            for hyperlink in list(root.findall(Q+"hyperlinks/"+Q+"hyperlink")):
                if hyperlink.get("ref") in self.removed[sheet]:
                    hyperlink.getparent().remove(hyperlink)
            rel_path = str(Path(target).parent).replace("\\", "/") + "/_rels/" + Path(target).name + ".rels"
            if rel_path not in self.parts:
                continue
            for relationship in xml(self.parts[rel_path]):
                if not relationship.get("Type", "").endswith("/comments"):
                    continue
                path = part_path(target.rsplit("/", 1)[0], relationship.get("Target"))
                comments = xml(self.parts[path])
                for comment in list(comments.iter(Q+"comment")):
                    text = "".join(comment.itertext())
                    if comment.get("ref") in self.removed[sheet] or any(name in text for name in others):
                        comment.getparent().remove(comment)
                self.parts[path] = serialize(comments)

    def calc_copy(self, path):
        """Evaluate display formulas against saved payroll, never external sources."""
        shadow = Workbook()
        shadow.remove(shadow.active)
        for name, cells in self.cells.items():
            sheet = shadow.create_sheet(name)
            for ref, cell in cells.items():
                expression = cell.findtext(Q+"f")
                if (name, ref) in self.display_cells and expression:
                    checked_formula(expression, self.sheets)
                    sheet[ref] = "="+expression
                else:
                    value = self.values(name, ref)
                    if value is not None:
                        sheet[ref] = float(value) if isinstance(value, Decimal) else value
                        if isinstance(value, str):
                            sheet[ref].data_type = "s" if cell.get("t") != "e" else "e"
        shadow.save(path)

    def capture_caches(self, path):
        with ZipFile(path) as archive:
            strings = list(xml(archive.read("xl/sharedStrings.xml"))) if "xl/sharedStrings.xml" in archive.namelist() else []
            for index, sheet in enumerate(self.sheets, 1):
                cells = {cell.get("r"): cell for cell in xml(archive.read(f"xl/worksheets/sheet{index}.xml")).iter(Q+"c")}
                for name, ref in self.display_cells:
                    if name != sheet:
                        continue
                    cell = cells.get(ref)
                    if cell is None:
                        raise PayrollError(f"{sheet}!{ref} 拆分后的显示结果缺失。")
                    kind, value = cell.get("t", "n"), cell.findtext(Q+"v")
                    if kind == "s":
                        value, kind = self.string(strings[int(value)]), "str"
                    elif kind == "inlineStr":
                        value, kind = self.string(cell.find(Q+"is")), "str"
                    if kind == "e":
                        raise PayrollError(f"{sheet}!{ref} 拆分后的公式出现 {value}，请核对总表公式。")
                    self.cache(sheet, ref, value, kind)

    def bytes(self):
        for name, root in self.sheets.items():
            rows = root.find(Q+"sheetData")
            rows[:] = sorted(rows, key=lambda row: int(row.get("r")))
            for row in rows:
                row[:] = sorted(row, key=lambda c: column_index_from_string(coordinates(c.get("r"))[0]) if c.tag == Q+"c" else 16385)
            for cell in root.iter(Q+"c"):
                if cell.get("t") == "s":
                    value = cell.find(Q+"v")
                    inline = deepcopy(self.shared[int(value.text)])
                    inline.tag = Q+"is"
                    cell.replace(value, inline)
                    cell.set("t", "inlineStr")
            self.parts[self.targets[name]] = serialize(root)
        # Shared strings and calc-chain entries can retain removed employee records.
        types = xml(self.parts["[Content_Types].xml"])
        for suffix in ("sharedStrings", "calcChain"):
            self.parts.pop(f"xl/{suffix}.xml", None)
            for relationship in list(self.rels):
                if relationship.get("Type", "").endswith("/"+suffix):
                    self.rels.remove(relationship)
            for item in list(types):
                if item.get("PartName") == f"/xl/{suffix}.xml":
                    types.remove(item)
        settings = self.root.find(Q+"workbookPr")
        if settings is not None:
            settings.set("updateLinks", "never")
        calculation = self.root.find(Q+"calcPr")
        if calculation is not None:
            calculation.set("calcMode", "auto")
        self.parts["[Content_Types].xml"] = serialize(types)
        self.parts["xl/workbook.xml"] = serialize(self.root)
        self.parts["xl/_rels/workbook.xml.rels"] = serialize(self.rels)
        data = BytesIO()
        with ZipFile(data, "w", ZIP_DEFLATED) as archive:
            for name, content in self.parts.items():
                archive.writestr(name, content)
        return data.getvalue()


def filter_uploaded_book(source, rows, all_rows, department, departments):
    # Re-index a fresh XML tree. deepcopy of lxml elements referenced both from
    # sheets and cell indexes does not preserve their shared object identity.
    book = UploadedWorkbook(source.path, source.salary)
    wanted_rows = {row.number for row in rows}
    all_names = {row.employee for row in all_rows if row.employee}
    wanted = {row.employee for row in rows if row.employee}
    # Uploads can be saved with active filters. Keep their dropdown/range and
    # original dimensions, but show every employee included in this store.
    for root in book.sheets.values():
        for filtering in root.findall(Q+"autoFilter"):
            for condition in list(filtering):
                filtering.remove(condition)
        settings = root.find(Q+"sheetPr")
        if settings is not None:
            settings.attrib.pop("filterMode", None)
    for number in wanted_rows:
        book.rows[book.salary][number].attrib.pop("hidden", None)
    approval_names = {number: clean(book.values(book.salary, f"CF{number}")) for number in book.rows[book.salary]}
    separate_approvals = any(name in all_names for name in approval_names.values())
    # CF:CI is an independent approval table in older templates, but contains
    # ordinary per-employee calculated fields in the current uploaded template.
    separate_approvals |= any("姓名" in approval_names.get(row, "") for row in (1, 2))
    for row in all_rows:
        if row.number not in wanted_rows:
            if separate_approvals:
                book.erase(book.salary, row.number, 1, 83)
                book.erase(book.salary, row.number, 88)
            else:
                book.erase(book.salary, row.number)
    if separate_approvals:
        for row, name in approval_names.items():
            if row >= 2 and name and name not in wanted and "姓名" not in name and not NON_PERSON.match(name):
                book.erase(book.salary, row, 84, 87)
    book.hide_empty_rows(book.salary, min(row.number for row in all_rows))
    for sheet in book.sheets:
        if sheet == book.salary or sheet in {"汇总表", "工资单"}:
            continue
        known = {"people-List": ("E", 3), "考勤": ("A", 6)}.get(sheet)
        if known is None:
            keys = Counter(coordinates(ref)[0] for ref in book.cells[sheet]
                           if clean(book.values(sheet, ref)) in all_names)
            if not keys:
                continue
            col = keys.most_common(1)[0][0]
            start = min(coordinates(ref)[1] for ref in book.cells[sheet]
                        if coordinates(ref)[0] == col and clean(book.values(sheet, ref)) in all_names)
            known = col, start
        book.filter_people(sheet, *known, wanted)
    if "汇总表" in book.sheets:
        for row in book.rows["汇总表"]:
            caption = clean(book.values("汇总表", f"A{row}"))
            if caption in set(departments) - {department}:
                book.erase("汇总表", row)
        book.hide_empty_rows("汇总表", 3)
    if wanted:
        book.set_selector(list(dict.fromkeys(row.employee for row in rows if row.employee)))
    for name in ("汇总表", "工资单"):
        for ref, cell in book.cells.get(name, {}).items():
            expression = cell.findtext(Q+"f")
            if expression and "[" not in expression:
                book.display_cells.add((name, ref))
    book.filter_external_caches(wanted, all_names)
    book.filter_annotations(all_names - wanted)
    return book


def refresh_output_caches(books):
    selected = [book for book in books if book.display_cells]
    if selected:
        with TemporaryDirectory(prefix="wuyu-store-") as temporary:
            recalculate(selected, Path(temporary), os.getenv("PAYROLL_SOFFICE", "soffice"))

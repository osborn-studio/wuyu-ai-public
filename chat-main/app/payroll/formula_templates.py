from __future__ import annotations

from datetime import date
from io import BytesIO
import json
from pathlib import Path
import re

from openpyxl import Workbook
from openpyxl.formula.tokenizer import TokenizerError
from openpyxl.formula.translate import Translator, TranslatorError
from openpyxl.styles import Protection
from openpyxl.utils import column_index_from_string, get_column_letter

from .inputs import PayrollError, bounded_xlsx
from .workbook import checked_formula

FORMULA_SHEET = "薪酬公式"
FORMULA_FILE = "formula-overrides.json"
FORMULA_COLUMNS = tuple(get_column_letter(i) for i in range(35, 66))  # AI to BM
ANNUAL_LEAVE_PENDING = "年假工资待补平均日薪"


def annual_leave_formula(row):
    return (
        f'IF(L{row}="FT",IF(AND(ISNUMBER(G{row}),G{row}>0,G{row}<=E{row},AF{row}<>0),'
        f'ROUND(M{row}/30*AF{row},2),0),'
        f'IF(AND(OR(L{row}="LTPT",L{row}="LT/PT"),OR(SUM(T{row})<>0,SUM(AF{row})<>0)),'
        f'IF(AND(ISNUMBER(CJ{row}),CJ{row}>0),ROUND(SUM(T{row},AF{row})*CJ{row},2),'
        f'"{ANNUAL_LEAVE_PENDING}"),0))'
    )


def default_salary_formula(column, expression, row, period):
    """Upgrade only known legacy defaults; uploaded HR formulas are applied last."""
    if not expression or period < date(2026, 10, 1):
        return expression
    if column == "AV" and ('"计算"' in expression or re.search(rf"AF{row}\*AU{row}", expression)):
        return annual_leave_formula(row)
    if column == "AP":
        # Preserve the template's exception, foreign-worker guard and eligibility
        # formula verbatim. Only the obsolete approval-table gate is removed.
        eligibility = (rf'IF\(OR\(B{row}="(?:[^"]|"")*",BZ{row}="外劳"\),0,'
                       rf'IF\(AND\(L{row}="FT",\(E{row}-F{row}\)<122,\(E{row}-F{row}\)>91,'
                       rf'OR\(G{row}="",G{row}=0\)\),2000,0\)\)')
        legacy = re.fullmatch(
            rf'\+?IF\(COUNTIFS\(\$CF\$2:\$CF\$\d+,B{row},\$CH\$2:\$CH\$\d+,"已确认"\)>0,'
            rf'({eligibility}),0\)', expression)
        if legacy:
            return legacy[1]
    return expression


def active_formula_file(root, period):
    if not root or not period:
        return None
    return max((path for path in Path(root).glob(f"*/{FORMULA_FILE}")
                if path.is_file() and re.fullmatch(r"20\d\d-(?:0[1-9]|1[0-2])", path.parent.name)
                and path.parent.name <= period), default=None, key=lambda path: path.parent.name)


def load_formulas(path):
    if path is None:
        return {}
    try:
        data = json.loads(path.read_bytes())
        if not isinstance(data, dict) or not all(col in FORMULA_COLUMNS and isinstance(value, str)
                                                 and value for col, value in data.items()):
            raise ValueError("invalid formula file")
    except (UnicodeError, ValueError) as exc:
        raise PayrollError("本期公式覆盖配置无法读取，请重新上传公式模板") from exc
    return data


def formula_headers(book):
    return {col: book.values(book.salary, f"{col}2") for col in FORMULA_COLUMNS
            if isinstance(book.values(book.salary, f"{col}2"), str)}


def export_formula_template(book, overrides, period):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = FORMULA_SHEET
    edits = {col: default_salary_formula(col, book.formula(book.salary, f"{col}3"), 3, period)
             for col in ("AP", "AV")}
    edits.update(overrides)
    # The upload grid uses the same cell addresses as the salary worksheet.
    sheet.column_dimensions.group("A", "AH", hidden=True)
    for col, title in formula_headers(book).items():
        sheet[f"{col}2"] = title
        cell = sheet[f"{col}3"]
        if edits.get(col):
            cell.value = "=" + edits[col]
        cell.protection = Protection(locked=False)
        sheet.column_dimensions[col].width = 19
    sheet.sheet_view.showFormulas = True
    sheet.sheet_view.topLeftCell = "AP1"
    sheet.sheet_view.selection[0].activeCell = "AP3"
    sheet.sheet_view.selection[0].sqref = "AP3"
    sheet.protection.sheet = True
    stream = BytesIO()
    workbook.save(stream)
    return stream.getvalue()


def translate_formula(expression, col, row):
    return Translator("=" + expression, origin=f"{col}3").translate_formula(f"{col}{row}")[1:]


def read_formula_template(path, book):
    allowed = formula_headers(book)
    uploaded = bounded_xlsx(path, data_only=False)
    try:
        if uploaded.sheetnames != [FORMULA_SHEET]:
            raise PayrollError("请选择从算薪页下载的单页「薪酬公式」模板")
        sheet = uploaded[FORMULA_SHEET]
        if (sheet.max_row or 0) > 3 or (sheet.max_column or 0) > column_index_from_string(FORMULA_COLUMNS[-1]):
            raise PayrollError("公式模板的列和行固定，请只修改第 3 行的现有薪酬公式")
        updates = {}
        headers = set()
        sheet_names = "|".join(map(re.escape, (FORMULA_SHEET, book.salary)))
        local = re.compile(rf"(?<![\w'])(?:'(?:{sheet_names})'|(?:{sheet_names}))!")
        for row in sheet.iter_rows():
            for cell in row:
                if cell.value is None:
                    continue
                col = cell.column_letter
                if col not in allowed or cell.row not in (2, 3):
                    raise PayrollError(f"{cell.coordinate} 不在可维护的薪酬列中")
                if cell.row == 2:
                    if cell.value != allowed[col]:
                        raise PayrollError(f"{cell.coordinate} 的列标题已变更，请使用固定列标题")
                    headers.add(col)
                    continue
                if cell.data_type != "f" or not isinstance(cell.value, str):
                    raise PayrollError(f"{cell.coordinate} 请填写 Excel 公式")
                if col not in headers:
                    raise PayrollError(f"{col}2 缺少对应列标题")
                expression = cell.value[1:].strip()
                if not expression or len(expression) > 8192:
                    raise PayrollError(f"{cell.coordinate} 公式为空或超过 Excel 长度限制")
                # Unqualify references to the formula sheet or the selected month.
                pieces = re.split(r'("(?:[^"]|"")*")', expression)
                expression = "".join(piece if i % 2 else local.sub("", piece) for i, piece in enumerate(pieces))
                try:
                    checked_formula(expression, book.sheets)
                    translate_formula(expression, col, 4)
                except (PayrollError, TokenizerError, TranslatorError, ValueError) as exc:
                    raise PayrollError(f"{cell.coordinate} 无法使用该公式：{exc}") from exc
                updates[col] = expression
    finally:
        uploaded.close()
    if not updates:
        raise PayrollError("请在第 3 行至少填写一条薪酬公式")
    return updates

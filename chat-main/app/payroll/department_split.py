"""Split the uploaded workbook, preserving its layout, formulas and saved payroll."""
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re
from zipfile import ZIP_DEFLATED, ZipFile

from .engine import safe_name
from .inputs import NON_PERSON, PayrollError, bounded_xlsx, clean, excel_date, labels
from .uploaded_workbook import UploadedWorkbook, filter_uploaded_book, refresh_output_caches

MONTH = re.compile(r"(?<!\d)(20\d{2})[-./_年 ]?(0[1-9]|1[0-2])(?!\d)")
PAYROLL_SHEET = re.compile(r"薪酬|薪[资資]|工[资資]|payroll", re.IGNORECASE)
MONTHLY_SHEET = re.compile(r"(?:0?[1-9]|1[0-2])月(?:薪酬|薪[资資]|工[资資])")
UNASSIGNED = "待分配"
AMOUNTS = {
    "收入": ("totalearning", "总收入", "總收入", "工资总额", "工資總額", "应发合计", "應發合計", "grosspay"),
    "应付净薪": ("netpay", "应付净薪", "應付淨薪", "净薪", "淨薪", "实发工资", "實發工資", "实发金额", "實發金額"),
    "雇主MPF": ("雇主mpf", "僱主mpf", "mpf僱主", "mpf雇主", "雇主供款", "僱主供款", "employermpf"),
    "员工MPF": ("员工mpf", "員工mpf", "雇员mpf", "僱員mpf", "mpf僱員", "mpf雇员", "雇员供款", "僱員供款", "employeempf"),
    "工资成本": ("工资成本", "工資成本", "給与成本", "payrollcost"),
    "已确认支付": ("已确认支付", "已確認支付", "已付金额", "已付金額"),
    "扣已确认后待发": ("扣已确认后待发", "扣已確認後待發", "待发金额", "待發金額"),
    "法定假日工资": ("legalholidaypay", "法定假日工资", "法定假日工資"),
    "收入调整": ("incomeadjustment", "收入调整", "收入調整"),
    "年假工资": ("annualleavepayment", "年假工资", "年假工資"),
    "转正奖金": ("probationcompletionbonus", "转正祝贺金", "轉正祝賀金", "转正奖金", "轉正獎金"),
}
HEADINGS = {
    "employee": ("中文姓名", "员工姓名", "員工姓名", "姓名", "employeename", "staffname"),
    "staff_id": ("员工编号", "員工編號", "工号", "工號", "employeeid", "staffno"),
    "department": ("部门", "部門", "门店", "門店", "department"),
    "cost_department": ("成本部门", "成本部門", "成本门店", "成本門店", "费用承担部门", "費用承擔部門", "costdepartment"),
    "period": ("payrollperiod", "薪资月份", "薪資月份", "工资期", "工資期", "工资月份", "工資月份", "薪酬月份"),
    **AMOUNTS,
}


@dataclass(frozen=True)
class PayrollRow:
    values: tuple
    formats: tuple
    amounts: dict
    number: int
    employee: str


def declared_month(value):
    match = MONTH.search(clean(value))
    if match:
        return f"{match[1]}-{match[2]}"
    day = excel_date(value)
    return f"{day:%Y-%m}" if day else None


def find_payroll_detail(workbook, period):
    def priority(sheet):
        heading = sheet.title
        monthly = MONTHLY_SHEET.fullmatch(heading)
        requested = bool(monthly and period and int(heading.split("月")[0]) == int(period[-2:]))
        return (sheet.sheet_state != "visible", not requested, not monthly, not PAYROLL_SHEET.search(heading))

    for sheet in sorted(workbook.worksheets, key=priority):
        sheet.reset_dimensions()
        rows = sheet.iter_rows()
        for row in rows:
            headers = tuple(cell.value for cell in row)
            fields = labels(headers, HEADINGS)
            for i, header in enumerate(headers):
                caption = clean(header).lower()
                if caption == "name":
                    fields.setdefault("employee", i)
                elif caption in {"store", "shop", "branch"}:
                    fields.setdefault("department", i)
            has_identity = "employee" in fields or "staff_id" in fields
            has_department = "department" in fields or "cost_department" in fields
            has_amount = not AMOUNTS.keys().isdisjoint(fields)
            if (has_identity or has_department) and (has_amount or has_department and PAYROLL_SHEET.search(sheet.title)):
                return sheet.title, headers, fields, rows
    raise PayrollError("未识别到总表里的工资明细。请检查姓名、部门和工资列的表头。")


def numeric_value(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        amount = Decimal(str(value).strip().replace(",", ""))
    except InvalidOperation:
        return None
    return amount if amount.is_finite() else None


def read_salary_values(upload, requested_period):
    workbook = bounded_xlsx(upload)
    try:
        title, headers, fields, rows = find_payroll_detail(workbook, requested_period)
        groups = defaultdict(list)
        saved_months = set()
        department_column = fields.get("department")
        cost_column = fields.get("cost_department")
        amount_columns = {key: fields[key] for key in AMOUNTS if key in fields}
        for cells in rows:
            kept = cells[:len(headers)]
            values = tuple(cell.value if cell.data_type != "e" else None for cell in kept)
            values += (None,) * (len(headers) - len(values))
            employee = clean(values[fields["employee"]]) if "employee" in fields else ""
            staff = clean(values[fields["staff_id"]]) if "staff_id" in fields else ""
            department = clean(values[cost_column]) if cost_column is not None else ""
            if not department and department_column is not None:
                department = clean(values[department_column])
            first_text = next((clean(value) for value in values if isinstance(value, str) and clean(value)), "")
            is_header = (employee and employee == clean(headers[fields["employee"]])
                         or staff and staff == clean(headers[fields["staff_id"]]))
            if NON_PERSON.match(employee or first_text) or is_header:
                continue
            amounts = {key: numeric_value(values[index]) for key, index in amount_columns.items()}
            if not (employee or staff or department and any(value is not None for value in amounts.values())):
                continue
            if "period" in fields and (saved := declared_month(values[fields["period"]])):
                saved_months.add(saved)
            if "工资成本" not in amount_columns and {"收入", "雇主MPF"} <= amounts.keys():
                gross, employer = amounts["收入"], amounts["雇主MPF"]
                amounts["工资成本"] = gross + employer if gross is not None and employer is not None else None
            formats = tuple(getattr(cell, "number_format", None) for cell in kept)
            number = next(cell.row for cell in cells if getattr(cell, "row", None))
            groups[department or UNASSIGNED].append(PayrollRow(values, formats, amounts, number, employee))
        if not groups:
            raise PayrollError("工资明细表没有可拆分的记录。")
        period = next(iter(saved_months)) if len(saved_months) == 1 else declared_month(upload.name) or requested_period
        return title, headers, amount_columns, groups, period
    finally:
        workbook.close()


def summarize(rows):
    result = {}
    for key in rows[0].amounts:
        saved = [row.amounts[key] for row in rows if row.amounts[key] is not None]
        result[key] = (sum(saved, Decimal(0)) if saved else None, len(rows) - len(saved))
    return result


def split_department_workbook(upload: Path, requested_period: str | None, folder: Path):
    title, headers, amount_columns, groups, period = read_salary_values(upload, requested_period)
    pending = []
    all_rows = [row for values in groups.values() for row in values]
    all_totals = summarize(all_rows)
    source = UploadedWorkbook(upload, title)
    books = {department: filter_uploaded_book(source, rows, all_rows, department, groups)
             for department, rows in groups.items()}
    refresh_output_caches(list(books.values()))
    files, departments, used_names = [], [], set()
    original = "回传总表/" + upload.name
    prefix = "香港工资" + (period.replace("-", "") if period else "")
    with ZipFile(folder / "payroll.zip", "w", ZIP_DEFLATED) as archive:
        for department, rows in groups.items():
            dept_totals = summarize(rows)
            stem = f"{prefix}({safe_name(department) or '门店'})"
            filename = f"{stem}{upload.suffix.lower()}"
            duplicate = 2
            while filename.casefold() in used_names:
                filename = f"{stem}-{duplicate}{upload.suffix.lower()}"
                duplicate += 1
            used_names.add(filename.casefold())
            relative = "分部门工资/" + filename
            archive.writestr(relative, books[department].bytes())
            files.append(relative)
            departments.append({"department":department, "people":len(rows), **report_amounts(dept_totals)})
            missing = sum(count for _, count in dept_totals.values())
            if missing:
                pending.append(f"「{department}」有 {missing} 项金额待核，缺少有效的已保存结果。门店文件保留原单元格与公式，请核对上传总表。")
        if UNASSIGNED in groups:
            pending.append(f"{len(groups[UNASSIGNED])} 条明细的门店归属待核，已列入「待分配」文件。")
        archive.write(upload, original)
        files.append(original)
        report = {
            "period":period, "stage":"split", "status":"已按门店拆分", "people":len(all_rows),
            "totals":report_amounts(all_totals), "departments":departments, "files":files,
            "pending":pending, "attentionItems":pending,
            "uploadedMaster":{"name":original, "sha256":hashlib.sha256(upload.read_bytes()).hexdigest()},
        }
        archive.writestr("核验报告.json", json.dumps(report, ensure_ascii=False, indent=2))
    return report


def report_amounts(totals):
    return {caption: str(amount) if amount is not None else None for caption, (amount, _) in totals.items()}

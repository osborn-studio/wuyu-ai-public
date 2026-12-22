from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
import re

from .inputs import NON_PERSON, PayrollError, at, clean, document, excel_date, identity, number, workbook_rows, exclude_employee


HEADERS = {
    "name": ("姓名", "员工姓名", "員工姓名", "中文姓名", "Employee Name"),
    "staff_id": ("工号", "工號", "员工编号", "員工編號", "员工号", "Staff No", "Employee ID"),
    "period": ("工资期", "工資期", "薪资期", "薪資期", "薪酬月份", "归属月份", "歸屬月份", "工资月份", "Payroll Period"),
    "payment_date": ("支付日期", "付款日期", "实付日期", "實付日期", "已付日期", "結清日期", "结清日期", "结算日期", "結算日期", "Payment Date"),
    "paid": ("已付金额", "已付金額", "实付金额", "實付金額", "实际支付金额", "實際支付金額", "已付净薪", "已付淨薪",
             "已结算金额", "已結算金額", "已结清金额", "已結清金額", "Amount Paid"),
    "department": ("成本部门", "成本部門", "费用归属", "費用歸屬", "部门", "部門", "Cost Department"),
    "end": ("离职日期", "離職日期", "Termination Date"),
    "gross": ("工资总额", "工資總額", "总收入", "總收入", "应付总额", "應付總額", "税前工资", "Gross Pay"),
    "net": ("应付净薪", "應付淨薪", "应付净额", "應付淨額", "净薪", "淨薪", "Net Pay"),
    "employer_mpf": ("雇主MPF", "僱主MPF", "雇主供款", "僱主供款", "Employer MPF"),
    "employee_mpf": ("员工MPF", "員工MPF", "雇员供款", "僱員供款", "Employee MPF"),
    "status": ("付款状态", "付款狀態", "支付状态", "支付狀態", "结算状态", "結算狀態", "Payment Status"),
    "reference": ("付款编号", "付款編號", "支付流水号", "支付流水號", "交易编号", "交易編號", "Payment Reference"),
    "note": ("结算备注", "結算備註", "备注", "備註", "Notes"),
}
CONFIRMED = {"已付款", "已支付", "已付", "已结算", "已結算", "已结清", "已結清", "部分支付", "部分付款", "paid", "partial"}


def header_key(value):
    return re.sub(r"\s+", "", re.sub(r"\((?:HKD|港元)\)$", "", clean(value), flags=re.I).lower())


HEADER_FIELDS = {header_key(title): field for field, aliases in HEADERS.items() for title in aliases}


def period_key(value):
    if day := excel_date(value):
        return day.strftime("%Y-%m")
    text = clean(value)
    if match := re.fullmatch(r"(20\d\d)[年/.-]?(0?[1-9]|1[0-2])月?", text):
        return f"{match[1]}-{int(match[2]):02}"
    return None


@dataclass
class Settlement:
    name: str
    staff_id: str = ""
    department: str = ""
    end: date | None = None
    gross: Decimal | None = None
    net: Decimal | None = None
    employer_mpf: Decimal | None = None
    employee_mpf: Decimal | None = None
    payments: list[dict] = field(default_factory=list)

    @property
    def paid(self):
        return sum((Decimal(p["amount"]) for p in self.payments), Decimal(0))


def separate_personal_uploads(paths):
    """A shared upload entry can contain attendance, payments, or both sheets."""
    attendance, payments = [], []
    for path in paths:
        has_payment = has_attendance = False
        for _, rows in workbook_rows(path):
            for row in rows[:15]:
                fields = {HEADER_FIELDS.get(header_key(value)) for value in row}
                has_payment |= bool({'name','staff_id'} & fields and {'period','payment_date','paid'} <= fields)
                has_attendance |= any(clean(value) in {'值勤小時','值勤小时'} for value in row)
        if has_payment:
            payments.append(path)
        if has_attendance or not has_payment:
            attendance.append(path)
    return attendance, payments


def read_settlements(paths, period, people, aliases, *, excluded=None):
    records, documents, pending = {}, [], []
    staff_names = {clean(p.get("C")): name for name, p in people.items() if clean(p.get("C"))}
    payment_keys = set()
    same_day = {}
    for path in paths:
        found = False
        for sheet, rows in workbook_rows(path):
            for index, row in enumerate(rows[:15]):
                columns = {field: i for i, title in enumerate(row) if (field := HEADER_FIELDS.get(header_key(title)))}
                if not ({"name", "staff_id"} & columns.keys() and {"period", "payment_date", "paid"} <= columns.keys()):
                    continue
                found = True
                imported = skipped = 0
                for row_index, values in enumerate(rows[index+1:], index+2):
                    value = lambda key: at(values, columns.get(key))
                    name = identity(value("name"), aliases)
                    staff_id = clean(value("staff_id"))
                    if (not name and not staff_id) or NON_PERSON.match(name):
                        continue
                    location = f"{path.name}/{sheet}!{row_index}行"
                    try:
                        wage_period = period_key(value("period"))
                        if wage_period is None:
                            raise PayrollError(f"{location} 的工资期无效，请提供年和月")
                        if wage_period != period:
                            skipped += 1
                            continue
                        status = clean(value("status")).lower()
                        if status and status not in CONFIRMED:
                            pending.append(f"{name or '工号 '+staff_id} 的付款状态为「{status}」，本次待发工资尚未扣除这笔款。请确认是否已支付。")
                            continue
                        roster_name = staff_names.get(staff_id) if staff_id else None
                        if roster_name and name and roster_name != name:
                            raise PayrollError(f"{location} 的工号与姓名不一致，请核对两份资料")
                        name = name or roster_name
                        if not name:
                            raise PayrollError(f"{location} 的工号未匹配花名册，请同时提供姓名")
                        roster_id = clean(people.get(name, {}).get("C"))
                        if staff_id and roster_id and staff_id != roster_id:
                            raise PayrollError(f"{location} 的工号与花名册不一致")
                        paid_on = excel_date(value("payment_date"))
                        paid = number(value("paid"), f"{location} 已付金额")
                        if paid_on is None or paid <= 0:
                            if excluded is not None:
                                raise PayrollError("付款记录缺少有效支付日期或已付金额，无法核实待发扣减")
                            pending.append(f"{name} 的付款记录缺有效支付日期或已付金额。请补齐，以便从待发工资中扣除。")
                            continue
                        reference = clean(value("reference"))
                        key = (name, reference or paid_on)
                        day = (name, paid_on)
                        if key in payment_keys or (day in same_day and (not reference or not same_day[day])):
                            raise PayrollError(f"{location} 可能重复付款记录。同一员工的同日多笔付款需要不同流水号")
                        payment_keys.add(key)
                        same_day[day] = bool(reference)
                        if staff_id:
                            staff_names[staff_id] = name
                        record = records.setdefault(name, Settlement(name))
                        end = excel_date(value("end"))
                        if value("end") not in ("", None) and end is None:
                            raise PayrollError(f"{location} 的离职日期无效")
                        fields = {"staff_id": staff_id, "department": clean(value("department")), "end": end}
                        for key in ("gross", "net", "employer_mpf", "employee_mpf"):
                            if value(key) not in (None, ""):
                                fields[key] = number(value(key), f"{location} {key}")
                        for key, item in fields.items():
                            existing = getattr(record, key)
                            if item in (None, ""):
                                continue
                            if existing not in (None, "") and existing != item:
                                raise PayrollError(f"{location} 对同一员工提供的结算资料有冲突")
                            setattr(record, key, item)
                        record.payments.append({"date": paid_on.isoformat(), "amount": str(paid), "reference": reference,
                                                "source": location, "note": clean(value("note"))})
                        imported += 1
                    except PayrollError as exc:
                        if excluded is None:
                            raise
                        exclude_employee(excluded, pending, name, str(exc), location)
                        linked = staff_names.get(staff_id) if staff_id else None
                        if linked and linked != name:
                            exclude_employee(excluded, pending, linked, "付款记录的姓名或工号有冲突，无法核实待发扣减", location)

                documents.append(document(path, sheet, "已结算薪资", imported, row, columns.values(), outsidePeriod=skipped))
                break
        if not found:
            raise PayrollError(f"{path.name} 未识别到已结算台账字段，请核对姓名或工号、工资期、支付日期和已付金额。考勤表请上传到「门店考勤」或「个人考勤」入口")
    if excluded is not None:
        records = {name: record for name, record in records.items() if name not in excluded}
    return records, documents, pending

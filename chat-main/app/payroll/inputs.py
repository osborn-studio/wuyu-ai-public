from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import hashlib
from pathlib import Path
import re
import unicodedata
from zipfile import ZipFile

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from pydantic import BaseModel, ConfigDict, Field, model_validator
import xlrd


class PayrollError(ValueError):
    """An input or a workbook requires human attention."""

    def __init__(self, message, *, source=""):
        super().__init__(message)
        self.source = source


class SourceChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sheet: str | None = None
    use_day_numbers: bool = False
    evidence: str = ""

    @model_validator(mode="after")
    def require_date_evidence(self):
        if self.use_day_numbers and not self.evidence.strip():
            raise ValueError("确认使用列日序时须记录依据")
        return self


class EmployeeCorrection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    evidence: str = Field(min_length=1, max_length=350)
    employment_type: str | None = None
    rate: Decimal | None = Field(default=None, gt=0)
    start: date | None = None
    end: date | None = None
    department: str | None = None
    fixed_monthly: bool = False
    use_template_master: bool = False
    average_daily_rate: Decimal | None = Field(default=None, gt=0)
    holiday_pay: Decimal | None = Field(default=None, ge=0)
    income_adjustment: Decimal | None = Field(default=None, ge=0)
    deduction_adjustment: Decimal | None = Field(default=None, ge=0)
    note: str | None = None


class RunPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    aliases: dict[str, str] = Field(default_factory=dict)
    attendance_sources: dict[str, SourceChoice] = Field(default_factory=dict)
    employees: dict[str, EmployeeCorrection] = Field(default_factory=dict)
    use_period_template_inputs: bool = False


@dataclass
class Attendance:
    daily: dict[int, Decimal] = field(default_factory=dict)
    fields: dict[str, object] = field(default_factory=dict)
    sources: list[str] = field(default_factory=list)
    field_sources: dict[str, str] = field(default_factory=dict)


@dataclass
class Sources:
    people: dict[str, dict[str, object]]
    master_sources: dict[str, str]
    average_daily: dict[str, Decimal]
    housing: dict[str, Decimal]
    special_sources: dict[str, str]
    attendance: dict[str, Attendance]
    observations: list[str]
    pending: list[str]
    documents: list[dict]
    attendance_audit: list[str] = field(default_factory=list)
    excluded: dict[str, list[str]] = field(default_factory=dict)


def exclude_employee(excluded, pending, name, reason, source=""):
    label = name or f"未填写姓名（{source}）"
    detail = f"{reason}（资料位置：{source}）" if source else reason
    reasons = excluded.setdefault(label, [])
    if detail not in reasons:
        reasons.append(detail)
        pending.append(f"{label}未计入本次工资表：{detail}。请修正或补齐资料后，重新上传计算。")


MASTER_LABELS = {
    "C": ("staffno", "employeeid", "员工编号", "員工編號", "编号", "編號", "工号", "工號"),
    "D": ("employmentstatus", "就业状态"),
    "E": ("姓名", "员工姓名", "員工姓名", "中文姓名", "employeename"),
    "F": ("nickname",),
    "G": ("surname",),
    "H": ("givenname",),
    "J": ("department", "部门", "部門"),
    "K": ("dateofemployment", "入职日期", "入職日期"),
    "L": ("position", "职位", "職位"),
    "M": ("employmenttype", "用工类型", "用工類型"),
    "N": ("basicsalary", "基本工资", "基本工資"),
    "Q": ("gender",),
    "R": ("country/region",),
    "S": ("dateofbirth", "出生日期"),
    "Y": ("bankcode", "银行代码", "銀行代碼"),
    "Z": ("bankbranchcode", "银行分行", "銀行分行"),
    "AA": ("bankaccountno", "银行账号", "銀行帳號"),
    "AB": ("terminationdate", "离职日期", "離職日期"),
    "AC": ("reasonfortermination",),
    "AD": ("dateofconfirmation",),
    "AE": ("mpfscheme",),
    "AF": ("schemestartdate",),
    "AG": ("retirementdate",),
    "AH": ("employeecontributiondate",),
    "AI": ("employercontributiondate",),
    "AN": ("备注", "備註"),
    "AO": ("是否外劳", "是否外勞", "外劳标记", "外勞標記"),
}

ATTENDANCE_LABELS = {
    "AL": ("年假余额", "年假餘額"),
    "AM": ("勤工津贴", "勤工津貼"),
    "AN": ("新年賞金", "新年奖金"),
    "AO": ("新婚/生育賀禮", "新婚/生育贺礼"),
    "AP": ("推薦人数", "推荐人数", "推薦人數"),
    "AQ": ("複数店舗手当",),
    "AR": ("転正祝賀金", "转正祝贺金"),
    "AS": ("新人表現獎金", "新人表现奖金"),
    "AT": ("有薪休息日",),
    "AU": ("法定假日",),
    "AV": ("有薪年假",),
    "AW": ("生日假",),
    "AX": ("恩恤假",),
    "AY": ("婚假",),
    "AZ": ("子女假日",),
    "BA": ("考試假", "考试假"),
    "BB": ("病假(带薪", "病假(帶薪"),
    "BC": ("工傷假", "工伤假"),
    "BD": ("產假", "产假"),
    "BE": ("侍產假", "侍产假"),
    "BF": ("無薪法定假日", "无薪法定假日"),
    "BG": ("無薪假", "无薪假"),
    "BH": ("兼職是否調薪", "兼职是否调薪"),
    "BI": ("請輸入調整後時薪", "请输入调整后时薪"),
    "BJ": ("用工類型是否調整", "用工类型是否调整"),
    "BK": ("請選擇調整後用工類型", "请选择调整后用工类型"),
    "BL": ("是否借調其他門店", "是否借调其他门店"),
    "BM": ("請選擇費用承擔部門", "请选择费用承担部门"),
}

# These template inputs are eligibility marks, not monetary amounts.
ATTENDANCE_MARKER_FIELDS = {"AM", "AN", "AO", "AQ", "AR", "AS"}
NUMERIC_ATTENDANCE_FIELDS = {"AL", "AP", *(get_column_letter(c) for c in range(46, 60))}
OFFICE_DEPARTMENTS = {"总经理室", "總經理室", "办公室", "辦公室"}


def employment_code(value):
    return clean(value).upper().replace("LT/PT", "LTPT")


def office_monthly(record, correction=None):
    department = correction.department if correction and correction.department is not None else record.get("J")
    employment = correction.employment_type if correction and correction.employment_type is not None else record.get("M")
    return clean(department) in OFFICE_DEPARTMENTS and employment_code(employment) == "FT"


def attendance_value(column, value, source=""):
    label = ATTENDANCE_LABELS[column][0]
    if column in ATTENDANCE_MARKER_FIELDS:
        if value in (None, "", 0):
            return value
        if clean(value) == "○":
            return "○"
        raise PayrollError(f"考勤表中的「{label}」应选择“○”或留空，请核对该单元格", source=source)
    if column in NUMERIC_ATTENDANCE_FIELDS:
        try:
            return number(value, f"考勤表中的「{label}」")
        except PayrollError as exc:
            raise PayrollError(str(exc), source=source) from exc
    return value

PERSON_HEADER = re.compile(r"(?:員工姓名|员工姓名|姓名)")
NON_PERSON = re.compile(r"^(?:[合總总小]計|[合總总小]计|备注|備註|说明|說明|填寫|填写|假期|備考|注意|[一二三四五六七八九十]+[、.]|Powered by |AT\d+\s+-\s+ATHSummary|示例甲店\s+\d{2}/)", re.I)
SUPPLEMENT_LABELS = {
    "name": ("员工姓名", "員工姓名", "姓名"),
    "AP": ("平均日薪", "法定假日平均日薪", "过去12个月平均日薪", "過去12個月平均日薪",
           "过去12个月平均日工资", "過去12個月平均日工資", "12个月平均日薪", "12個月平均日薪"),
    "AQ": ("住房津贴补发", "住房津貼補發", "住房补发", "住房補發", "住宿補發", "住宿补发"),
}


def clean(value: object) -> str:
    return unicodedata.normalize("NFKC", str(value or "")).strip()


def identity(value: object, aliases: dict[str, str]) -> str:
    name = clean(value)
    if name in aliases:
        return clean(aliases[name])
    # Excel staff labels can append Latin nicknames after a Chinese name.
    match = re.fullmatch(r"([\u3400-\u9fff·]{2,12})\s*[A-Za-z].*", name)
    if match:
        name = match[1]
    return clean(aliases.get(name, name))


def excel_date(value: object) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%Y/%m/%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(value.strip(), fmt).date()
        except ValueError:
            continue
    return None


def number(value: object, source: str) -> Decimal:
    if value in (None, ""):
        return Decimal(0)
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise PayrollError(f"{source} 不是有效数值") from exc
    if not result.is_finite() or result < 0:
        raise PayrollError(f"{source} 需要非负数值")
    return result


def labels(row, wanted) -> dict[str, int]:
    mapped = {}
    for target, aliases in wanted.items():
        for i, v in enumerate(row):
            text = re.sub(r"\s+", "", clean(v).lower())
            if any(text.startswith(a) or a.isascii() and a in text for a in aliases):
                mapped[target] = i
                break
    return mapped


def bounded_xlsx(path: Path, *, data_only=True):
    with ZipFile(path) as z:
        if len(z.infolist()) > 2500 or sum(i.file_size for i in z.infolist()) > 60 * 1024 * 1024:
            raise PayrollError(f"{path.name} 解压后超出工作簿限制")
    return load_workbook(path, read_only=True, data_only=data_only, keep_links=False)


def workbook_rows(path: Path):
    iterator = rows_from_xls if path.suffix.lower() == ".xls" else rows_from_xlsx
    return iterator(path)


def document(path, sheet, category, count, headers, columns, **details):
    return {
        "file": path.name,
        "sheet": sheet,
        "category": category,
        "records": count,
        "fields": list(dict.fromkeys(clean(at(headers, i)) for i in columns)),
        **details,
    }


def read_roster(roster_paths, period: date, plan: RunPlan, supplements, *, pending=None, excluded=None):
    # Direct inspections remain strict; batch imports collect employee issues.
    partial = excluded is not None
    pending = [] if pending is None else pending
    excluded = {} if excluded is None else excluded
    staff = {}
    locations = {}
    special_locations = {}
    daily, housing = {}, {}
    ids = {}
    documents = []
    for source in (*roster_paths, *supplements):
        is_roster = source in roster_paths
        found = False
        has_master = False
        for title, rows in workbook_rows(source):
            for index, row in enumerate(rows[:10]):
                key = labels(row, MASTER_LABELS)
                if {"E", "J", "K", "M", "N"} <= key.keys():
                    if not is_roster:
                        raise PayrollError(f"{source.name}/{title} 是员工花名册，请放到「花名册」入口")
                    if has_master:
                        raise PayrollError(f"{source.name} 含多张主档，请保留本期适用的主档工作表")
                    has_master = True
                    count = 0
                    for r, values in enumerate(rows[index+1:], index+2):
                        name = identity(at(values, key["E"]), plan.aliases)
                        staff_id = clean(at(values, key.get("C")))
                        location = f"{source.name}/{title}!{r}行"
                        if partial and not name and any(at(values, i) not in (None, "") for i in key.values()):
                            exclude_employee(excluded, pending, name, "花名册缺少姓名，无法匹配员工", location)
                        if not name or NON_PERSON.match(name):
                            continue
                        if name in staff or (staff_id and staff_id in ids):
                            if not partial:
                                raise PayrollError(f"{source.name}/{title} 有重复姓名或工号：{name}")
                            exclude_employee(excluded, pending, name, "花名册有重复姓名或工号，无法唯一确认员工", location)
                            if staff_id in ids and ids[staff_id] != name:
                                exclude_employee(excluded, pending, ids[staff_id], f"花名册工号与 {name} 重复", location)
                            continue
                        if staff_id:
                            ids[staff_id] = name
                        staff[name] = {c: at(values, i) for c, i in key.items()} | {"C": at(values, key.get("C")), "E": name}
                        locations[name] = f"{source.name}/{title}!{r}行"
                        count += 1
                    documents.append(document(source, title, "员工花名册", count, row, key.values()))
                    break
                special = labels(row, SUPPLEMENT_LABELS)
                for i, value in enumerate(row):
                    if re.search(r"(?:住房|住宿).{0,4}[补補][发發]", clean(value)):
                        special.setdefault("AQ", i)
                amounts = [col for col in ("AP", "AQ") if col in special]
                if "name" not in special or not amounts:
                    continue
                for column in amounts:
                    target, category = (daily, "LTPT 平均日薪") if column == "AP" else (housing, "住房补发")
                    declared_month = re.search(r"(?<!\d)(0?[1-9]|1[0-2])\s*月", clean(at(row, special[column])))
                    if declared_month and int(declared_month[1]) != period.month:
                        raise PayrollError(f"{source.name}/{title} 的{category}月份与所选工资期不一致")
                    count = 0
                    for idx, values in enumerate(rows[index+1:], index+2):
                        name = identity(at(values, special["name"]), plan.aliases)
                        value = at(values, special[column])
                        if not name or NON_PERSON.match(name) or value in (None, ""):
                            continue
                        location = f"{source.name}/{title}!{idx}行"
                        try:
                            if name in target:
                                raise PayrollError(f"{category}重复")
                            target[name] = number(value, category)
                        except PayrollError as exc:
                            if not partial:
                                raise PayrollError(f"{location} 的 {name} {exc}") from exc
                            exclude_employee(excluded, pending, name, str(exc), location)
                            continue
                        special_locations[f"{name}/{column}"] = location
                        count += 1
                    documents.append(document(source, title, category, count, row, [special["name"], special[column]]))
                found = True
                break
        if is_roster and not has_master:
            raise PayrollError(f"{source.name} 未识别到花名册主档，请检查字段和上传入口")
        if not is_roster and not found:
            raise PayrollError(f"{source.name} 未识别到平均日薪或住房补发字段，请检查上传入口")
    if not staff and not (partial and excluded):
        raise PayrollError("花名册表头已识别，但没有有效员工记录，请检查姓名列及其公式结果；员工编号可以为空")
    return staff, locations, daily, housing, special_locations, documents


def rows_from_xls(path: Path):
    workbook = xlrd.open_workbook(path, on_demand=True)
    try:
        for sheet in workbook.sheets():
            rows = []
            for index in range(min(1000, sheet.nrows)):
                row = sheet.row_values(index, end_colx=min(110, sheet.ncols))
                for col, kind in enumerate(sheet.row_types(index, end_colx=len(row))):
                    if kind == xlrd.XL_CELL_DATE:
                        row[col] = xlrd.xldate_as_datetime(row[col], workbook.datemode)
                rows.append(row)
            yield sheet.name, rows
    finally:
        workbook.release_resources()


def rows_from_xlsx(path: Path):
    workbook = bounded_xlsx(path)
    try:
        for sheet in workbook:
            yield sheet.title, list(sheet.iter_rows(max_col=110, max_row=min(1000, sheet.max_row or 1000), values_only=True))
    finally:
        workbook.close()


def at(row, index):
    return row[index] if index is not None and index < len(row) else None


def find_attendance_sheet(path: Path, period: date, choice: SourceChoice):
    candidates = []
    for sheet, rows in workbook_rows(path):
        if choice.sheet is not None and sheet != choice.sheet:
            continue
        if choice.sheet is None and any(part in sheet for part in ("實驗", "实验", "说明", "說明")):
            continue
        for row_idx, row in enumerate(rows[:10]):
            if not row_idx or not PERSON_HEADER.fullmatch(clean(at(row, 0))):
                continue
            positions = {}
            original_dates = []
            previous = rows[row_idx - 1]
            for col in range(1, len(previous)):
                day = excel_date(previous[col])
                if day is None or "小時" not in clean(at(row, col)) and "小时" not in clean(at(row, col)):
                    continue
                original_dates.append(day)
                if choice.use_day_numbers:
                    positions[len(original_dates)] = col
                elif day.year == period.year and day.month == period.month:
                    if day.day in positions:
                        raise PayrollError(f"{path.name} / {sheet} 有重复日期列")
                    positions[day.day] = col
            if not original_dates or not any(clean(at(r, 0)) and not NON_PERSON.match(clean(at(r, 0))) for r in rows[row_idx + 1:]):
                continue
            candidates.append((sheet, rows, row_idx, positions, original_dates))
            break
    if len(candidates) > 1:
        matching = [c for c in candidates if c[3]]
        if len(matching) == 1:
            candidates = matching
    if len(candidates) != 1:
        raise PayrollError(f"{path.name} 无法唯一识别考勤页，需在本期确认配置中指定工作表")
    return candidates[0]


def read_sources(roster: Path | list[Path], attendance_files: list[Path], period: date, days: int, plan: RunPlan,
                 *, supplements=(), personal_attendance=()) -> Sources:
    roster_paths = [roster] if isinstance(roster, Path) else roster
    observations, pending, audit = [], [], []
    excluded = {}
    people, masters, daily, housing, special, documents = read_roster(
        roster_paths, period, plan, supplements, pending=pending, excluded=excluded)
    attendance: dict[str, Attendance] = {}
    duplicate_employees = set()
    period_end = period.replace(day=days)
    personal_files = set(personal_attendance)
    for path in (*attendance_files, *personal_attendance):
        digest = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
        choice = plan.attendance_sources.get(digest) or plan.attendance_sources.get(path.name) or SourceChoice()
        sheet, rows, header, positions, dates = find_attendance_sheet(path, period, choice)
        if not positions:
            raise PayrollError(f"{path.name} / {sheet} 日期与工资期不一致，请核实原表或明确配置列日序依据")
        source_months = sorted({d.strftime("%Y-%m") for d in dates})
        if choice.use_day_numbers:
            audit.append(f"{path.name} / {sheet} 按确认的日序导入。依据：{choice.evidence}")
            observations.append(f"《{path.stem}》原表日期显示为{'、'.join(source_months)}，已按确认的实际日期计入{period.month}月考勤。")
        source_fields = labels(rows[header], ATTENDANCE_LABELS)
        leave_col = next((i for i, v in enumerate(rows[header-1]) if clean(v) in {"离职日期", "離職日期"}), None)
        hire_col = next((i for i, v in enumerate(rows[header-1]) if clean(v) in {"入職日期", "入职日期"}), None)
        total_col = next((i for i, v in enumerate(rows[header-1]) if clean(v) in {"總計", "总计", "合計", "合计"}), None)
        page_seen = set()
        total_discrepancies = 0
        for idx, row in enumerate(rows[header+1:], header+2):
            label = clean(at(row,0))
            loc = f"{path.name}/{sheet}!A{idx}"
            if not label and any(at(row, col) not in (None, "") for col in positions.values()):
                exclude_employee(excluded, pending, "", "考勤缺少姓名，无法匹配花名册", loc)
            if not label or NON_PERSON.match(label):
                continue
            name = identity(label, plan.aliases)
            if not name:
                continue
            loc = f"{path.name}/{sheet}!A{idx}"
            if name in page_seen:
                exclude_employee(excluded, pending, name, "同一考勤工作表姓名重复，无法唯一确认记录", loc)
                continue
            page_seen.add(name)
            try:
                has_hours = any(at(row, col) not in (None, "") for day, col in positions.items() if day <= days)
                hours = {}
                for day, col in positions.items():
                    if day > days:
                        continue
                    hour_source = f"{path.name}/{sheet}!{get_column_letter(col+1)}{idx}"
                    try:
                        hours[day] = number(at(row, col), f"{day}日工时")
                        if hours[day] > 24:
                            raise PayrollError("单日工时超过24小时")
                    except PayrollError as exc:
                        raise PayrollError(str(exc), source=hour_source) from exc
                fields, field_sources = {}, {}
                for target, col in source_fields.items():
                    value = at(row, col)
                    if value in ("", None, 0):
                        continue
                    field_sources[target] = f"{path.name}/{sheet}!{get_column_letter(col+1)}{idx}"
                    fields[target] = attendance_value(target, value, field_sources[target])
                for col, key in ((hire_col, "AJ"), (leave_col, "AK")):
                    when = excel_date(at(row,col))
                    if when:
                        fields[key] = when
                        field_sources[key] = f"{path.name}/{sheet}!{get_column_letter(col+1)}{idx}"
                if not has_hours:
                    record = people.get(name, {})
                    correction = plan.employees.get(name)
                    employment = employment_code(correction.employment_type if correction and correction.employment_type
                                                 else record.get("M"))
                    end = (correction.end if correction and correction.end else
                           excel_date(record.get("AB")) or fields.get("AK"))
                    has_paid_leave = period >= date(2026, 10, 1) and (
                        employment == "LTPT" and bool(fields.get("AV") or fields.get("AL"))
                        or employment == "FT" and bool(fields.get("AL") and end and end <= period_end)
                    )
                    if not has_paid_leave and not office_monthly(record, correction):
                        raise PayrollError("考勤工时全部为空，没有有效工时记录")
                hours_nonzero = {day: value for day,value in hours.items() if value}
                provided_total = at(row, total_col)
                daily_total = sum(hours.values(), Decimal(0))
                if isinstance(provided_total, (int, float)) and abs(Decimal(str(provided_total))-daily_total) > Decimal(".005"):
                    total_discrepancies += 1
                    audit.append(f"{loc} {name} 原表总工时 {provided_total}，每日合计 {daily_total}，按每日合计计薪。")
                current = attendance.setdefault(name, Attendance())
                if current.daily and hours_nonzero and current.daily == hours_nonzero:
                    duplicate_employees.add(name)
                    audit.append(f"{loc} {name} 与已导入的每日工时一致，工时计入一次。")
                else:
                    for day, value in hours_nonzero.items():
                        current.daily[day] = current.daily.get(day, Decimal(0)) + value
                        if current.daily[day] > 24:
                            raise PayrollError(f"{loc} 跨店合并后{day}日超过24小时")
                for key, value in fields.items():
                    if key in current.fields and current.fields[key] != value:
                        field_name = clean(at(rows[header], source_fields[key])) if key in source_fields else {"AJ":"入职日期","AK":"离职日期"}[key]
                        pending.append(f"{name} 的「{field_name}」在多份考勤资料中不一致，请确认以哪份为准。")
                        audit.append(f"{loc} {name}「{field_name}」与先前导入的考勤不一致。")
                    else:
                        current.fields[key] = value
                        current.field_sources[key] = field_sources[key]
                current.sources.append(loc)
            except PayrollError as exc:
                exclude_employee(excluded, pending, name, str(exc), exc.source or loc)
                attendance.setdefault(name, Attendance()).sources.append(loc)

        if total_discrepancies:
            observations.append(f"《{path.stem}》有 {total_discrepancies} 人的表内总工时与每日工时合计不一致，本批按每日工时合计计薪。")
        columns = [0, *positions.values(), *source_fields.values()]
        documents.append(document(path, sheet, "个人考勤" if path in personal_files or len(page_seen) == 1 else "门店考勤",
                                  len(page_seen), rows[header], columns, days=len(positions),
                                  sourceMonths=source_months,
                                  confirmedDayOrder=choice.use_day_numbers))
    if duplicate_employees:
        observations.append(f"{'、'.join(sorted(duplicate_employees))} 在多份考勤资料中的每日工时一致，每人的工时只计入一次。")
    return Sources(people, masters, daily, housing, special, attendance, observations, pending, documents, audit, excluded)

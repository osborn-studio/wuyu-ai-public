from __future__ import annotations

import calendar
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
from pathlib import Path
import re
from zipfile import ZIP_DEFLATED, ZipFile

from lxml import etree as ET
from openpyxl.utils import column_index_from_string, get_column_letter
from openpyxl.utils.datetime import from_excel

from .inputs import Attendance, PayrollError, RunPlan, clean, excel_date, identity, number, read_sources, exclude_employee, ATTENDANCE_LABELS
from .inputs import office_monthly, attendance_value, employment_code
from .formula_templates import default_salary_formula, load_formulas, translate_formula
from .settlements import Settlement, read_settlements
from .workbook import NativeWorkbook, Q, coordinates, recalculate

CENT=Decimal(".01")
MONEY={"收入":"BH","应付净薪":"BM","员工MPF":"BK","雇主MPF":"BJ","法定假日工资":"AU","收入调整":"AW"}
EMPLOYMENT_LABELS = {"FT": "全职", "PT": "兼职", "LTPT": "长期兼职"}
BANK_FIELD_LABELS = {"Y": "银行编号", "Z": "分行编号", "AA": "收款账号"}
MASTER_DATE_COLUMNS = {"S", "AF", "AG", "AH", "AI"}
OPTIONAL_ATTENDANCE_FIELDS = {
    "R":"AT", "S":"AU", "T":"AV", "U":"AW", "V":"AX", "W":"AY", "X":"AZ", "Y":"BA",
    "Z":"BB", "AA":"BC", "AB":"BD", "AC":"BE", "AD":"BF", "AE":"BG", "AF":"AL",
    "CA":"AM", "CB":"AN", "CC":"AO", "CD":"AP", "CE":"AQ",
}
BASE_FIELDS=("BD","BE","BF","BG","BU","BV","CQ","CR")
PAY_HEADERS={
    "CJ":"平均日薪（法定假日）","CK":"住房津贴补发","CL":"其他收入调整","CM":"调整扣减输入",
    "CN":"截至期末任职天数","CO":"MPF重点核对提示","CP":"历史MPF核对状态",
    "CQ":"历史工资1所属月份","CR":"历史工资2所属月份","CS":"业务备注原文",
}
MASTER_HEADERS={
    "AP":"平均日薪（法定假日）","AQ":"住房津贴补发（正数）","AR":"其他收入调整（正数）",
    "AS":"调整扣减输入（正数）","AT":"业务备注输入",
}
SETTLEMENT_HEADERS = {
    "CT": "已确认支付", "CU": "扣已确认后待发", "CV": "工资成本",
    "CW": "结算核对方式", "CX": "补录工资总额", "CY": "补录应付净薪",
    "CZ": "补录雇主MPF", "DA": "补录员工MPF",
}
SUMMARY_FORMULAS={
    "C":("J",),"D":("K",),"E":("AI",),"F":("AJ",),
    "G":tuple(get_column_letter(c) for c in range(37,47)),
    "H":("AU",),"I":("AV",),"J":("AW",),
    "K":("AX","AY","AZ","BA","BB"),"L":("BC",),"M":("BD","BE","BF","BG"),
    "N":("BH",),"O":("BI",),"P":("BJ",),"Q":("BK",),"R":("BL",),"S":("BM",),
}


def money(value):
    return Decimal(value or 0).quantize(CENT,rounding=ROUND_HALF_UP)


def iso_date(value):
    if isinstance(value,Decimal):
        return excel_date(from_excel(float(value)))
    return excel_date(value)


def get_period(period):
    if not re.fullmatch(r"20\d\d-(?:0[1-9]|1[0-2])",period):
        raise PayrollError("请选择 YYYY-MM 工资期")
    return date.fromisoformat(period+"-01")


def safe_name(value):
    return re.sub(r'[\x00-\x1f\\/:*?"<>|]',"_",value).strip(". ")[:90]


@dataclass
class Employee:
    name: str
    master: dict
    attendance: Attendance
    rate: Decimal | None
    housing: Decimal
    extra_income: Decimal
    deduction: Decimal
    manual_holiday_pay: Decimal | None
    note: str
    authority: dict
    start: date | None
    end: date | None
    master_source: str
    earliest: str
    settlement: Settlement | None = None
    settlement_only: bool = False

    @property
    def department(self):
        return self.master["J"]

    @property
    def employment_type(self):
        return self.master["M"]


def review_attendance_changes(employee, fields, employment, rate, correction, matched, pending):
    no_change = {"", "否", "无", "無", "0", "no", "false"}
    if clean(fields.get("BH")).lower() not in no_change and not (correction and correction.rate is not None):
        try:
            requested = number(fields.get("BI"), f"{employee} 申报时薪")
        except PayrollError:
            requested = Decimal(0)
        if requested > 0 and requested == rate and employment != "FT":
            matched["时薪"].append(employee)
        else:
            reported = f"申报时薪为 {requested:,} 港元" if requested > 0 else "考勤提到调薪，但缺有效的新时薪"
            current = "月薪" if employment == "FT" else "时薪"
            pending.append(f"{employee} {reported}，本次按花名册{current} {rate:,} 港元计算。"
                           "请确认生效日期，以及是否需要按变更前后的标准分段计薪。")
    if clean(fields.get("BJ")).lower() not in no_change and not (correction and correction.employment_type):
        requested = EMPLOYMENT_LABELS.get(clean(fields.get("BK")).upper())
        current = EMPLOYMENT_LABELS[employment]
        if requested == current:
            matched["用工类型"].append(employee)
        else:
            reported = f"申报改为{requested}" if requested else "考勤提到转用工类型，但缺明确的新类型"
            pending.append(f"{employee} {reported}，本次按花名册的{current}计算。"
                           "请确认生效日期，以及是否需要按变更前后的类型分段计薪。")


def build_employees(book, sources, plan, period, pending, observations, settlements):
    template_rows=book.people(book.salary,"B",3,plan.aliases)
    master_rows=book.people("people-List","E",3,plan.aliases)
    if not template_rows or not master_rows:
        raise PayrollError("模板须至少包含一行保留完整公式和样式的人员示例")
    master_ids={}
    for name,r in (master_rows.items() if plan.use_period_template_inputs else []):
        staff_id=clean(book.values("people-List",f"C{r}"))
        if staff_id:
            if staff_id in master_ids:
                raise PayrollError("模板主档含重复工号")
            master_ids[staff_id]=name
    wanted=set(sources.attendance)
    wanted.update(name for name,e in plan.employees.items() if e.fixed_monthly)
    office_people = {name for name, record in sources.people.items()
                     if office_monthly(record, plan.employees.get(name))}
    inactive_office = set()
    period_end = period.replace(day=calendar.monthrange(period.year, period.month)[1])
    for name in office_people:
        record, correction = sources.people[name], plan.employees.get(name)
        start = iso_date(correction.start if correction and correction.start is not None else record.get("K"))
        end = iso_date(correction.end if correction and correction.end is not None else record.get("AB"))
        if start and (not end or end >= start) and (start > period_end or (end and end < period)):
            inactive_office.add(name)
    wanted.update(office_people - inactive_office)
    wanted.difference_update(name for name in inactive_office if not sources.attendance.get(name, Attendance()).daily)
    fixed_monthly = []
    if plan.use_period_template_inputs:
        for name,r in master_rows.items():
            if name not in wanted and name not in inactive_office and book.values("people-List",f"J{r}") in {"总经理室","總經理室"} and clean(book.values("people-List",f"M{r}"))=="FT":
                wanted.add(name)
                fixed_monthly.append(name)
    if fixed_monthly:
        observations.append(f"{'、'.join(fixed_monthly)} 为本部固定月薪员工，已按确认的月薪计入本期工资。")
    regular = set(wanted)
    wanted.update(settlements)
    for name in sorted(sources.people.keys() - sources.attendance.keys()):
        if name in sources.excluded:
            continue
        if name in office_people:
            continue
        if name in wanted:
            pending.append(f"{name}：没有考勤记录，本次仅按已确认的固定月薪或结算资料处理，请 HR 核对。")
        else:
            exclude_employee(sources.excluded, pending, name, "花名册中有该员工，但本月没有考勤记录，请补传门店或个人考勤表",
                             sources.master_sources.get(name, ""))
    outside_batch = plan.employees.keys() - wanted
    if outside_batch:
        pending.append("本批考勤和结算未覆盖以下有本期确认项的员工，请按实际算薪范围补充资料："
                       + "、".join(sorted(outside_batch)))
    employees=[]
    matched_changes = defaultdict(list)
    bank_checks = defaultdict(list)
    for name in [n for n in template_rows if n in wanted]+sorted(wanted-template_rows.keys()):
        if name in sources.excluded:
            continue
        pending_start, observations_start = len(pending), len(observations)
        try:
            correction=plan.employees.get(name)
            actual=sources.people.get(name)
            record=dict(actual or {})
            location=sources.master_sources.get(name,"")
            if not record and correction and correction.use_template_master and name in master_rows:
                row=master_rows[name]
                record={get_column_letter(c):book.values("people-List",f"{get_column_letter(c)}{row}") for c in range(3,42)}
                location=f"本期工资模板/people-List!{row}行"
                pending.append(f"花名册缺少 {name} 的员工记录，本次按已有员工资料计算。请核实本月部门、用工类型和工资标准。")
            if not record and name in sources.attendance:
                raise PayrollError("考勤姓名在花名册中找不到，请核对是否填写错误；如为新员工，请补充花名册")
            if actual:
                staff_id=clean(actual.get("C"))
                linked=master_ids.get(staff_id)
                if linked and linked != name:
                    raise PayrollError(f"{name} 的工号与模板姓名 {linked} 不一致，请确认姓名映射")
            if correction:
                for col,key in (("M","employment_type"),("N","rate"),("K","start"),("AB","end"),("J","department")):
                    if (value:=getattr(correction,key)) is not None:
                        record[col]=value
            att=sources.attendance.get(name,Attendance())
            start,end=iso_date(record.get("K")),iso_date(record.get("AB"))
            if start is None:
                start=iso_date(att.fields.get("AJ"))
            if end is None:
                end=iso_date(att.fields.get("AK"))
            settlement = settlements.get(name)
            if settlement:
                if settlement.department:
                    if record.get("J") and clean(record["J"]) != settlement.department:
                        raise PayrollError(f"{name} 的结算成本部门与花名册不一致，请确认部门后补充当期修正")
                    record["J"] = settlement.department
                if settlement.end:
                    if end and end != settlement.end:
                        raise PayrollError(f"{name} 的结算离职日期与考勤或花名册不一致，请核对")
                    end = settlement.end
            if name not in regular:
                if not record.get("J") or any(getattr(settlement, key) is None for key in
                        ("gross", "net", "employer_mpf", "employee_mpf")):
                    raise PayrollError(f"{name} 仅出现在结算台账。请补成本部门、工资总额、应付净薪及双方 MPF（无供款填 0）以计入成本")
                if settlement.net + settlement.employee_mpf > settlement.gross:
                    raise PayrollError(f"{name} 的台账应付净薪和员工 MPF 超过工资总额，请核对结算明细")
                record.update({"E": name, "K": start, "AB": end, "C": record.get("C") or settlement.staff_id})
                employees.append(Employee(name, record, att, None, Decimal(0), Decimal(0), Decimal(0), None,
                                          "", {}, start, end, location or settlement.payments[0]["source"],
                                          "", settlement=settlement, settlement_only=True))
                continue
            employment=employment_code(record.get("M"))
            missing=[]
            if not start:
                missing.append("入职日期未填写或格式不正确")
            if employment not in {"FT","PT","LTPT"}:
                missing.append("用工类型未填写或不正确（全职 FT、兼职 PT、长期兼职 LTPT）")
            if not clean(record.get("J")):
                missing.append("未填写成本部门")
            try:
                rate = number(record.get("N"), "工资标准")
                if rate <= 0:
                    missing.append("未填写有效工资标准（须大于 0）")
            except PayrollError:
                missing.append("工资标准填写有误，请填写大于 0 的金额")
            if record.get("AB") not in (None, "") and not end:
                missing.append("离职日期格式不正确")
            if missing:
                raise PayrollError("；".join(missing))
            if end and end < start:
                raise PayrollError(f"{name} 离职日期早于入职日期")
            for col in set(OPTIONAL_ATTENDANCE_FIELDS.values()) | {"AR", "AS"}:
                attendance_value(col, att.fields.get(col), att.field_sources.get(col) or "、".join(att.sources))
            review_attendance_changes(name, att.fields, employment, rate, correction, matched_changes, pending)
            record.update({"E":name,"M":employment,"K":start,"AB":end,"J":str(record["J"]).strip(),
                           "N":rate})
            if correction:
                if correction.rate is not None or correction.employment_type:
                    pay_rate = "月薪" if employment == "FT" else "时薪"
                    observations.append(f"{name} 按确认的{period.month}月薪资标准计薪，"
                                        f"用工类型为{EMPLOYMENT_LABELS[employment]}，{pay_rate} {rate:,} 港元。")
                else:
                    observations.append(f"{name} 已按人事确认的本月资料计薪。")
            if correction and correction.fixed_monthly and employment!="FT":
                raise PayrollError(f"{name} 固定月薪例外要求类型为 FT")
            for col in BANK_FIELD_LABELS:
                val=record.get(col)
                if isinstance(val,(int,float,Decimal)):
                    bank_checks[col].append(name)
                    val=str(val)
                record[col]=val
            row=template_rows.get(name)
            source=lambda c:book.values(book.salary,f"{c}{row}") if plan.use_period_template_inputs and row else None
            authority={c:source(c) for c in BASE_FIELDS}
            if any(authority.get(c) is not None and authority.get(m) in (None,"") for c,m in (("BU","CQ"),("BV","CR"))):
                raise PayrollError(f"请补充 {name} 的历史工资所属月份，以便核对雇主强积金供款。")
            hourly=correction.average_daily_rate if correction and correction.average_daily_rate is not None else sources.average_daily.get(name)
            holiday=correction.holiday_pay if correction else None
            if period<date(2026,10,1) and holiday is None and row and plan.use_period_template_inputs and not book.formula(book.salary,f"AU{row}"):
                old=source("AU")
                if isinstance(old,Decimal):
                    holiday=old
            statutory_days=number(att.fields.get("AU"),f"{name} 法定假日天数")
            if employment=="LTPT" and statutory_days and (hourly is None if period>=date(2026,10,1) else holiday is None):
                raise PayrollError("有有薪法定假日，但缺少计算所需的平均日薪或已确认金额")
            if employment == "LTPT" and (att.fields.get("AV") or att.fields.get("AL")):
                if period >= date(2026, 10, 1) and (hourly is None or hourly <= 0):
                    raise PayrollError("有薪年假或年假余额需要本期确认的过去 12 个月平均日薪")
                if period < date(2026, 10, 1) and att.fields.get("AL"):
                    pending.append(f"请核对 {name} 的有薪年假天数及适用的日薪，确认年假工资。")
            housing=sources.housing.get(name,Decimal(0)) if period>=date(2026,10,1) else Decimal(0)
            income=correction.income_adjustment if correction and correction.income_adjustment is not None else Decimal(0)
            deduction=number(correction.deduction_adjustment if correction and correction.deduction_adjustment is not None else source("BC"),f"{name} 调整扣减")
            note=correction.note if correction and correction.note is not None else str(source("BN") or "")
            if (hourly is not None or housing) and ("法定假" in note or "住房" in note):
                note=""
            employees.append(Employee(name,record,att,hourly,housing,income,deduction,holiday,note,authority,start,end,location,
                                      correction.evidence if correction else "", settlement=settlement))
        except PayrollError as exc:
            del pending[pending_start:]
            del observations[observations_start:]
            for bucket in (*matched_changes.values(), *bank_checks.values()):
                if name in bucket:
                    bucket.remove(name)
            source = exc.source or sources.master_sources.get(name) or "、".join(sources.attendance.get(name, Attendance()).sources)
            exclude_employee(sources.excluded, pending, name, str(exc), source)

    for field_name, names in matched_changes.items():
        if not names:
            continue
        observations.append(f"{len(names)} 位员工在考勤申报的{field_name}与花名册一致，本次按花名册计薪。"
                            f"涉及人员为{'、'.join(names)}。")
    for column, names in bank_checks.items():
        if not names:
            continue
        pending.append(f"{len(names)} 位员工的{BANK_FIELD_LABELS[column]}在花名册以数字保存，"
                       "现有资料无法确认开头是否有 0。付款前请与银行留档核对完整资料。"
                       f"涉及人员为{'、'.join(names)}。")
    return employees


def formula(book,sheet,address,expression,style_from=None):
    book.put(sheet,address,formula=expression,style_from=style_from)


def employees_order(book, members, aliases):
    positions=book.people(book.salary,"B",3,aliases)
    by_name={e.name:e for e in members}
    return [by_name[n] for n in positions if n in by_name]+[e for e in members if e.name not in positions]


def period_template(path, period, use_inputs):
    book = NativeWorkbook(path)
    if not use_inputs:
        book.set_salary_month(period.month)
    check_template(book, period, use_inputs)
    return book


def check_template(book, period, use_inputs):
    if book.salary!=f"{period.month}月薪酬":
        raise PayrollError("模板月份与所选工资期不匹配")
    headers={"B":"姓名","M":"工资","AU":"法定假日","AW":"收入","BC":"扣減","BM":"薪","BJ":"供款"}
    for c,word in headers.items():
        if word not in clean(book.values(book.salary,f"{c}2")):
            raise PayrollError(f"模板 {book.salary}!{c}2 与支持的字段不匹配")
    if use_inputs:
        actual=iso_date(book.values(book.salary,"E3"))
        if actual is None or (actual.year,actual.month)!=(period.year,period.month):
            raise PayrollError("模板未确认归属本期，不能沿用其中的单月人工输入")


def ordered_departments(book, departments):
    ordered = dict.fromkeys(departments)
    preferred = dict.fromkeys(book.values("汇总表", f"A{row}") for row in sorted(book.rows["汇总表"]) if row >= 3)
    return [d for d in preferred if d in ordered]+[d for d in ordered if d not in preferred]


def book_summary(book, members, period, has_settlements):
    sheet="汇总表"
    total=len(members)+2
    departments=ordered_departments(book, (e.department for e in members))
    last=len(departments)+3
    originally_blank = {
        (book.values(sheet, f"A{row}"), col)
        for row in book.rows[sheet] if row >= 3 and book.values(sheet, f"A{row}") in departments
        for col in ("T", "U") if book.values(sheet, f"{col}{row}") is None and not book.formula(sheet, f"{col}{row}")
    }
    for ref in list(book.cells[sheet]):
        col,row=coordinates(ref)
        if row>=3:
            book.put(sheet,ref)
    tag=f"'{book.salary}'!"
    book.put(sheet,"A1",f"{period.year}年{period.month}月香港人员工资汇总表")
    for row,d in enumerate(departments,3):
        book.put(sheet,f"A{row}",d,style_from="A3")
        formula(book,sheet,f"B{row}",f"COUNTIF({tag}H3:H{total},A{row})","B3")
        for col,inputs in SUMMARY_FORMULAS.items():
            exp=[f"SUMIF({tag}H3:H{total},A{row},{tag}{c}3:{c}{total})" for c in inputs]
            formula(book,sheet,f"{col}{row}",exp[0] if len(exp)==1 else "SUM("+",".join(exp)+")",f"{col}3")
        if (d, "T") not in originally_blank:
            formula(book,sheet,f"T{row}",f'IF(B{row}=0,"",(S{row}+P{row})/B{row})',"T3")
        if (d, "U") not in originally_blank:
            formula(book,sheet,f"U{row}",f'IF(C{row}=0,"",O{row}/C{row})',"U3")
    book.put(sheet,f"A{last}","合计",style_from="A4")
    for index in range(2,20):
        c=get_column_letter(index)
        formula(book,sheet,f"{c}{last}",f"SUM({c}3:{c}{last-1})",f"{c}4")
    formula(book,sheet,f"T{last}",f'IF(B{last}=0,"",(S{last}+P{last})/B{last})',"T4")
    formula(book,sheet,f"U{last}",f'IF(C{last}=0,"",O{last}/C{last})',"U4")
    book.put(sheet, "W2", "工资成本（港元）", style_from="S2")
    for row in range(3, last+1):
        formula(book, sheet, f"W{row}", f"ROUND(N{row}+P{row},2)", "S4" if row == last else "S3")
    for column, source in (("X", "CT"), ("Y", "CU")):
        if has_settlements:
            book.put(sheet, f"{column}2", SETTLEMENT_HEADERS[source], style_from="S2")
            for row in range(3, last):
                formula(book, sheet, f"{column}{row}", f"SUMIF({tag}H3:H{total},A{row},{tag}{source}3:{source}{total})", "S3")
            formula(book, sheet, f"{column}{last}", f"SUM({column}3:{column}{last-1})", "S4")
        elif f"{column}2" in book.cells[sheet]:
            book.put(sheet, f"{column}2")
    book.columns(sheet, [(23, 25 if has_settlements else 23, 22)])
    reminder=max(12,last+2)
    formula(book,sheet,f"A{reminder}",f'"MPF重点核对人数："&COUNTIFS({tag}CN3:CN{total},">=60",{tag}CN3:CN{total},"<90",{tag}CP3:CP{total},"<>已核对")&"；历史工资及补供需人工核对后计入。"')
    book.put(sheet,f"A{reminder+1}","本表列示应付工资；历史MPF、连续服务及已付款核对事项见核验报告。")
    merges=book.sheets[sheet].find(Q+"mergeCells")
    if merges is None:
        merges=ET.Element(Q+"mergeCells")
        sd=book.sheets[sheet].find(Q+"sheetData")
        book.sheets[sheet].insert(book.sheets[sheet].index(sd)+1,merges)
    existing={x.get("ref") for x in merges}
    for row in (reminder,reminder+1):
        ref=f"A{row}:S{row}"
        if ref not in existing:
            ET.SubElement(merges,Q+"mergeCell",ref=ref)
        book.rows[sheet][row].set("ht","24")
        book.rows[sheet][row].set("customHeight","1")
    merges.set("count",str(len(merges)))


def employee_formulas(book, e, r, end, period, period_end, day_count):
    s=book.salary
    base=f"'people-List'!$E$3:$AT${end}"
    for col,index in (("CK",39),("CL",40),("CM",41)):
        formula(book,s,f"{col}{r}",f"VLOOKUP(B{r},{base},{index},FALSE)",f"AW{r}")
    names=f"'people-List'!$E$3:$E${end}"
    rate_col=f"'people-List'!$AP$3:$AP${end}"
    formula(book,s,f"CJ{r}",f'IF(COUNTIF({names},B{r})<>1,"主档匹配待核",IF(COUNTIFS({names},B{r},{rate_col},"<>")=0,"",VLOOKUP(B{r},{base},38,FALSE)))',f"AW{r}")
    formula(book,s,f"N{r}",f'IF(OR(F{r}="",F{r}=0),"",MAX(0,MIN(EOMONTH(E{r},0),IF(OR(G{r}="",G{r}=0),EOMONTH(E{r},0),G{r}))-MAX(EOMONTH(E{r},-1)+1,F{r})+1))')
    formula(book,s,f"Q{r}",f'IF(L{r}="FT",IF(N{r}-AE{r}=0,"",ROUND((BI{r}-AJ{r}-AV{r}-AK{r})/(N{r}-AE{r}),2)),IF(O{r}=0,"",ROUND(AI{r}/O{r},2)))')
    if period>=date(2026,10,1):
        formula(book,s,f"AL{r}","0")
        formula(book,s,f"AU{r}",f'IF(AND(L{r}="LTPT",S{r}<>0),IF(ISNUMBER(CJ{r}),ROUND(S{r}*CJ{r},2),"平均日薪待补"),0)')
        for column in ("AP", "AV"):
            expression = book.formula(s, f"{column}{r}")
            upgraded = default_salary_formula(column, expression, r, period)
            if upgraded != expression:
                formula(book, s, f"{column}{r}", upgraded)
    elif e.manual_holiday_pay is not None:
        book.put(s,f"AU{r}",e.manual_holiday_pay)
    else:
        formula(book,s,f"AU{r}",f'IF(AND(L{r}="LTPT",S{r}<>0),"计算",0)')
    adjustment=book.formula(s,f"AW{r}") or "0"
    adjustment=adjustment.removesuffix(f"+CK{r}+CL{r}")
    formula(book,s,f"AW{r}",f"{adjustment}+CK{r}+CL{r}")
    formula(book,s,f"BC{r}",f"CM{r}")
    for name in ("BJ","BK"):
        source=book.formula(s,f"{name}{r}")
        if not source:
            raise PayrollError(f"{s}!{name}{r} 缺少模板 MPF 资格公式")
        source=source.replace(f"ROUND(MIN(BI{r}*5%,1500),2)",f"ROUND(MIN(ROUND(BI{r}*100,0)*5/100,150000),0)/100")
        formula(book,s,f"{name}{r}",source)
    formula(book,s,f"CN{r}",f'IF(OR(F{r}="",F{r}=0),"",MAX(0,E{r}-F{r}+1))',f"AW{r}")
    formula(book,s,f"CO{r}",f'IF(OR(F{r}="",F{r}=0),"入职日期待核",IF(AND(CN{r}>=60,CN{r}<90),"MPF重点核对：入职满60天未满90天，请核对历史雇主供款",""))',f"AW{r}")
    flagged=60<=(period_end-e.start).days+1<90
    book.put(s,f"CP{r}","待人工核对" if flagged else None,style_from=f"AW{r}")
    lookup=f"VLOOKUP(B{r},{base},42,FALSE)"
    formula(book,s,f"CS{r}",f'IF({lookup}=0,"",{lookup})',f"AW{r}")
    formula(book,s,f"BN{r}",f'CS{r}&IF(AND(CS{r}<>"",CK{r}<>0),"；","")&IF(CK{r}<>0,"{period.month}月住房补发 "&TEXT(CK{r},"0.00"),"")&IF(AND(OR(CS{r}<>"",CK{r}<>0),CO{r}<>""),"；","")&CO{r}')
    # The missing LTPT annual-leave calculation stays visible rather than becoming #VALUE!.
    av=book.formula(s,f"AV{r}")
    if period < date(2026, 10, 1) and av and av.startswith("ROUND(IF("):
        formula(book,s,f"AV{r}",f'IF(AND(L{r}="LTPT",AF{r}<>0),"计算",IF(L{r}="FT",ROUND(M{r}/30*AF{r},2),0))')


def write_settlement_row(book, e, row, has_settlements):
    if not has_settlements:
        return
    s = book.salary
    settlement = e.settlement
    book.put(s, f"CT{row}", settlement.paid if settlement else Decimal(0), style_from=f"BM{row}")
    formula(book, s, f"CU{row}", f"ROUND(BM{row}-CT{row},2)", f"BM{row}")
    formula(book, s, f"CV{row}", f"ROUND(BH{row}+BJ{row},2)", f"BM{row}")
    if not settlement:
        return
    book.put(s, f"CW{row}", "仅结算" if e.settlement_only else "当期计薪及支付去重", style_from=f"BN{row}")
    if not e.settlement_only:
        return
    keep = {"BH", "BI", "BJ", "BK", "BL", "BM", "BN", "BO", "BP", "BQ", "BR", "CF", "CG", "CH", "CI"}
    for index in range(10, 98):
        col = get_column_letter(index)
        if col not in keep:
            book.put(s, f"{col}{row}")
    for col, value in (("CX", settlement.gross), ("CY", settlement.net),
                       ("CZ", settlement.employer_mpf), ("DA", settlement.employee_mpf)):
        book.put(s, f"{col}{row}", value, style_from=f"BM{row}")
    for col, expr in {
        "BH": f"CX{row}", "BJ": f"CZ{row}", "BK": f"DA{row}", "BM": f"CY{row}",
        "BL": f"CX{row}-CY{row}",
    }.items():
        formula(book, s, f"{col}{row}", expr)
    book.put(s, f"BI{row}")
    book.put(s, f"BN{row}", "结算台账补录，成本保留，勿重复发放")
    for col, value in (("F", e.start), ("G", e.end)):
        book.put(s, f"{col}{row}", value)


def shape_book(path, members, plan, period, period_end, day_count, *, department=None,
               has_settlements=False, formula_overrides=None):
    b=period_template(path,period,plan.use_period_template_inputs)
    s=b.salary
    selected=employees_order(b,members,plan.aliases)
    names=[e.name for e in selected]
    n=len(names)
    end=n+2
    for sheet,key,start,last in ((s,"B",3,83),("people-List","E",3,46),("考勤","A",6,98)):
        rows=b.people(sheet,key,start,plan.aliases)
        if not rows:
            raise PayrollError(f"模板 {sheet} 缺少人员明细格式与公式示例")
        if sheet==s:
            # Independent approval rows stay outside the payroll grid.
            approvals=[]
            if plan.use_period_template_inputs:
                for r in sorted(b.rows[s]):
                    who=identity(b.values(s,f"CF{r}"),plan.aliases)
                    if who in names:
                        approvals.append([who,*[b.values(s,f"{c}{r}") for c in ("CG","CH","CI")]])
        b.subset_rows(sheet,rows,names,start,last,keep_values=plan.use_period_template_inputs)
    for ref in list(b.cells[s]):
        col,row=coordinates(ref)
        if col in {"CF","CG","CH","CI"} and row>=2:
            b.put(s,ref)
        if col in PAY_HEADERS and row>=3 or col in SETTLEMENT_HEADERS and row>=2:
            b.put(s,ref)
    for r,values in enumerate(approvals,2):
        for col,value in zip(("CF","CG","CH","CI"),values):
            b.put(s,f"{col}{r}",value,style_from=f"{col}2")
    for c,h in MASTER_HEADERS.items():
        b.put("people-List",f"{c}2",h,style_from="AN2")
    for c,h in PAY_HEADERS.items():
        b.put(s,f"{c}2",h,style_from="BN2")
    if has_settlements:
        for col, label in SETTLEMENT_HEADERS.items():
            b.put(s, f"{col}2", label, style_from="BM2")
        b.columns(s, [(98, 100, 20), (101, 101, 25), (102, 105, 20)])
    for c,h in {"BU":"历史工资1（人工核对）","BV":"历史工资2（人工核对）","BW":"历史雇主MPF1","BX":"历史雇主MPF2"}.items():
        b.put(s,f"{c}2",h)
    last_day=get_column_letter(day_count+1)
    salary_start=f"DATE({period.year},{period.month},1)"
    date_ref=f"DATE({period.year},{period.month},{period_end.day})"
    empty_optional_lookups = []
    for day in range(1,32):
        col=get_column_letter(day+1)
        if day<=day_count:
            formula(b,"考勤",f"{col}4",f"{salary_start}+{day-1}")
        else:
            b.put("考勤",f"{col}4")
    if department:
        b.put("考勤","A3",f"部门：{department}")
    for r,e in enumerate(selected,3):
        ar=r+3
        b.put(s,f"A{r}",r-2,style_from="A3")
        b.put(s,f"B{r}",e.name,style_from="B3")
        b.put(s,f"E{r}",period_end,style_from="E3")
        for c,value in e.authority.items():
            b.put(s,f"{c}{r}",value,style_from=f"{c}3")
        if not plan.use_period_template_inputs:
            # History formulas remain live, but an old manual MPF override is not
            # evidence for this month's payroll when only the layout is reused.
            for c in ("BW", "BX"):
                if not b.formula(s, f"{c}{r}"):
                    b.put(s, f"{c}{r}")
        for c in ("I","O","P","T","U","V","W","X"):
            b.put("people-List",f"{c}{r}")
        for c,value in e.master.items():
            if c in {"I","O","P","Q","R","T","U","V","W","X","AJ","AK","AL","AM","AP","AQ","AR","AS","AT"}:
                continue
            if c == "C" and value not in (None, ""):
                value = str(value)
            if c in MASTER_DATE_COLUMNS:
                value = excel_date(value) or value
            b.put("people-List",f"{c}{r}",value,style_from=f"{c}3")
        missing_optional = [c for c, field in OPTIONAL_ATTENDANCE_FIELDS.items() if field not in e.attendance.fields]
        if e.master.get("AO") in (None, ""):
            missing_optional.append("BZ")
        for c in missing_optional:
            ref = f"{c}{r}"
            if b.formula(s, ref) and (not plan.use_period_template_inputs or b.values(s, ref) != 0):
                empty_optional_lookups.append(ref)
        # Format values as dates by keeping their original cell style. Formulas remain live.
        for c in ("AJ","AK","AL"):
            existing=b.formula("people-List",f"{c}{r}")
            if e.settlement_only:
                b.put("people-List", f"{c}{r}")
            elif existing:
                formula(b,"people-List",f"{c}{r}",existing.replace("TODAY()",date_ref))
        for c,value in {"AP":e.rate,"AQ":e.housing,"AR":e.extra_income,"AS":e.deduction,"AT":e.note}.items():
            b.put("people-List",f"{c}{r}",value,style_from=f"{'AN' if c=='AT' else 'N'}{r}")
        b.put("考勤",f"A{ar}",e.name,style_from="A6")
        for day in range(1,32):
            col=get_column_letter(day+1)
            b.put("考勤",f"{col}{ar}",e.attendance.daily.get(day) if day<=day_count else None,style_from=f"{col}6")
            target=get_column_letter(day+67)
            formula(b,"考勤",f"{target}{ar}",f"MAX({col}{ar}-9,0)" if day<=day_count else "0",f"{target}6")
        for i in range(36,66):
            c=get_column_letter(i)
            b.put("考勤",f"{c}{ar}",e.attendance.fields.get(c),style_from=f"{c}6")
        formula(b,"考勤",f"AG{ar}",f"SUM(B{ar}:{last_day}{ar})")
        formula(b,"考勤",f"AI{ar}",f'COUNTIF(B{ar}:{last_day}{ar},">0")')
        # Preserve a named overtime exemption carried by the matching template salary formula.
        no_overtime=b.formula(s,f"AJ{r}") or ""
        exclusions=[t for t in re.findall(r'B\d+="([^"]+)"',no_overtime.split("),0,")[0]) if t]
        exemption="OR("+",".join(f'A{ar}="{word}"' for word in exclusions)+")" if exclusions else "FALSE"
        formula(b,"考勤",f"AH{ar}",f'IF({exemption},0,IF(BO{ar}="FT",SUM(BP{ar}:CT{ar}),0))')
        if not e.settlement_only:
            employee_formulas(b,e,r,end,period,period_end,day_count)
            for col, expression in (formula_overrides or {}).items():
                formula(b, s, f"{col}{r}", translate_formula(expression, col, r))
        write_settlement_row(b, e, r, has_settlements)
        ap=b.formula(s,f"AP{r}")
        if ap:
            limit=max(2,1+len(approvals))
            ap=re.sub(r"(\$C[HF]\$2:\$C[HF]\$)\d+",lambda m:m[1]+str(limit),ap)
            formula(b,s,f"AP{r}",ap)
    selected_value=identity(b.values("工资单","F7"),plan.aliases)
    b.put("工资单","F7",selected_value if selected_value in names else names[0])
    b.put("工资单","E4",f"{period:%Y-%m-%d} - {period_end:%Y-%m-%d}")
    formula(b,"工资单","D20",f"VLOOKUP(F7,'{s}'!B3:AH{end},18,FALSE)")
    annual_leave = b.formula("工资单", "D23")
    if annual_leave:
        last_attendance = n + 5
        has_balance = f'COUNTIFS(考勤!$A$6:$A${last_attendance},F7,考勤!$AL$6:$AL${last_attendance},"<>")'
        formula(b, "工资单", "D23", f'IF({has_balance}=0,"",{annual_leave.lstrip("+")})')
    if has_settlements:
        key = f"VLOOKUP(F7,'{s}'!B3:CW{end},100,FALSE)"
        paid = f"VLOOKUP(F7,'{s}'!B3:CT{end},97,FALSE)"
        formula(b, "工资单", "A38", f'IF({key}="仅结算","结算台账补录 · 核对用",IF({paid}>0,"本期有已付记录 · 核对用",""))', "A39")
        if any(e.settlement_only for e in selected):
            net = f"VLOOKUP(F7,'{s}'!B3:BM{end},64,FALSE)"
            original = b.formula("工资单", "F12").lstrip("+")
            formula(b, "工资单", "F12", f'IF({key}="仅结算",{net},{original})')
    dn=b.root.find(Q+"definedNames")
    if dn is None:
        dn=ET.Element(Q+"definedNames")
        b.root.insert(b.root.index(b.root.find(Q+"sheets"))+1,dn)
    for element in list(dn):
        if element.get("name")=="EmployeeNames":
            dn.remove(element)
    ET.SubElement(dn,Q+"definedName",name="EmployeeNames").text=f"'{s}'!$B$3:$B${end}"
    for sheet,cells in b.cells.items():
        for ref,cell in cells.items():
            f=cell.find(Q+"f")
            if f is None:
                continue
            def bound(match):
                prefix,a,z=match.groups()
                lookup=(prefix or "").rstrip("!").strip("'") or sheet
                limit=n+5 if lookup=="考勤" else n+2 if lookup in {s,"people-List"} else 40
                return f"{prefix or ''}{a}$1:{z}${limit}"
            f.text=re.sub(r"((?:'[^']+'|[\u3400-\u9fff\w-]+)!)?(\$?[A-Z]{1,3}):(\$?[A-Z]{1,3})\b",bound,f.text)
    b.columns(s,[(88,91,20),(92,92,18),(93,93,55),(94,94,22),(95,96,18),(97,97,45)])
    b.columns("people-List",[(42,45,20),(46,46,45)])
    b.validation("people-List",f"AP3:AS{end}","decimal","0","greaterThanOrEqual")
    b.validation(s,f"CP3:CP{end}","list",'"待人工核对,已核对"')
    b.resize_condition(s,"B",end)
    b.resize_condition("考勤","A",n+5)
    b.format_body(s,3,end,97,{"CF","CG","CH","CI"})
    b.format_body("people-List",3,end,46)
    b.format_body("考勤",6,n+5,98)
    if empty_optional_lookups:
        number_format = b.optional_number_format()
        for ref in empty_optional_lookups:
            style = b.style(s, ref)
            if style.get("numFmtId", "0") == "0" and not b.blank_style(style):
                b.apply_style(b.cells[s][ref], style, fmt=number_format)
    book_summary(b,selected,period,has_settlements)
    for sheet in b.sheets:
        def editable(ref):
            col,r=coordinates(ref);i=column_index_from_string(col)
            return (sheet=="考勤" and 6<=r<=n+5 and (i<=32 or 36<=i<=65)
                    or sheet=="people-List" and 3<=r<=end and (3<=i<=35 or 42<=i<=46)
                    or sheet==s and (3<=r<=end and col in {"BU","BV","CP","CQ","CR"} or r>=2 and col in {"CF","CG","CH","CI"})
                    or sheet=="工资单" and ref=="F7")
        b.protect(sheet,editable)
    return b,selected


def check_annual_leave_pay(book, row):
    value = book.values(book.salary, f"AV{row}")
    if isinstance(value, str) and value:
        raise PayrollError(f"{book.salary}!AV{row} 的年假工资未算出金额，请检查公式及平均日薪")


def audit_values(b,members,period,period_end,part_name,has_settlements,formula_overrides=None):
    formula_overrides = formula_overrides or {}
    result={}
    s=b.salary
    for r,e in enumerate(members,3):
        get=lambda col:b.values(s,f"{col}{r}")
        if get("B")!=e.name or get("H")!=e.department or not e.settlement_only and get("L")!=e.employment_type:
            raise PayrollError(f"{part_name} {s}!B{r} 主档或成本归属未回接")
        hours=sum(e.attendance.daily.values(),Decimal(0))
        if abs(hours-Decimal(get("J") or 0))>Decimal(".005"):
            raise PayrollError(f"{part_name} {s}!J{r} 日明细与工时不一致")
        if e.settlement_only:
            for col, value in (("BH", e.settlement.gross), ("BJ", e.settlement.employer_mpf),
                               ("BK", e.settlement.employee_mpf), ("BM", e.settlement.net)):
                if money(get(col)) != money(value):
                    raise PayrollError(f"{part_name} {s}!{col}{r} 结算补录金额和原台账不一致")
        else:
            duration=max(0,(min(period_end,e.end or period_end)-max(period,e.start)).days+1)
            basis=e.master["N"]
            base=money(basis*hours if e.employment_type!="FT" else basis*duration/period_end.day)
            if "AI" not in formula_overrides and money(get("AI"))!=base:
                raise PayrollError(f"{part_name} {s}!AI{r} 基本工资核验未通过")
            days_on_payroll=max(0,(period_end-e.start).days+1)
            if int(get("CN") or 0)!=days_on_payroll or bool(get("CO"))!=(60<=days_on_payroll<90):
                raise PayrollError(f"{part_name} {s}!CO{r} 的 MPF 核对范围与期末任职天数不符")
            if ("AU" not in formula_overrides and e.employment_type=="LTPT" and e.rate is not None
                    and period>=date(2026,10,1) and money(get("AU"))!=money(e.rate*Decimal(get("S") or 0))):
                raise PayrollError(f"{part_name} {s}!AU{r} 法定假日工资核验未通过")
            if period >= date(2026, 10, 1):
                check_annual_leave_pay(b, r)
            if money(get("BM"))!=money(Decimal(get("BI") or 0)+sum(Decimal(get(c) or 0) for c in ("BD","BE","BF","BG"))-Decimal(get("BK") or 0)):
                raise PayrollError(f"{part_name} {s}!BM{r} 净薪合计核验未通过")
        if has_settlements:
            paid = e.settlement.paid if e.settlement else Decimal(0)
            if (money(get("CT")) != money(paid) or money(get("CU")) != money(get("BM") - paid)
                    or money(get("CV")) != money(get("BH") + get("BJ"))):
                raise PayrollError(f"{part_name} {s}!CT{r}:CV{r} 结算去重或成本核验未通过")
        for destination,column in (("BO","Y"),("BP","Z"),("BR","AA")):
            val=e.master.get(column)
            if val not in (None,""):
                b.cache(s,f"{destination}{r}",str(val),"str")
        bank="".join(str(e.master.get(c) or "") for c in ("Y","Z"))
        b.cache(s,f"BQ{r}",bank,"str")
        if len(str(get("BN") or ""))>14:
            ref=f"BN{r}"
            b.apply_style(b.cells[s][ref],b.style(s,ref),wrap=True)
            b.rows[s][r].set("ht","42")
            b.rows[s][r].set("customHeight","1")
        checked = ("AI","AJ","AK","AU","AV","AW","BH","BI","BJ","BK","BL","BM")
        if has_settlements:
            checked += ("CT", "CU", "CV")
        result[e.name]={c:money(get(c)) if isinstance(get(c),Decimal) else get(c) for c in checked}
    f7=b.values("工资单","F7")
    slip=b.values("工资单","F12")
    if f7 not in result or money(slip)!=result[f7]["BM"]:
        raise PayrollError(f"{part_name} 工资单当前选人的净薪与薪酬页不一致")
    return result


def metadata_check(path: Path, members, all_names, *, unlocked=False):
    b=NativeWorkbook(path)
    expected={e.name for e in members}
    for sheet,key,start in ((b.salary,"B",3),("people-List","E",3),("考勤","A",6)):
        if set(b.people(sheet,key,start,{}))!=expected:
            raise PayrollError(f"{path.name} 保存回读时三表人员不一致")
    stale=all_names-expected
    for sheet,root in b.sheets.items():
        if stale and any(b.values(sheet,ref) in stale for ref in b.cells[sheet] if isinstance(b.values(sheet,ref),str)):
            raise PayrollError(f"{path.name} 存在跨部门人员数据")
        if not unlocked and root.find(Q+"sheetProtection") is None:
            raise PayrollError(f"{path.name}/{sheet} 缺少工作表保护")
        if unlocked and root.find(Q+"sheetProtection") is not None:
            raise PayrollError(f"{path.name}/{sheet} 总表仍有工作表保护")
        for ref,c in b.cells[sheet].items():
            pr=b.style(sheet,ref).find(Q+"protection")
            if unlocked and (pr is None or pr.get("locked") != "0"):
                raise PayrollError(f"{path.name}/{sheet}!{ref} 总表单元格仍被锁定")
            if c.find(Q+"f") is not None:
                required_lock = '0' if unlocked else '1'
                if pr is None or pr.get("locked")!=required_lock or c.find(Q+"v") is None:
                    raise PayrollError(f"{path.name}/{sheet}!{ref} 公式保护或缓存缺失")
    for sheet,start,last_column in ((b.salary,3,97),("people-List",3,46),("考勤",6,98)):
        for i in range(1,last_column+1):
            col=get_column_letter(i)
            if sheet==b.salary and col in {"CF","CG","CH","CI"}:
                continue
            refs=[f"{col}{r}" for r in range(start,start+len(members)) if f"{col}{r}" in b.cells[sheet]]
            states={b.blank_style(b.style(sheet,ref)) for ref in refs}
            if states=={True,False}:
                raise PayrollError(f"{path.name}/{sheet} {col} 列员工行的格式覆盖不完整")
    slip=b.sheets["工资单"]
    p=slip.find(Q+"pageSetup")
    a=b.root.find(Q+"definedNames")
    required={f"'{b.salary}'!$B$3:$B${len(expected)+2}","'工资单'!$A$2:$F$40"}
    if p is None or p.get("paperSize")!="9" or p.get("fitToWidth")!="1" or p.get("fitToHeight")!="1" or a is None or not required<={x.text for x in a}:
        raise PayrollError(f"{path.name} 的工资单选择名单或 A4 单页设置与模板不符")


def settlement_details(members, totals=None):
    details = []
    for employee in members:
        record = employee.settlement
        if record is None:
            continue
        values = totals[employee.name] if totals is not None else {}
        details.append({
            "name": employee.name, "department": employee.department, "paid": str(record.paid),
            "mode": "结算补录" if employee.settlement_only else "当期计薪及支付去重",
            "gross": str(values["BH"]) if values else str(record.gross) if record.gross is not None else None,
            "net": str(values["BM"]) if values else str(record.net) if record.net is not None else None,
            "employerMpf": str(values["BJ"]) if values else str(record.employer_mpf) if record.employer_mpf is not None else None,
            "employeeMpf": str(values["BK"]) if values else str(record.employee_mpf) if record.employee_mpf is not None else None,
            "remaining": str(values["CU"]) if values else None,
            "cost": str(values["CV"]) if values else None,
            "end": record.end.isoformat() if record.end else None,
            "payments": record.payments,
        })
    return details


def run_payroll(period_label, roster, attendance, template, departments, plan:RunPlan, folder, soffice,
                *, validate_only=False, supplements=(), settlement_files=(), personal_attendance=(), calculation_model=None,
                master_only=False, formula_file=None):
    formula_overrides = load_formulas(formula_file)
    period=get_period(period_label)
    day_count=calendar.monthrange(period.year,period.month)[1]
    end=period.replace(day=day_count)
    roster_paths = [roster] if isinstance(roster, Path) else roster
    sources=read_sources(roster_paths,attendance,period,day_count,plan,
                         supplements=supplements,personal_attendance=personal_attendance)
    settled, ledger_docs, ledger_pending = read_settlements(settlement_files, period_label, sources.people, plan.aliases,
                                                           excluded=sources.excluded)
    pending = sources.pending + ledger_pending
    observations = list(sources.observations)
    has_settlements = bool(settled)
    main=period_template(template,period,plan.use_period_template_inputs)
    members=build_employees(main,sources,plan,period,pending,observations,settled)
    has_settlements = any(employee.settlement for employee in members)
    groups=defaultdict(list)
    for e in members:
        groups[e.department].append(e)
    groups={d:groups[d] for d in ordered_departments(main, groups)}
    supplied={}
    for path in departments:
        book=period_template(path,period,plan.use_period_template_inputs)
        d=book.values("汇总表","A3")
        if not d or d in supplied:
            raise PayrollError(f"分部门模板 {path.name} 缺少成本部门或重复配置同一部门")
        if d in groups:
            supplied[d]=path
    context = {"period":period_label,"people":len(members),"attendancePeople":len(sources.attendance),
               "hours":str(sum(sum(e.attendance.daily.values(), Decimal(0)) for e in members)),
               "documents":sources.documents + ledger_docs, "observations":observations, "pending":pending,
               "excludedEmployees":[{"name":name,"reasons":reasons} for name,reasons in sources.excluded.items()]}
    if formula_file:
        context["formulaTemplatePeriod"] = formula_file.parent.name
    if not has_settlements:
        pending.append("本次资料没有可核实的已付金额。请在付款前对照已付款记录，确认实际待发金额。")
    if validate_only:
        return {**context, "departments":[{"name":d,"people":len(es)} for d,es in groups.items()],
                "settlements":settlement_details(members)}
    if not members:
        report = {**context, "status":"资料待补充", "stage":"needs_input", "departments":[],
                  "files":[], "settlements":[], "attentionItems":list(pending), "sourcePending":list(pending),
                  "checks":[{"requirement":"员工资料", "state":"待核", "evidence":"本次没有资料完整的可计薪员工，请按提醒补充资料后重新上传。"}]}
        with ZipFile(folder/"payroll.zip", "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr("核验报告.json", json.dumps(report, ensure_ascii=False, indent=2))
            archive.writestr("核验说明.md", "本次未生成工资表，请补充以下员工资料后重新计算。\n\n"+"\n".join("- "+n for n in pending))
        return report
    prefix = f"香港工资{period:%Y%m}"
    master_name = f"人事总表/{prefix}_人事总表_五表.xlsm"
    prepared=[("人事总表",master_name,*shape_book(template,members,plan,period,end,day_count,
                                                  has_settlements=has_settlements,formula_overrides=formula_overrides))]
    for d, es in ([] if master_only else groups.items()):
        source = supplied.get(d)
        template_label = re.fullmatch(r"香港工资\d{6}\(([^)]+)\)_五表(?:_.*)?", source.stem) if source else None
        label = safe_name(template_label[1] if template_label else d)
        filename = f"{prefix}({label})_五表.xlsm"
        prepared.append((d,"分部门工资/"+filename,*shape_book(supplied.get(d,template),es,plan,period,end,day_count,
                                                           department=d,has_settlements=has_settlements,
                                                           formula_overrides=formula_overrides)))
    if len({path for _, path, _, _ in prepared}) != len(prepared):
        raise PayrollError("分部门工作簿的文件名称重复，请核对后台模板名称。")
    recalculate([book for _,_,book,_ in prepared],folder,soffice)
    full=None
    all_names={e.name for e in members}
    entries=[]
    files=[]
    for label,path,book,selected in prepared:
        values=audit_values(book,selected,period,end,label,has_settlements,formula_overrides)
        if full is None:
            full=values
        else:
            for name,cols in values.items():
                if cols!=full[name]:
                    raise PayrollError(f"{label}/{name} 的金额或待核状态与人事总表不一致")
        dest=folder/path
        dest.parent.mkdir(exist_ok=True)
        if label == "人事总表":
            book.unlock_all()
        book.save(dest)
        metadata_check(dest,selected,all_names,unlocked=label == "人事总表")
        totals = {caption: sum((v[c] for v in values.values() if isinstance(v[c], Decimal)), Decimal(0))
                  for caption, c in MONEY.items()}
        totals["工资成本"] = totals["收入"] + totals["雇主MPF"]
        summary_totals = {"W": "工资成本"}
        if has_settlements:
            totals["已确认支付"] = sum(v["CT"] for v in values.values())
            totals["扣已确认后待发"] = sum(v["CU"] for v in values.values())
            summary_totals.update(X="已确认支付", Y="扣已确认后待发")
        summary_rows = [r for r in book.rows["汇总表"] if book.values("汇总表", f"A{r}") == "合计"]
        for col, key in summary_totals.items():
            if len(summary_rows) != 1 or money(book.values("汇总表", f"{col}{summary_rows[0]}")) != totals[key]:
                raise PayrollError(f"{label} 汇总表{key}合计不一致")
        entries.append({"department":label,"people":len(selected),**{k:str(v) for k,v in totals.items()}})
        files.append(path)
    flagged=[e.name for e in members if not e.settlement_only and 60<=(end-e.start).days+1<90]
    if flagged:
        pending.append(f"{len(flagged)} 位员工在月末入职满 60 天、未满 90 天。"
                       "请对照以往的强积金供款记录，确认是否还有雇主供款需要补缴。名单见核验报告。")
    for employee in members:
        record = employee.settlement
        if record is None:
            continue
        values = full[employee.name]
        if values["CU"] < 0:
            pending.append(f"{employee.name} 已确认支付超过应付净薪 {abs(values['CU']):.2f} 港元，需核对超付。")
        for col, value, label in (("BH", record.gross, "工资总额"), ("BM", record.net, "应付净薪"),
                                  ("BJ", record.employer_mpf, "雇主MPF"), ("BK", record.employee_mpf, "员工MPF")):
            if value is not None and money(value) != values[col]:
                pending.append(f"{employee.name} 结算台账{label}与当期计算差 {value-values[col]:.2f} 港元，请核对。")
    report={
        **context,"status":"已生成",
        "stage":"awaiting_confirmation" if master_only else "complete",
        "totals":entries[0],"departments":entries[1:],"files":files,
        "mpfReviewPeople":len(flagged),"settlements":settlement_details(members, full),
        "checks":[
            {"requirement":"工资期和资料来源","state":"通过","evidence":"已核对本次使用的考勤、花名册和人工确认资料。"},
            {"requirement":"员工名单与部门归属","state":"待核" if sources.excluded else "通过",
             "evidence":f"本次已跳过 {len(sources.excluded)} 项员工资料问题，名单和原因见提醒；仅资料完整的员工纳入工资表。" if sources.excluded else "已核对每位纳入计算的员工和所属部门，部门名单可与人事总表对应。"},
            {"requirement":"工时、工资与成本","state":"通过","evidence":"已逐人重算工时、基本工资、假日工资和净薪，并核对各部门工资和成本与人事总表一致。"},
            {"requirement":"工资表与花名册的收款资料","state":"通过","evidence":"工资表中的收款资料与本次采用的花名册一致。发薪前需确认的账号见上方。"},
            {"requirement":"员工工资单","state":"通过","evidence":"已逐人核对净薪、法定假日天数和 A4 单页设置。"},
            {"requirement":"已付金额扣减","state":"通过" if has_settlements and not ledger_pending else "待核",
             "evidence":"待发工资已扣除能核实的已付金额。" if has_settlements else "请用人事的已付款记录核对实际待发金额。"},
            {"requirement":"Excel 打开与实际打印","state":"待核","evidence":"如需用 Excel 发放纸质工资单，请先确认打开和打印效果。"}],
    }
    if master_only:
        report['status'] = '总表待确认'
        report['departments'] = []
        for department, selected in groups.items():
            values = [full[e.name] for e in selected]
            amounts = {caption: sum((v[c] for v in values if isinstance(v[c], Decimal)), Decimal(0))
                       for caption, c in MONEY.items()}
            amounts['工资成本'] = amounts['收入'] + amounts['雇主MPF']
            if has_settlements:
                amounts['已确认支付'] = sum(v['CT'] for v in values)
                amounts['扣已确认后待发'] = sum(v['CU'] for v in values)
            report['departments'].append({'department':department, 'people':len(selected),
                                         **{k:str(v) for k,v in amounts.items()}})
        report['checks'][2]['evidence'] = '已逐人重算总表工时、工资与成本。门店文件待总表确认后生成。'
    if calculation_model:
        report["checks"].insert(0, {"requirement":"薪酬计算服务","state":"通过",
                                   "evidence":"服务已发起本期薪酬计算，工作簿已完成重算。"})
    private={
        **report,
        "calculationModel":calculation_model,
        "mpfNames":flagged,
        "attendanceAudit":sources.attendance_audit,
        "staffSources":[{"name":e.name,"master":e.master_source,"attendance":e.attendance.sources,"confirmation":e.earliest,
                         "attendanceExemption":"本期在职办公室全职员工按月薪计薪" if office_monthly(e.master) and not e.attendance.daily and not e.settlement_only else "",
                         "attendanceFields":[{"field":ATTENDANCE_LABELS[col][0], "source":source,
                                              "value":str(e.attendance.fields[col])}
                                             for col,source in e.attendance.field_sources.items() if col in ATTENDANCE_LABELS],
                         "rate":sources.special_sources.get(e.name+"/AP"),"housing":sources.special_sources.get(e.name+"/AQ")} for e in members],
        "inputHashes":[{"file":p.name,"sha256":hashlib.sha256(p.read_bytes()).hexdigest()}
                       for p in [*roster_paths,template,*([formula_file] if formula_file else []),
                                 *attendance,*personal_attendance,*departments,*supplements,*settlement_files]],
    }
    bundle=folder/"payroll.zip"
    summary = [f"# {period.year} 年 {period.month} 月香港薪酬核验说明",
               "", f"本批计薪 {len(members)} 人。金额单位为港元，工资表已生成。",
               "", "## 薪酬汇总", "",
               *[f"- {label}为 {Decimal(entries[0][key]):,.2f} 港元。"
                 for key, label in (("收入", "总收入"), ("应付净薪", "应付净薪"),
                                    ("雇主MPF", "雇主强积金供款"), ("工资成本", "工资成本"))],
               "", "## 核验结果", "",
               *[f"- {check['requirement']}（{check['state']}）。{check['evidence']}" for check in report["checks"]],
               "", "员工资料来源、调整依据和人工待核事项见同包的核验报告。"]
    with ZipFile(bundle,"w",compression=ZIP_DEFLATED) as z:
        for path in files:
            z.write(folder/path,path)
        z.writestr("核验说明.md", "\n".join(summary)+"\n")
        z.writestr("核验报告.json",json.dumps(private,ensure_ascii=False,indent=2))
    return report

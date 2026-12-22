"""Independent API arithmetic, validated locally before publishing payroll files."""
from copy import deepcopy
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

from fastapi import HTTPException
from lxml import etree as ET
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from .confirmed import master_member
from .engine import money
from .model import call_model, calculation_config
from .workbook import NativeWorkbook, Q
from .notices import compact_pending, attention_items, employee_warnings, mpf_people, source_pending

NOTE_COLUMN = "DB"
NOTICE_FILE = "人事总表/发薪提醒与工资核对.xlsx"


async def calculate_rows(period, rows):
    """Only anonymous IDs and necessary monetary inputs leave the local machine."""
    properties = {"id": {"type": "string"}, **{
        key: {"type": "string"} for key in ("net", "cost")},
        "remaining": {"type": ["string", "null"]}}
    tool = {"name": "return_payroll_arithmetic", "description": "返回逐人的独立算薪金额",
            "parameters": {"type": "object", "properties": {
                "rows": {"type": "array", "items": {"type": "object", "properties": properties,
                    "required": list(properties), "additionalProperties": False}}},
                "required": ["rows"], "additionalProperties": False}}
    data = await call_model({"messages": [
        {"role": "system", "content": "逐行独立计算金额，使用十进制四舍五入保留两位小数。net=gross+additions-deductions；cost=gross+employer_mpf；remaining=net-paid，paid为null则remaining为null。gross已扣除当期常规扣项，不能重复扣减。逐一返回所有id，不能遗漏或重复，不推断薪酬政策。"},
        {"role": "user", "content": json.dumps({"period": period, "rows": rows})}],
        "tools": [{"type": "function", "function": tool}],
        "tool_choice": {"type": "function", "function": {"name": tool["name"]}}, "max_tokens": 4000})
    try:
        call, = data["choices"][0]["message"]["tool_calls"]
        if call["type"] != "function" or call["function"]["name"] != tool["name"]:
            raise ValueError("unexpected function")
        results = json.loads(call["function"]["arguments"])["rows"]
        if len(results) != len(rows) or {r["id"] for r in results} != {r["id"] for r in rows}:
            raise ValueError("incomplete employees")
        parsed = {}
        for result in results:
            values = {}
            for key in ("net", "cost", "remaining"):
                value = result[key]
                if key == "remaining" and value is None:
                    values[key] = None
                    continue
                if not isinstance(value, str) or len(value) > 24:
                    raise ValueError("invalid amount")
                amount = Decimal(value)
                if not amount.is_finite() or amount != money(amount):
                    raise ValueError("invalid precision")
                values[key] = money(amount)
            parsed[result["id"]] = values
        return parsed
    except (KeyError, IndexError, TypeError, ValueError, InvalidOperation) as exc:
        raise HTTPException(502, "工资金额核对暂未完成，本次未生成可下载的工资文件，请稍后重试。") from exc


def highlight(book, sheet, ref):
    fills = book.styles.find(Q+"fills")
    fill = ET.Element(Q+"fill")
    pattern = ET.SubElement(fill, Q+"patternFill", patternType="solid")
    ET.SubElement(pattern, Q+"fgColor", rgb="FFFFE699")
    ET.SubElement(pattern, Q+"bgColor", indexed="64")
    signature = ET.tostring(fill)
    index = next((i for i, item in enumerate(fills) if ET.tostring(item) == signature), None)
    if index is None:
        index = len(fills)
        fills.append(fill)
        fills.set("count", str(len(fills)))
    style = deepcopy(book.style(sheet, ref))
    style.set("fillId", str(index))
    style.set("applyFill", "1")
    book.apply_style(book.ensure(sheet, ref), style, wrap=True)


def write_notice(path, report, records):
    book = Workbook()
    notes = book.active
    notes.title = "发薪前注意事项"
    notes.append(["工资期", report["period"]])
    notes.append(["工资金额核对", report["aiReview"]])
    notes.append(["序号", "需要人事确认的事项"])
    for index, text in enumerate(report.get("pending", []), 1):
        notes.append([index, text])
    notes.column_dimensions["A"].width = 18
    notes.column_dimensions["B"].width = 100
    checks = book.create_sheet("逐人工资核对")
    checks.append(["员工", "部门", "总收入", "净薪扣减（不重复扣项）", "复核净薪", "工资表净薪", "复核工资成本", "扣除已付后待发", "注意事项", "其他净薪加项"])
    for item in records:
        checks.append([item["name"], item["department"], float(item["gross"]), float(item["deductions"]),
                       float(item["api"]["net"]), float(item["net"]), float(item["api"]["cost"]),
                       None if item["api"]["remaining"] is None else float(item["api"]["remaining"]),
                       "；".join(item["warnings"]), float(item["additions"])])
    for col in "ABCDEFGHIJ":
        checks.column_dimensions[col].width = 22 if col != "I" else 90
    if report.get("excludedEmployees"):
        skipped = book.create_sheet("未计薪员工")
        skipped.append(["员工姓名", "未计入原因", "资料位置", "需要补充或修改的内容"])
        for item in report["excludedEmployees"]:
            reasons, locations = [], []
            for detail in item["reasons"]:
                reason, separator, location = detail.rpartition("（资料位置：")
                reasons.append(reason if separator else detail)
                if separator:
                    locations.append(location.removesuffix("）"))
            skipped.append([item["name"], "；".join(reasons), "；".join(locations),
                            "按原因核对并补齐资料后，重新上传计算；该员工未计入本次工资表。"])
        for column, width in {"A": 24, "B": 70, "C": 60, "D": 60}.items():
            skipped.column_dimensions[column].width = width
    for sheet in book:
        sheet.freeze_panes = "A4" if sheet == notes else "A2"
        sheet.auto_filter.ref = f"A3:B{sheet.max_row}" if sheet == notes else sheet.dimensions
        for row in sheet:
            flagged = sheet != checks or bool(row[8].value)
            for cell in row:
                # Data from source workbooks must remain text, never executable formulas.
                if isinstance(cell.value, str):
                    cell.data_type = "s"
                cell.alignment = Alignment(vertical="top", wrap_text=True)
                if flagged:
                    cell.fill = PatternFill("solid", fgColor="FFF2CC")
        for cell in sheet[3 if sheet == notes else 1]:
            cell.font = Font(bold=True)
    book.save(path)


async def audit_payroll(folder: Path, report):
    """Fail closed on unavailable API; retain discrepancies as explicit HR warnings."""
    _, _, model = calculation_config()
    with ZipFile(folder/"payroll.zip") as archive:
        private = json.loads(archive.read("核验报告.json")) if "核验报告.json" in archive.namelist() else {}
    raw_pending=source_pending(report)
    report["mpfNames"]=list(dict.fromkeys([*report.get("mpfNames", []), *private.get("mpfNames", []), *mpf_people(raw_pending)]))
    report["pending"]=compact_pending(raw_pending)
    if report["mpfNames"] and not any('位员工在月末入职满 60 天' in note or '位员工的历史 MPF 供款记录需核对' in note for note in report["pending"]):
        report["pending"].append(f"{len(report['mpfNames'])} 位员工的历史 MPF 供款记录需核对，详情见表格黄色标注。")
    report['sourcePending'] = list(report['pending'])
    report['mpfReviewPeople'] = len(report['mpfNames'])
    book = NativeWorkbook(folder/master_member(report))
    people = book.people(book.salary, "B", 3, {})
    records = []
    for index, (name, row) in enumerate(people.items(), 1):
        def value(col):
            amount = book.values(book.salary, f"{col}{row}")
            if not isinstance(amount, Decimal) or not amount.is_finite():
                raise HTTPException(422, f"{name} 的工资表 {col}{row} 单元格不是有效金额，请检查该格的数值或公式。")
            return money(amount)
        warnings = employee_warnings(report["pending"], name, report["mpfNames"])
        source_warnings=list(warnings)
        settlement_only = book.values(book.salary, f"CW{row}") == "仅结算"
        # In the five-sheet template BH already subtracts AX:BC. BL includes those
        # deductions again, so using BH-BL would double-deduct wages. BM = BH+BE:BG-BK.
        additions = Decimal(0) if settlement_only else sum(
            (value(col) if book.values(book.salary, f"{col}{row}") is not None else Decimal(0)
             for col in ("BE", "BF", "BG")), Decimal(0))
        if settlement_only:
            warnings.append("该员工仅有已结算记录，净薪按已确认台账列示；请核对付款凭证及实际已付金额。")
        item = {"id": f"employee_{index}", "name": name,
                "department": str(book.values(book.salary, f"H{row}") or ""),
                "gross": value("BH"), "additions": additions,
                "deductions": value("BL" if settlement_only else "BK"), "employer_mpf": value("BJ"),
                "net": value("BM"), "paid": value("CT") if book.values(book.salary, "CT2") else None,
                "warnings": warnings, "sourceWarnings": source_warnings}
        item["remaining"] = value("CU") if item["paid"] is not None else None
        if item["net"] < 0:
            warnings.append("应付净薪为负数，请核对扣款。")
        if item["remaining"] is not None and item["remaining"] < 0:
            warnings.append("已付金额超过应付净薪，请核对超付。")
        records.append(item)
    if not records:
        raise HTTPException(422, "总表没有可核对工资金额的员工，请检查总表中的员工记录。")
    for start in range(0, len(records), 25):
        batch = records[start:start+25]
        inputs = [{key: None if item[key] is None else str(item[key]) for key in
                   ("id", "gross", "additions", "deductions", "employer_mpf", "paid")} for item in batch]
        calculated = await calculate_rows(report["period"], inputs)
        for item in batch:
            item["api"] = calculated[item["id"]]
            expected = {"net": money(item["gross"]+item["additions"]-item["deductions"]),
                        "cost": money(item["gross"]+item["employer_mpf"]),
                        "remaining": None if item["paid"] is None else money(item["gross"]+item["additions"]-item["deductions"]-item["paid"])}
            item["discrepancy"] = item["api"] != expected or item["net"] != expected["net"] or item["remaining"] != expected["remaining"]
            if item["api"] != expected:
                item["warnings"].append("系统复核的金额与按工资项目计算的金额不一致，请人工核算后再发薪。")
            if item["net"] != expected["net"] or item["remaining"] != expected["remaining"]:
                item["warnings"].append("工资表净薪或待发金额与独立复算不一致，请检查公式或人工修改。")
    mismatches = sum(item["discrepancy"] for item in records)
    report["apiAudit"] = {"model": model, "people": len(records), "discrepancies": mismatches,
                          "scope": "净薪、工资成本、已付扣减后的待发金额"}
    report["aiStatus"] = "工资金额需要人工核对" if mismatches else "工资金额核对完成"
    amount_status = f"其中 {mismatches} 人的金额需要人工检查" if mismatches else "未发现工资金额差异"
    report["aiReview"] = f"已核对 {len(records)} 人的净薪、工资成本及扣除已付款后的待发金额，{amount_status}。请继续核对原始考勤、工资标准及历史强积金（MPF）供款记录。"
    if report.get("excludedEmployees"):
        report["aiReview"] += f"另有 {len(report['excludedEmployees'])} 条员工记录未计入本次工资表，原因和处理要求见「未计薪员工」表。"
    additions = [f"{item['name']}：{note}" for item in records for note in item["warnings"] if note not in item["sourceWarnings"]]
    report["pending"] = compact_pending([*report.get("pending", []), *additions,
        "发薪前请核对本表黄色提醒、付款记录与历史 MPF，并完成内部发薪审批。"])
    report["attentionItems"]=attention_items(report["pending"])
    report.setdefault("checks", []).append({"requirement": "逐人工资金额核对", "state": "待核" if mismatches else "通过", "evidence": report["aiReview"]})
    write_artifacts(folder, report, records, private)


def write_artifacts(folder, report, records, private):
    """Update annotations and reports without changing any payroll amounts."""
    by_name = {item["name"]: item for item in records}
    for relative in report["files"]:
        if not relative.endswith(".xlsm") or not relative.startswith(('人事总表/', '分部门工资/')):
            continue
        path = folder/relative
        saved = NativeWorkbook(path)
        saved.columns(saved.salary, [(106, 106, 70)])
        saved.put(saved.salary, NOTE_COLUMN+"2", "发薪前注意事项（黄色）")
        highlight(saved, saved.salary, NOTE_COLUMN+"2")
        for name, row in saved.people(saved.salary, "B", 3, {}).items():
            text = "；".join(by_name[name]["warnings"])
            if relative.startswith("分部门工资/"):
                department = by_name[name]["department"]
                for other in records:
                    if other["department"] != department:
                        text = text.replace(other["name"], "其他部门员工")
            saved.put(saved.salary, f"{NOTE_COLUMN}{row}", text)
            # HR may have corrected a previously flagged row; reset the old note style.
            saved.apply_style(saved.ensure(saved.salary, f"{NOTE_COLUMN}{row}"),
                              saved.style(saved.salary, f"BN{row}"), wrap=True)
            if text:
                highlight(saved, saved.salary, f"{NOTE_COLUMN}{row}")
        if relative == master_member(report):
            saved.unlock_all()
        saved.save(path)
    notice = folder/NOTICE_FILE
    notice.parent.mkdir(parents=True, exist_ok=True)
    write_notice(notice, report, records)
    report["files"] = list(dict.fromkeys([*report["files"], NOTICE_FILE]))
    with ZipFile(folder/"payroll.zip", "w", ZIP_DEFLATED) as archive:
        for relative in report["files"]:
            archive.write(folder/relative, relative)
        archive.writestr("核验报告.json", json.dumps({**private, **report}, ensure_ascii=False, indent=2))
        archive.writestr("核验说明.md", report["aiReview"]+"\n\n"+"\n".join("- "+item for item in report["pending"]))

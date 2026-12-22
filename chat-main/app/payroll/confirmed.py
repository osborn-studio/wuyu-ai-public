"""Preview and split a reviewed five-sheet master without rerunning source imports."""
from collections import defaultdict
import calendar
from decimal import Decimal
import hashlib
import json
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from zipfile import ZipFile, ZIP_DEFLATED

from lxml import etree as ET
from openpyxl.utils import get_column_letter

from .engine import MONEY, book_summary, check_annual_leave_pay, formula, get_period, money, safe_name
from .inputs import PayrollError, clean
from .workbook import NativeWorkbook, Q, coordinates, recalculate
from .notices import source_pending, is_mpf_reminder, mpf_people


def master_member(report):
    names = [name for name in report.get('files', []) if name.startswith('人事总表/') and name.endswith('.xlsm')]
    if len(names) != 1:
        raise PayrollError('该记录缺少唯一的人事总表，请重新计算。')
    return names[0]


def read_artifact(folder, name):
    with ZipFile(folder / 'payroll.zip') as archive:
        item = archive.getinfo(name)
        if item.file_size > 24 * 1024 * 1024:
            raise PayrollError('工资文件超过可读取大小。')
        return archive.read(item)


def preview(path, sheet=None):
    book = NativeWorkbook(path)
    sheet = sheet or book.salary
    if sheet not in book.sheets:
        raise PayrollError('工作表不存在。')
    used = [coordinates(ref) for ref in book.cells[sheet] if book.values(sheet, ref) is not None]
    last_row = max((row for _, row in used), default=1)
    from openpyxl.utils import column_index_from_string
    last_col = max((column_index_from_string(col) for col, _ in used), default=1)
    rows = []
    for row in range(1, last_row + 1):
        values = [book.values(sheet, f'{get_column_letter(col)}{row}') for col in range(1, last_col + 1)]
        rows.append([str(value) if isinstance(value, Decimal) else value for value in values])
    return {'sheet':sheet, 'sheets':list(book.sheets), 'columns':[get_column_letter(i) for i in range(1,last_col+1)], 'rows':rows}


def members(book):
    salary = book.people(book.salary, 'B', 3, {})
    roster = book.people('people-List', 'E', 3, {})
    attendance = book.people('考勤', 'A', 6, {})
    if not salary or set(salary) != set(roster) or set(salary) != set(attendance):
        raise PayrollError('回传总表的薪酬、花名册和考勤名单不一致。')
    result = []
    for name, row in salary.items():
        department = clean(book.values('people-List', f'J{roster[name]}'))
        if not department or clean(book.values(book.salary, f'H{row}')) != department:
            raise PayrollError(f'{name} 的工资表与花名册部门不一致。')
        result.append(SimpleNamespace(name=name, department=department, row=row))
    return result


def totals(book, selected):
    amounts = {label: Decimal(0) for label in MONEY}
    settled = book.values(book.salary, 'CT2') is not None
    if settled:
        amounts.update({'已确认支付':Decimal(0), '扣已确认后待发':Decimal(0)})
    for employee in selected:
        for label, col in MONEY.items():
            value = book.values(book.salary, f'{col}{employee.row}')
            if not isinstance(value, Decimal):
                raise PayrollError(f'{employee.name} 的{label}不是有效金额。')
            amounts[label] += money(value)
        if settled:
            for label, col in [('已确认支付','CT'), ('扣已确认后待发','CU')]:
                value = book.values(book.salary, f'{col}{employee.row}')
                if not isinstance(value, Decimal):
                    raise PayrollError(f'{employee.name} 的{label}不是有效金额。')
                amounts[label] += money(value)
    amounts['工资成本'] = amounts['收入'] + amounts['雇主MPF']
    return {key:str(value) for key,value in amounts.items()}


def confirm_payslip(book, period, selected):
    """The reviewed master is authoritative, including manually entered totals."""
    end = max(employee.row for employee in selected)
    net = f"VLOOKUP(F7,'{book.salary}'!$B$3:$BM${end},64,FALSE)"
    formula(book, '工资单', 'F12', net)
    # Keep the original detail visible and explain any HR adjustment separately.
    # Preserve an existing settlement note in A38, including on repeated uploads.
    if all(ref in book.cells['工资单'] for ref in ('E37', 'F37', 'C40')):
        formula(book, '工资单', 'E38', f'ROUND({net}-(E37-F37-C40),2)', 'E37')
        label = '人事確認調整（已計入實發）'
        prior = book.formula('工资单', 'A38') or ''
        if label not in prior:
            if not prior:
                prior = '"' + str(book.values('工资单', 'A38') or '').replace('"', '""') + '"'
            formula(book, '工资单', 'A38', f'IF(E38<>0,"{label}",{prior.lstrip("+")})', 'A37')
    if 'E4' in book.cells['工资单']:
        end_day = calendar.monthrange(period.year, period.month)[1]
        book.put('工资单', 'E4', f'{period:%Y-%m}-01 - {period:%Y-%m}-{end_day:02d}')


def split_confirmed(upload, baseline, parent, folder, soffice):
    period = get_period(parent['period'])
    original, approved = NativeWorkbook(baseline), NativeWorkbook(upload)
    if approved.salary != f'{period.month}月薪酬':
        raise PayrollError('回传总表的工资期与原任务不一致。')
    before = {e.name:e.department for e in members(original)}
    selected = members(approved)
    if {e.name:e.department for e in selected} != before:
        raise PayrollError('回传总表改变了员工名单或部门，请从原始资料重新计算。')
    pending = source_pending(parent)
    mpf_names = list(dict.fromkeys([*parent.get('mpfNames', []), *mpf_people(pending)]))
    confirmed_names = list(parent.get('mpfConfirmedNames', []))
    original_rows = original.people(original.salary, 'B', 3, {})
    unresolved = []
    for employee in selected:
        if employee.name not in mpf_names:
            continue
        ref = f'BJ{employee.row}'
        amount = approved.values(approved.salary, ref)
        prior = original.values(original.salary, f'BJ{original_rows[employee.name]}')
        valid = isinstance(amount, Decimal) and amount.is_finite() and amount >= 0
        # A changed, manually entered contribution or an explicit existing HR
        # confirmation is evidence of review. A formula changing due to pay is not.
        filled = valid and not approved.formula(approved.salary, ref) and amount != prior
        checked = clean(approved.values(approved.salary, f'CP{employee.row}')) == '已核对'
        if valid and (filled or checked):
            approved.put(approved.salary, f'CP{employee.row}', '已核对')
            approved.put(approved.salary, f'CO{employee.row}')
            confirmed_names.append(employee.name)
        else:
            unresolved.append(employee.name)
    if mpf_names:
        pending = [note for note in pending if not is_mpf_reminder(note)]
        if unresolved:
            pending.append(f'{len(unresolved)} 位员工的历史 MPF 供款记录需核对，详情见表格黄色标注。')
    confirm_payslip(approved, period, selected)
    book_summary(approved, selected, period, approved.values(approved.salary, 'CT2') is not None)
    # Calc's profile creates deep internal paths on Windows. Keep its temporary
    # workspace short, and remove all calculation copies when this stage ends.
    with TemporaryDirectory(prefix='wuyu-confirm-') as temporary:
        recalculate([approved], Path(temporary), soffice)
    selected = members(approved)
    if period >= get_period("2026-10"):
        for employee in selected:
            check_annual_leave_pay(approved, employee.row)
    master_totals = totals(approved, selected)
    name = master_member(parent)
    master_path = folder / name
    master_path.parent.mkdir()
    approved.unlock_all()
    approved.save(master_path)
    uploaded_name = '回传总表/' + upload.name
    uploaded_path = folder / uploaded_name
    uploaded_path.parent.mkdir(exist_ok=True)
    shutil.copyfile(upload, uploaded_path)
    # Reopen after saving: shared strings have now been converted to inline strings.
    approved = NativeWorkbook(master_path)
    groups = defaultdict(list)
    for employee in selected:
        groups[employee.department].append(employee)
    exports, department_rows, books = [name], [], []
    for department, people in groups.items():
        book = NativeWorkbook(master_path)
        wanted = [e.name for e in people]
        for sheet, col, start in [(book.salary,'B',3), ('people-List','E',3), ('考勤','A',6)]:
            # Department deliverables are confirmed values. This keeps manual MPF
            # changes intact and prevents formulas retaining other stores' rows.
            for ref, cell in list(book.cells[sheet].items()):
                if cell.find(Q+'f') is not None:
                    book.put(sheet, ref, book.values(sheet, ref))
            positions = book.people(sheet, col, start, {})
            book.subset_rows(sheet, positions, wanted, start, 120)
        for ref in list(book.cells[book.salary]):
            col, row = coordinates(ref)
            if col in {'CF','CG','CH','CI'} and row >= 2:
                book.put(book.salary, ref)
        book.put('考勤','A3',f'部门：{department}')
        book.put('工资单','F7',wanted[0])
        defined = book.root.find(Q+'definedNames')
        if defined is not None:
            for entry in defined:
                if entry.get('name') == 'EmployeeNames':
                    entry.text = f"'{book.salary}'!$B$3:$B${len(wanted)+2}"
        book_summary(book, people, period, approved.values(approved.salary,'CT2') is not None)
        for sheet in book.sheets:
            book.protect(sheet, lambda ref: sheet == '工资单' and ref == 'F7')
        relative = f'分部门工资/香港工资{period:%Y%m}({safe_name(department)})_五表.xlsm'
        if relative in exports:
            raise PayrollError('部门名称生成了重复文件名，请核对部门名称。')
        exports.append(relative)
        books.append((relative, book, department, people))
    with TemporaryDirectory(prefix='wuyu-split-') as temporary:
        recalculate([book for _,book,_,_ in books], Path(temporary), soffice)
    for relative, book, department, people in books:
        actual = members(book)
        department_total = totals(book, actual)
        if department_total != totals(approved, people):
            raise PayrollError(f'{department} 拆分后的金额与确认总表不一致。')
        if {e.name for e in actual} != {e.name for e in people}:
            raise PayrollError(f'{department} 拆分后的人员名单不一致。')
        target = folder / relative
        target.parent.mkdir(exist_ok=True)
        book.save(target)
        # Also check the persisted file, including hidden cell contents.
        saved = NativeWorkbook(target)
        others = set(before) - set(wanted_name.name for wanted_name in people)
        if any(saved.values(sheet, ref) in others for sheet in saved.sheets for ref in saved.cells[sheet]
               if isinstance(saved.values(sheet, ref), str)):
            raise PayrollError(f'{department} 文件含其他部门人员数据。')
        department_rows.append({'department':department,'people':len(people),**department_total})
    report = {key:parent[key] for key in ['period','people','attendancePeople','hours','documents',
              'inputHashes','staffSources','attendanceAudit','calculationModel','excludedEmployees','formulaTemplatePeriod'] if key in parent}
    exports.append(uploaded_name)
    report.update(status='确认总表已拆分', stage='confirmed', parentRunId=parent['runId'],
                  files=exports, totals=master_totals, departments=department_rows,
                  confirmedMasterSha256=hashlib.sha256(upload.read_bytes()).hexdigest(),
                  uploadedMaster={'name':uploaded_name,'sha256':hashlib.sha256(upload.read_bytes()).hexdigest()},
                  mpfReviewPeople=len(unresolved), mpfNames=unresolved,
                  mpfConfirmedNames=list(dict.fromkeys(confirmed_names)),
                  sourcePending=pending, pending=list(pending),
                  observations=['已重新计算回传总表中的公式，保留人工填写的值。门店文件固定确认后的金额，工资单可切换员工。'],
                  checks=[{'requirement':'总表及门店文件一致性','state':'通过','evidence':'已核对每个部门的人员、收入、净薪、双方MPF及成本。'}])
    rows = {e.name:e.row for e in selected}
    report['settlements'] = []
    for item in parent.get('settlements', []):
        updated = dict(item)
        row = rows[item['name']]
        for key, col in [('gross','BH'),('net','BM'),('paid','CT'),('remaining','CU'),
                         ('employerMpf','BJ'),('employeeMpf','BK')]:
            value = approved.values(approved.salary, f'{col}{row}')
            updated[key] = str(value) if value is not None else None
        updated['cost'] = str(money(approved.values(approved.salary, f'BH{row}'))
                              + money(approved.values(approved.salary, f'BJ{row}')))
        report['settlements'].append(updated)
    with ZipFile(folder/'payroll.zip','w',ZIP_DEFLATED) as archive:
        for relative in exports:
            archive.write(folder/relative,relative)
        archive.writestr('核验报告.json',json.dumps(report,ensure_ascii=False,indent=2))
    return report

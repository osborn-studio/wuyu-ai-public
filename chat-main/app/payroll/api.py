from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
import hmac
import json
import logging
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote
from xml.etree.ElementTree import ParseError
from threading import BoundedSemaphore
from uuid import uuid4
from zipfile import BadZipFile

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response
import httpx
from lxml.etree import XMLSyntaxError
from openpyxl.utils.exceptions import InvalidFileException
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.background import BackgroundTask
from xlrd.biffh import XLRDError

from .engine import get_period, period_template, run_payroll
from .department_split import split_department_workbook
from .formula_templates import FORMULA_FILE, active_formula_file, export_formula_template, load_formulas, read_formula_template
from .audit import audit_payroll
from .inputs import PayrollError, RunPlan
from .history import PayrollHistory
from .filesystem import remove_directory
from .confirmed import master_member, preview, read_artifact, split_confirmed
from .model import calculation_config, can_send_review, request_calculation
from .prompts import SYSTEM_PROMPT
from .settlements import separate_personal_uploads


LOG = logging.getLogger(__name__)
MAX_UPLOAD_BYTES = 64 * 1024 * 1024
MAX_FILE_BYTES = 24 * 1024 * 1024
NO_STORE = {"Cache-Control":"no-store"}
EXCEL_EXTENSIONS = {".xls", ".xlsx", ".xlsm"}
HISTORY_CLEANUP_INTERVAL = 60


def authorize(request):
    if os.getenv("PAYROLL_ENABLED") != "1":
        raise HTTPException(503,"算薪尚未启用")
    token=os.getenv("PAYROLL_ACCESS_TOKEN","")
    if token:
        supplied=request.headers.get("Authorization","").removeprefix("Bearer ")
        if not hmac.compare_digest(supplied.encode(),token.encode()):
            raise HTTPException(401,"请输入算薪访问码")
        return
    local={"localhost","127.0.0.1","::1","testclient"}
    if os.getenv("PAYROLL_LOCAL_ONLY")=="1" and request.client and request.client.host in local and request.url.hostname in local:
        return
    raise HTTPException(503,"算薪需要配置访问码")


async def store_file(upload: UploadFile, directory: Path, extensions, counter, seen):
    name=upload.filename or ""
    if not name or name in {".",".."} or any(c in name for c in "/\\\x00\r\n"):
        raise PayrollError("收到无效文件名，请重新选择文件")
    if Path(name).suffix.lower() not in extensions:
        raise PayrollError(f"{name} 的文件类型不符合本栏要求")
    directory.mkdir(mode=0o700)
    dest=directory/name
    count=0
    with dest.open("xb") as f:
        while chunk:=await upload.read(64*1024):
            count+=len(chunk)
            counter[0]+=len(chunk)
            if count>MAX_FILE_BYTES or counter[0]>MAX_UPLOAD_BYTES:
                raise PayrollError("上传文件超出大小限制")
            f.write(chunk)
    if count==0:
        raise PayrollError(f"{name} 是空文件")
    key = (name, count)
    if key in seen:
        raise PayrollError(f"{name} 与另一份文件的名称和大小相同，请移除重复项")
    seen.add(key)
    return dest


def configured_inputs(period):
    root = os.getenv("PAYROLL_TEMPLATE_DIR")
    if not root or not period:
        return None, [], None
    period_folder = Path(root) / period
    folder = period_folder
    template = folder / "master.xlsm"
    if not template.is_file():
        # HR confirmed the October layout is the shared template for later runs.
        # Only the workbook layout is reused; confirmations belong to their period.
        folder = Path(root) / "2026-10"
        template = folder / "master.xlsm"
    if not template.is_file():
        return None, [], None
    dept = sorted((folder / "departments").glob("*.xlsm"))
    plan = period_folder / "confirmations.json"
    return template, dept, plan if plan.is_file() else None


async def describe_review(report):
    try:
        url, key, model = calculation_config()
    except HTTPException:
        return None,"智能核验服务尚未配置。"
    if not can_send_review(url):
        return None,"智能核验说明需要安全连接。请查阅本期核验结果。"
    data={"工资期":report["period"],"人数":report["people"],"考勤人数":report["attendancePeople"],
          "部门数":len(report["departments"]),"历史MPF需核对人数":report.get("mpfReviewPeople"),
          "待核项目数":len(report.get("pending",[])),
          "核验状态":[{"项目":x["requirement"],"状态":x["state"]} for x in report.get("checks",[])]}
    payload={"model":model,"messages":[{"role":"system","content":SYSTEM_PROMPT},
              {"role":"user","content":json.dumps(data,ensure_ascii=False)}],"max_tokens":500}
    if model.startswith("deepseek"):
        payload["thinking"]={"type":"disabled"}
    try:
        async with httpx.AsyncClient(timeout=18,trust_env=False) as client:
            response=await client.post(url,headers={"Authorization":"Bearer "+key},json=payload)
            response.raise_for_status()
            text=response.json()["choices"][0]["message"]["content"]
        if not isinstance(text,str) or not text.strip():
            raise ValueError("empty advisory")
        return text.strip()[:1800],"已生成"
    except (httpx.HTTPError,ValueError,KeyError,IndexError,TypeError):
        LOG.warning("Payroll review model advisory unavailable")
        return None,"暂时无法生成智能核验说明。请查阅本期核验结果。"


def build_payroll_router(root: Path):
    slots=BoundedSemaphore(1)
    history = PayrollHistory(root)

    def cleanup_history():
        if slots.acquire(blocking=False):
            try:
                history.cleanup()
            finally:
                slots.release()

    async def expire_history():
        while True:
            await asyncio.sleep(HISTORY_CLEANUP_INTERVAL)
            try:
                await run_in_threadpool(cleanup_history)
            except OSError:
                LOG.exception("Payroll history cleanup failed")

    @asynccontextmanager
    async def lifespan(app):
        await run_in_threadpool(cleanup_history)
        task = asyncio.create_task(expire_history())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    def prevent_cache(response: Response):
        response.headers.update(NO_STORE)

    router=APIRouter(prefix="/api/payroll",tags=["香港算薪"],lifespan=lifespan,
                     dependencies=[Depends(prevent_cache)])

    def acquire():
        if not slots.acquire(blocking=False):
            raise HTTPException(409, "正在处理算薪，请完成后再操作")

    @router.get("/help", include_in_schema=False)
    def payroll_help():
        return FileResponse(Path(__file__).resolve().parents[2] / "public/payroll-help.html",
                            media_type="text/html", headers=NO_STORE)

    @router.get("/config")
    async def config(request:Request, period: str | None = None):
        authorize(request)
        try:
            if period:
                get_period(period)
        except PayrollError as exc:
            raise HTTPException(422, str(exc)) from exc
        template, _, _ = configured_inputs(period)
        version = active_formula_file(os.getenv("PAYROLL_TEMPLATE_DIR"), period)
        template_info = {"systemTemplate": bool(template), "templatePeriod": template.parent.name if template else None,
                         "formulaPeriod": version.parent.name if version else None}
        try:
            url, _, _ = calculation_config()
        except HTTPException as exc:
            return {**template_info, "modelConfigured": False, "modelStatus": exc.detail}
        return {**template_info, "modelConfigured": True, "reviewConfigured": can_send_review(url)}

    def formula_base(period):
        month = get_period(period)
        template, _, _ = configured_inputs(period)
        if template is None:
            raise PayrollError(f"{period} 尚未配置工资母版，无法维护公式")
        return period_template(template, month, False)

    @router.get("/templates/formulas")
    def download_template_formulas(request: Request, period: str):
        authorize(request)
        try:
            book = formula_base(period)
            version = active_formula_file(os.getenv("PAYROLL_TEMPLATE_DIR"), period)
            content = export_formula_template(book, load_formulas(version), get_period(period))
            filename = quote(f"香港薪酬公式-{period}.xlsx")
            return Response(content, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}", **NO_STORE})
        except PayrollError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.post("/templates/formulas")
    async def save_template_formulas(request: Request, period: str = Form(), template: UploadFile = File()):
        authorize(request)
        acquire()
        try:
            book = await run_in_threadpool(formula_base, period)
            template_root = Path(os.environ["PAYROLL_TEMPLATE_DIR"])
            active = active_formula_file(template_root, period)
            with TemporaryDirectory(prefix=".formula-upload-", dir=template_root, ignore_cleanup_errors=True) as temporary:
                folder = Path(temporary)
                uploaded = await store_file(template, folder / "incoming", {".xlsx", ".xlsm"}, [0], set())
                changes = await run_in_threadpool(read_formula_template, uploaded, book)
                formulas = {**load_formulas(active), **changes}
                staged = folder / FORMULA_FILE
                staged.write_text(json.dumps(formulas, ensure_ascii=False, indent=2), encoding="utf-8")
                target = template_root / period / FORMULA_FILE
                target.parent.mkdir(exist_ok=True, mode=0o700)
                staged.replace(target)
            return {"formulaPeriod": period, "updatedColumns": list(changes)}
        except PayrollError as exc:
            raise HTTPException(422, str(exc)) from exc
        except (BadZipFile, InvalidFileException, XMLSyntaxError, ParseError, KeyError, ValueError) as exc:
            raise HTTPException(422, "无法读取公式工作簿，请使用算薪页下载的模板。") from exc
        finally:
            slots.release()

    @router.get("/runs")
    def list_runs(request: Request):
        authorize(request)
        acquire()
        try:
            history.cleanup()
            return {"runs": history.list()}
        finally:
            slots.release()

    @router.get("/runs/{run_id}")
    def read_run(run_id: str, request: Request):
        authorize(request)
        acquire()
        try:
            history.cleanup()
            try:
                result = history.read(run_id)
            except (ValueError, KeyError, BadZipFile):
                result = None
            if result is None:
                raise HTTPException(404, "算薪记录不存在或已满 7 天清理")
            return result
        finally:
            slots.release()

    @router.delete("/runs")
    def clear_runs(request: Request):
        authorize(request)
        acquire()
        try:
            history.clear()
            return {"cleared": True}
        finally:
            slots.release()

    @router.post("/runs")
    async def submit(request:Request, period:str=Form(), roster:list[UploadFile]=File(default=[]),
                     attendance:list[UploadFile]=File(default=[]), personal_attendance:list[UploadFile]=File(default=[]),
                     supplements:list[UploadFile]=File(default=[]), settlements:list[UploadFile]=File(default=[]),
                     ai_review:bool=Form(False)):
        authorize(request)
        if not 1 <= len(roster) <= 16:
            raise HTTPException(422,"请上传 1–16 份花名册")
        if len(attendance) + len(personal_attendance) > 40:
            raise HTTPException(422,"门店和个人考勤表两类合计最多 40 份")
        if len(supplements) > 16 or len(settlements) > 16:
            raise HTTPException(422,"补充项和结算台账每类最多 16 份")
        acquire()
        run_id=uuid4().hex
        folder=root/run_id
        retain=False
        try:
            get_period(period)
            template_path, department_paths, preset_plan = configured_inputs(period)
            if template_path is None:
                raise PayrollError(f"{period} 的后台工资模板尚未配置，请联系管理员配置后重试")
            calculation_config()
            root.mkdir(parents=True,exist_ok=True,mode=0o700)
            history.cleanup()
            folder.mkdir(mode=0o700)
            incoming=folder/"inputs"
            incoming.mkdir(mode=0o700)
            counter=[0]
            seen = set()

            async def save(upload):
                return await store_file(upload, incoming / uuid4().hex, EXCEL_EXTENSIONS, counter, seen)

            roster_paths = [await save(f) for f in roster]
            attendance_paths = [await save(f) for f in attendance]
            personal_paths = [await save(f) for f in personal_attendance]
            supplement_paths = [await save(f) for f in supplements]
            settlement_paths = [await save(f) for f in settlements]
            personal_paths, merged_payments = separate_personal_uploads(personal_paths)
            settlement_paths.extend(merged_payments)
            plan=RunPlan()
            if preset_plan:
                plan=RunPlan.model_validate_json(preset_plan.read_bytes())
            # A fresh upload uses the template's layout and formulas only.
            plan.use_period_template_inputs = False
            for correction in plan.employees.values():
                correction.use_template_master = False
            calculation_model = await request_calculation(period)
            formula_file = active_formula_file(os.getenv("PAYROLL_TEMPLATE_DIR"), period)
            result=await run_in_threadpool(
                run_payroll,period,roster_paths,attendance_paths,template_path,department_paths,plan,folder,
                os.getenv("PAYROLL_SOFFICE","soffice"),
                personal_attendance=personal_paths, supplements=supplement_paths, settlement_files=settlement_paths,
                calculation_model=calculation_model, master_only=True, formula_file=formula_file)
            if result.get("stage") != "needs_input":
                await audit_payroll(folder, result)
            for path in folder.iterdir():
                if path.name=="payroll.zip":
                    continue
                if path.is_dir():
                    remove_directory(path)
                else:
                    path.unlink()
            history.save(run_id, result)
            retain=True
            return result
        except PayrollError as exc:
            raise HTTPException(422,str(exc)) from exc
        except ValidationError as exc:
            location=" / ".join(map(str,exc.errors(include_input=False)[0]["loc"]))
            raise HTTPException(422,f"本期确认配置不符合格式：{location}") from exc
        except (BadZipFile,InvalidFileException,XLRDError,XMLSyntaxError,KeyError) as exc:
            raise HTTPException(422,"上传文件结构不完整，无法读取为支持的 Excel 工作簿") from exc
        finally:
            if not retain:
                remove_directory(folder,ignore_errors=True)
            slots.release()

    @router.get("/runs/{run_id}/download")
    def download(run_id:str,request:Request):
        authorize(request)
        acquire()
        try:
            history.cleanup()
            report = history.read(run_id)
            if report is None:
                raise HTTPException(404,"算薪文件不存在或已满 7 天清理")
            month = (report.get("period") or "").replace("-", "")
            filename = f"香港工资{month}.zip" if month else "香港工资.zip"
            return FileResponse(root/run_id/"payroll.zip",media_type="application/zip",filename=filename,
                                headers=NO_STORE,background=BackgroundTask(slots.release))
        except Exception:
            slots.release()
            raise

    def current_report(run_id):
        history.cleanup()
        report = history.read(run_id)
        if report is None:
            raise HTTPException(404, '算薪记录不存在或已满 7 天清理')
        return report

    @router.get('/runs/{run_id}/files')
    def list_files(run_id: str, request: Request):
        authorize(request)
        acquire()
        try:
            report = current_report(run_id)
            return {'files':[{'name':name, 'url':f'/api/payroll/runs/{run_id}/files/{index}'}
                             for index,name in enumerate(report.get('files',[]))]}
        finally:
            slots.release()

    @router.get('/runs/{run_id}/files/{index}')
    def download_file(run_id: str, index: int, request: Request):
        authorize(request)
        acquire()
        try:
            report = current_report(run_id)
            files = report.get('files',[])
            if index < 0 or index >= len(files):
                raise HTTPException(404, '文件不存在')
            name = files[index]
            content = read_artifact(root/run_id, name)
            media_type = ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                          if Path(name).suffix.lower() == ".xlsx" else "application/vnd.ms-excel.sheet.macroEnabled.12")
            return Response(content, media_type=media_type,
                            headers={**NO_STORE,'Content-Disposition':"attachment; filename*=UTF-8''"+quote(Path(name).name)})
        except PayrollError as exc:
            raise HTTPException(422,str(exc)) from exc
        finally:
            slots.release()

    @router.get('/runs/{run_id}/preview')
    def preview_master(run_id: str, request: Request, sheet: str | None = None):
        authorize(request)
        acquire()
        try:
            report = current_report(run_id)
            with TemporaryDirectory(prefix='preview-',dir=root) as temporary:
                path = Path(temporary)/'master.xlsm'
                path.write_bytes(read_artifact(root/run_id,master_member(report)))
                return preview(path,sheet)
        except PayrollError as exc:
            raise HTTPException(422,str(exc)) from exc
        finally:
            slots.release()

    @router.post("/split")
    async def split_uploaded_master(request: Request, master: UploadFile = File(), period: str | None = Form(None)):
        authorize(request)
        acquire()
        run_id = uuid4().hex
        folder = root / run_id
        retain = False
        try:
            if period:
                get_period(period)
            root.mkdir(parents=True, exist_ok=True, mode=0o700)
            history.cleanup()
            folder.mkdir(mode=0o700)
            upload = await store_file(master, folder / "incoming", {".xlsx", ".xlsm"}, [0], set())
            report = await run_in_threadpool(split_department_workbook, upload, period, folder)
            remove_directory(upload.parent)
            history.save(run_id, report)
            retain = True
            return report
        except PayrollError as exc:
            raise HTTPException(422, str(exc)) from exc
        except (BadZipFile, InvalidFileException, XMLSyntaxError, ParseError, KeyError, ValueError) as exc:
            raise HTTPException(422, "无法读取 Excel 总表，请检查文件能否在 Excel 中正常打开。") from exc
        finally:
            if not retain:
                remove_directory(folder, ignore_errors=True)
            slots.release()

    @router.post('/runs/{run_id}/split')
    async def confirm_and_split(run_id: str, request: Request, master: UploadFile = File()):
        authorize(request)
        acquire()
        folder = None
        retain = False
        try:
            parent = current_report(run_id)
            # Older public records omit the uploaded-source fingerprints. Carry
            # their private evidence forward so confirmations survive parent expiry.
            try:
                evidence = json.loads(read_artifact(root/run_id, '核验报告.json'))
                parent = {**evidence, **parent}
            except KeyError:
                pass
            new_id = uuid4().hex
            folder = root/new_id
            folder.mkdir(mode=0o700)
            upload = await store_file(master,folder/'incoming',{'.xlsm'},[0],set())
            baseline = folder/'original.xlsm'
            baseline.write_bytes(read_artifact(root/run_id,master_member(parent)))
            report = await run_in_threadpool(split_confirmed,upload,baseline,parent,folder,
                                             os.getenv('PAYROLL_SOFFICE','soffice'))
            await audit_payroll(folder, report)
            for path in folder.iterdir():
                if path.name == 'payroll.zip':
                    continue
                if path.is_dir():
                    remove_directory(path)
                else:
                    path.unlink()
            history.save(new_id,report)
            retain = True
            return report
        except PayrollError as exc:
            raise HTTPException(422,str(exc)) from exc
        except (BadZipFile,InvalidFileException,XMLSyntaxError,KeyError) as exc:
            raise HTTPException(422,'无法读取回传总表，请上传本次下载并确认的五表 XLSM 文件。') from exc
        finally:
            if folder is not None and not retain:
                remove_directory(folder,ignore_errors=True)
            slots.release()

    return router

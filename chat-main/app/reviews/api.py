from __future__ import annotations

import re
import json
from urllib.parse import urlsplit

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from .service import ReviewService, Conflict
from .workbook import ReviewInputError, valid_month


class TemplateConfirmation(BaseModel):
    expected_hash:str=Field(max_length=64)


class Lifecycle(BaseModel):
    month:str
    confirm:bool=False


class Store(BaseModel):
    name:str=Field(min_length=1,max_length=120)
    brand:str
    region:str='未划分门店'
    start_month:str
    aliases:list[str]=Field(default_factory=list,max_length=20)


class StoreCheck(BaseModel):
    name:str=Field(min_length=1,max_length=120)
    exclude_id:int|None=None


class Region(BaseModel):
    name:str=Field(min_length=1,max_length=120)
    brand:str


def build_reviews_router(service:ReviewService):
    router=APIRouter(prefix='/api/reviews/stars',tags=['review-stars'])

    def same_origin(request:Request):
        origin=request.headers.get('origin')
        if origin and urlsplit(origin).netloc!=request.headers.get('host'):
            raise HTTPException(403,'不允许跨站操作。')
        if request.headers.get('sec-fetch-site')=='cross-site':raise HTTPException(403,'不允许跨站操作。')

    def authorize(request:Request):
        # Public access is explicitly approved. Keep cross-site write protection.
        same_origin(request)

    def invoke(fn,*args):
        try:return fn(*args)
        except Conflict as e:raise HTTPException(409,str(e)) from None
        except ReviewInputError as e:raise HTTPException(422,str(e)) from None

    def file_response(path,name):
        return FileResponse(path,filename=name,media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',headers={'Cache-Control':'no-store'})

    @router.post('/template/confirm',dependencies=[Depends(authorize)])
    def confirm_template(body:TemplateConfirmation):return invoke(service.confirm_template,body.expected_hash)

    @router.get('/template/download',dependencies=[Depends(authorize)])
    def template_download():return file_response(invoke(service.template_file),'星级评价_已确认模板.xlsx')

    async def template_bytes(file):
        try:
            if not (file.filename or '').lower().endswith('.xlsx'):raise HTTPException(422,'只支持 .xlsx 模板。')
            content=await file.read(32*1024*1024+1)
            if len(content)>32*1024*1024:raise HTTPException(413,'文件不能超过32MB。')
            if not content:raise HTTPException(422,'上传文件为空。')
            return content
        finally:await file.close()

    @router.post('/template/preview',dependencies=[Depends(authorize)])
    async def preview_template(file:UploadFile=File(...),expected_hash:str=Form(...),month:str=Form('')):
        content=await template_bytes(file)
        return await run_in_threadpool(invoke,service.preview_template,content,expected_hash,month or None)

    @router.post('/template/upload',dependencies=[Depends(authorize)])
    async def upload_template(file:UploadFile=File(...),expected_hash:str=Form(...),confirm:bool=Form(False),new_stores:str=Form('[]'),file_hash:str=Form(''),month:str=Form('')):
        content=await template_bytes(file)
        try:records=json.loads(new_stores)
        except (ValueError,TypeError):raise HTTPException(422,'新门店确认格式无效。') from None
        return await run_in_threadpool(invoke,service.upload_template,content,expected_hash,confirm,records,file_hash,month or None)

    @router.post('/regions',status_code=201,dependencies=[Depends(authorize)])
    def add_region(body:Region):return invoke(service.add_region,body.model_dump())

    @router.get('/history/download',dependencies=[Depends(authorize)])
    def history_download(month:str):
        return file_response(invoke(service.export_history,month),month+'大衆点評_星级评价.xlsx')

    @router.post('/stores/check',dependencies=[Depends(authorize)])
    def check_store(body:StoreCheck):
        return {'duplicate':service.duplicate_store(body.name,body.exclude_id)}

    @router.get('/history',dependencies=[Depends(authorize)])
    def history_state(month:str,response:Response):
        response.headers['Cache-Control']='no-store'
        return invoke(service.month_state,month)

    @router.get('/config',dependencies=[Depends(authorize)])
    def config(response:Response):
        response.headers['Cache-Control']='no-store'
        return service.config()

    @router.get('/stores',dependencies=[Depends(authorize)])
    def stores(response:Response):
        response.headers['Cache-Control']='no-store'
        return {'stores':service.public_stores()}

    def save(body,ident=None):
        try:return service.public_store(service.save_store(body.model_dump(exclude_unset=True),ident))
        except Conflict as e:raise HTTPException(409,str(e)) from None
        except ReviewInputError as e:raise HTTPException(422,str(e)) from None

    @router.post('/stores',status_code=201,dependencies=[Depends(authorize)])
    def add_store(body:Store):return save(body)

    @router.patch('/stores/{ident}',dependencies=[Depends(authorize)])
    def edit_store(ident:int,body:Store):return save(body,ident)

    @router.post('/stores/{ident}/stop',dependencies=[Depends(authorize)])
    def stop_store(ident:int,body:Lifecycle):return invoke(service.change_store_state,ident,body.month,body.confirm,False)

    @router.post('/stores/{ident}/restore',dependencies=[Depends(authorize)])
    def restore_store(ident:int,body:Lifecycle):return invoke(service.restore_store,ident,body.month,body.confirm)

    @router.delete('/stores/{ident}',dependencies=[Depends(authorize)])
    def delete_store(ident:int,body:Lifecycle):return invoke(service.change_store_state,ident,body.month,body.confirm,True)

    @router.post('/jobs',status_code=202,dependencies=[Depends(authorize)])
    async def create_job(background:BackgroundTasks,month:str=Form(...),replace_month:bool=Form(False),file:UploadFile=File(...)):
        try:
            valid_month(month)
            if not (file.filename or '').lower().endswith('.xlsx'):raise ReviewInputError('只支持 .xlsx 原始点评文件。')
            chunks=[];size=0
            while chunk:=await file.read(1024*1024):
                size+=len(chunk)
                if size>32*1024*1024:raise HTTPException(413,'文件不能超过32MB。')
                chunks.append(chunk)
            if not size:raise ReviewInputError('上传文件为空。')
            token=service.reserve(month,b''.join(chunks),replace_month)
        except Conflict as e:raise HTTPException(409,str(e)) from None
        except ReviewInputError as e:raise HTTPException(422,str(e)) from None
        finally:await file.close()
        background.add_task(service.run,token)
        return {'token':token,'status':'running'}

    def find(token):
        if not re.fullmatch(r'[A-Za-z0-9_-]{43}',token):raise HTTPException(404,'任务不存在。')
        job=service.job(token)
        if not job:raise HTTPException(404,'任务不存在。')
        return job

    @router.get('/jobs/{token}',dependencies=[Depends(authorize)])
    def get_job(token:str,response:Response):
        response.headers['Cache-Control']='no-store'
        obj=find(token);obj.pop('base_token',None)
        return obj

    @router.get('/jobs/{token}/download',dependencies=[Depends(authorize)])
    def download(token:str):
        job=find(token)
        if job['status']!='succeeded':raise HTTPException(409,'任务未生成可下载结果。')
        path=service.root/token/'result.xlsx'
        if not path.is_file():raise HTTPException(404,'结果文件不存在。')
        return FileResponse(path,filename=job['month']+'大衆点評_星级评价.xlsx',media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',headers={'Cache-Control':'no-store'})
    return router

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import sqlite3
import time
import tempfile
import threading
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
from pathlib import Path
from .template import inspect_template, valid_region
from .sync import sync_workbook, append_blank_month

from .workbook import (BRANDS, REGIONS, ReviewInputError, build_workbook,
                       canonical, groups, populated_months, seed_stores, valid_month, project_history, read_counts, is_active)

LOGGER=logging.getLogger(__name__)


class Conflict(ValueError):pass


class ReviewService:
    """Single application-worker queue; SQLite transactions protect roster/history."""
    def __init__(self,root:Path,template:Path,*,portal_stars=False):
        self.portal_stars=portal_stars
        self.root=Path(root);self.template=Path(template)
        self.root.mkdir(parents=True,exist_ok=True)
        self.db=self.root/'reviews.db'
        self._db_lock=threading.RLock()
        self._pending_files={}
        self.initial_months=populated_months(self.template)
        # Existing access-code files are left untouched, but no longer used.
        with self.connection() as c:
            c.executescript('''
              CREATE TABLE IF NOT EXISTS stores(id INTEGER PRIMARY KEY, payload TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS jobs(token TEXT PRIMARY KEY, month TEXT NOT NULL,
                status TEXT NOT NULL, created REAL NOT NULL, finished REAL, input_hash TEXT,
                report TEXT NOT NULL DEFAULT '{}', error TEXT, base_token TEXT);
              CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, created REAL, action TEXT, payload TEXT);
            ''')
            if not c.execute("SELECT 1 FROM meta WHERE key='roster_initialized'").fetchone() and not c.execute('SELECT 1 FROM stores LIMIT 1').fetchone():
                for store in seed_stores(self.template):
                    store['locked']=True
                    c.execute('INSERT INTO stores VALUES(?,?)',(store['id'],json.dumps(store,ensure_ascii=False)))
            c.execute("INSERT OR IGNORE INTO meta VALUES('roster_initialized','1')")
            if c.execute("SELECT 1 FROM meta WHERE key='template_reset'").fetchone():self.initial_months=[]
            # This deployment runs one Uvicorn worker. Interrupted tasks never publish.
            c.execute("UPDATE jobs SET status='failed',error='服务重启中断，请重新上传。',finished=? WHERE status='running'",(time.time(),))

    @contextmanager
    def connection(self):
        with self._db_lock:
            c=sqlite3.connect(self.db,timeout=20)
            c.row_factory=sqlite3.Row
            self._pending_files[id(c)]=[]
            try:
                c.execute('PRAGMA foreign_keys=ON')
                yield c
                c.commit()
            except BaseException as error:
                c.rollback()
                for path in self._pending_files[id(c)]:
                    try:path.unlink(missing_ok=True)
                    except OSError:LOGGER.exception('Could not clean uncommitted template %s',path)
                if isinstance(error,sqlite3.OperationalError) and any(word in str(error).lower() for word in ('locked','busy')):
                    raise Conflict('门店数据正在被其他操作占用，本次操作未保存，请稍后重试。') from None
                raise
            finally:
                self._pending_files.pop(id(c),None)
                c.close()

    def next_template_version(self,c):
        state=self.template_state(c)
        folder=self.root/'templates';folder.mkdir(exist_ok=True)
        numbers=[int(state['version'][1:])] if state['version'] else [0]
        # A process crash can leave an uncommitted snapshot. Never overwrite it.
        for path in folder.glob('V*.xlsx'):
            number=path.name.split('.')[0][1:]
            if number.isdigit():numbers.append(int(number))
        return 'V'+str(max(numbers)+1)

    def write_snapshot(self,c,path,content):
        with path.open('xb') as f:
            self._pending_files[id(c)].append(path)
            f.write(content)

    def stores(self):
        with self.connection() as c:return [json.loads(x[0]) for x in c.execute('SELECT payload FROM stores ORDER BY id')]

    @staticmethod
    def public_store(store):return {k:v for k,v in store.items() if k!='aliases'}

    def public_stores(self):return [self.public_store(s) for s in self.stores() if not s.get('deleted')]

    def region_items(self,c):
        row=c.execute("SELECT value FROM meta WHERE key='regions'").fetchone()
        return json.loads(row[0]) if row else []

    @staticmethod
    def awaiting_template(c):
        return bool(c.execute("SELECT 1 FROM meta WHERE key='awaiting_template'").fetchone())

    def region_names(self,c):return list(dict.fromkeys([*REGIONS,*[r['name'] for r in self.region_items(c)]]))

    def add_region(self,payload):
        brand=payload.get('brand');name=valid_region(payload.get('name'),brand)
        with self.connection() as c:
            c.execute('BEGIN IMMEDIATE');self.ensure_idle(c)
            if name in self.region_names(c):raise Conflict('该地区已经存在。')
            regions=self.region_items(c)+[{'name':name,'brand':brand}]
            c.execute("INSERT OR REPLACE INTO meta VALUES('regions',?)",(json.dumps(regions,ensure_ascii=False),))
            state=self.sync_template(c)
            c.execute('INSERT INTO audit(created,action,payload) VALUES(?,?,?)',(time.time(),'region_create',json.dumps(payload,ensure_ascii=False)))
            return {'regions':self.region_names(c),'template':state}

    def publish_template(self,c,content,roster,source,original=None):
        state=self.template_state(c)
        version=self.next_template_version(c)
        folder=self.root/'templates';folder.mkdir(exist_ok=True)
        target=folder/(version+'.xlsx')
        self.write_snapshot(c,target,content)
        if original is not None:
            self.write_snapshot(c,folder/(version+'.uploaded.xlsx'),original)
        signature=hashlib.sha256(content+json.dumps(roster,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        state.update(confirmed=True,awaiting_upload=False,version=version,source=source,source_signature=signature,candidate_hash=signature,
                     hash=hashlib.sha256(content).hexdigest(),saved_at=datetime.now(timezone(timedelta(hours=8))).isoformat())
        c.execute("INSERT OR REPLACE INTO meta VALUES('template',?)",(json.dumps(state,ensure_ascii=False),))
        c.execute("INSERT OR REPLACE INTO meta VALUES('template_base',?)",(version,))
        c.execute("DELETE FROM meta WHERE key='awaiting_template'")
        c.execute('INSERT INTO audit(created,action,payload) VALUES(?,?,?)',(time.time(),'template_'+source,json.dumps(state,ensure_ascii=False)))
        return state

    def sync_template(self,c,renames=None):
        roster=[json.loads(x[0]) for x in c.execute('SELECT payload FROM stores ORDER BY id')]
        with tempfile.TemporaryDirectory(dir=self.root) as temporary:
            synced=Path(temporary)/'synced.xlsx';projected=Path(temporary)/'projected.xlsx'
            sync_workbook(self.base_file(c),synced,roster,self.region_items(c),renames=renames)
            project_history(synced,projected,roster)
            return self.publish_template(c,projected.read_bytes(),roster,'sync')

    def base_file(self,c,confirmed=True):
        if self.awaiting_template(c):raise Conflict('点评数据已清空，请先上传最新模板建立底表。')
        override=c.execute("SELECT value FROM meta WHERE key='template_base'").fetchone()
        if override:return self.root/'templates'/(override[0]+'.xlsx')
        latest=c.execute("SELECT value FROM meta WHERE key='latest'").fetchone()
        if latest:
            # A completed generation publishes the same full history as an
            # immutable template version. Use it as the next input: users may
            # have the task's history.xlsx open (and exclusively locked) in Excel.
            published=c.execute("SELECT value FROM meta WHERE key='template'").fetchone()
            if published:
                state=json.loads(published[0])
                if state.get('source')=='generation':
                    return self.root/'templates'/(state['version']+'.xlsx')
            folder=self.root/latest[0]
            return folder/'history.xlsx' if (folder/'history.xlsx').is_file() else folder/'result.xlsx'
        saved=c.execute("SELECT value FROM meta WHERE key='template'").fetchone() if confirmed else None
        return self.root/'templates'/(json.loads(saved[0])['version']+'.xlsx') if saved else self.template

    @staticmethod
    def ensure_idle(c):
        if c.execute("SELECT 1 FROM jobs WHERE status='running'").fetchone():raise Conflict('正在生成表格，请完成后再维护模板或门店。')

    def template_state(self,c):
        item=c.execute("SELECT value FROM meta WHERE key='template'").fetchone()
        state=json.loads(item[0]) if item else {'confirmed':False,'version':None,'saved_at':None}
        state['awaiting_upload']=self.awaiting_template(c)
        roster=[json.loads(x[0]) for x in c.execute('SELECT payload FROM stores ORDER BY id')]
        base=b'awaiting-first-upload' if state['awaiting_upload'] else self.base_file(c,False).read_bytes()
        state['candidate_hash']=hashlib.sha256(base+json.dumps(roster,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        state['filename']='星级评价横向历史模板.xlsx'
        return state

    def confirm_template(self,expected_hash):
        with self.connection() as c:
            c.execute('BEGIN IMMEDIATE');self.ensure_idle(c)
            state=self.template_state(c)
            if state['awaiting_upload']:raise Conflict('点评数据已清空，请先上传最新模板，不能恢复内置历史底表。')
            if expected_hash!=state['candidate_hash']:raise Conflict('底表已更新，请刷新后确认最新模板版本。')
            if state.get('source_signature')==expected_hash:return state
            folder=self.root/'templates';folder.mkdir(exist_ok=True)
            version=self.next_template_version(c);path=folder/(version+'.xlsx')
            roster=[json.loads(x[0]) for x in c.execute('SELECT payload FROM stores ORDER BY id')]
            with tempfile.TemporaryDirectory(dir=self.root) as temporary:
                projected=Path(temporary)/'projected.xlsx'
                project_history(self.base_file(c,False),projected,roster)
                self.write_snapshot(c,path,projected.read_bytes())
            state.update(confirmed=True,version=version,source_signature=expected_hash,hash=hashlib.sha256(path.read_bytes()).hexdigest(),saved_at=datetime.now(timezone(timedelta(hours=8))).isoformat())
            c.execute("INSERT OR REPLACE INTO meta VALUES('template',?)",(json.dumps(state,ensure_ascii=False),))
            c.execute('INSERT INTO audit(created,action,payload) VALUES(?,?,?)',(time.time(),'template_confirm',json.dumps(state,ensure_ascii=False)))
            return state

    def template_file(self):
        with self.connection() as c:
            state=self.template_state(c)
            if not state['confirmed']:raise Conflict('请先确认并保存模板版本。')
            return self.root/'templates'/(state['version']+'.xlsx')

    def template_diff(self,c,source,month=None):
        roster=[json.loads(x[0]) for x in c.execute('SELECT payload FROM stores ORDER BY id')]
        initial=self.awaiting_template(c)
        diff=inspect_template(source,self.template if initial else self.base_file(c),roster,month,initial=initial)
        # An older template can predate a store added in maintenance. Restore
        # its blank block automatically; never discard saved historical values.
        diff['restored_stores']=[]
        if diff['missing_stores']:
            import openpyxl
            base=openpyxl.load_workbook(self.base_file(c),data_only=False)
            try:
                by_name={canonical(s['name']):s for s in roster}
                blocks={canonical(g['name']):g for g in groups(base.active) if not g['summary']}
                protected=[]
                for item in diff['missing_stores']:
                    key=canonical(item['name']);store=by_name.get(key);block=blocks.get(key)
                    blank=block and not any(cell.value is not None for row in base.active.iter_rows(
                        min_row=block['row'],max_row=block['row']+4,min_col=4) for cell in row)
                    (diff['restored_stores'] if store and not store.get('deleted') and blank else protected).append(item)
                diff['missing_stores']=protected
            finally:base.close()
        diff['initial_stores']=diff['new_stores'] if initial else []
        if initial:diff['new_stores']=[]
        existing=self.region_names(c)
        diff['new_regions']=[r for r in diff.pop('regions') if r['name'] not in existing]
        # Include aliases in collision checks; never create a second owner.
        taken={canonical(n) for s in roster for n in [s['name'],*s.get('aliases',[])]}
        if any(canonical(s['name']) in taken for s in diff['new_stores']):
            raise ReviewInputError('新增门店名称已属于现有门店，请核对名称，勿重复新增。')
        return diff,roster

    def preview_template(self,content,expected_hash,month=None):
        with self.connection() as c:
            c.execute('BEGIN IMMEDIATE');self.ensure_idle(c)
            state=self.template_state(c)
            if expected_hash!=state['candidate_hash']:raise Conflict('底表已更新，请刷新后重新预览。')
            with tempfile.TemporaryDirectory(dir=self.root) as temporary:
                path=Path(temporary)/'preview.xlsx';path.write_bytes(content)
                diff,_=self.template_diff(c,path,month)
            diff.pop('names')
            diff['initial_store_count']=len(diff.pop('initial_stores'))
            missing=diff['missing_stores']
            return dict(diff,candidate_hash=state['candidate_hash'],file_hash=hashlib.sha256(content).hexdigest(),can_upload=not missing,
                        message=('上传模板缺少已有历史数据的门店：'+'、'.join(s['name'] for s in missing)+'。请使用已保存模板，或下载已确认模板后修改再上传，避免覆盖历史。') if missing else
                        '将按门店维护记录补齐已登记门店，无需重复新增或确认投入使用月份。' if diff['restored_stores'] else
                        '请确认新增门店的预计开放月份；地区将一并同步。')

    def upload_template(self,content,expected_hash,confirm,new_stores=None,file_hash=None,month=None):
        if not confirm:raise ReviewInputError('请确认将上传文件保存为最新模板。')
        if file_hash and file_hash!=hashlib.sha256(content).hexdigest():raise Conflict('文件已改变，请重新预览并确认。')
        with self.connection() as c:
            c.execute('BEGIN IMMEDIATE');self.ensure_idle(c)
            state=self.template_state(c)
            if expected_hash!=state['candidate_hash']:raise Conflict('底表已更新，请刷新后上传最新模板。')
            with tempfile.TemporaryDirectory(dir=self.root) as temporary:
                source=Path(temporary)/'upload.xlsx';source.write_bytes(content)
                diff,roster=self.template_diff(c,source,month)
                if diff['missing_stores']:
                    raise ReviewInputError('上传模板缺少已有历史数据的门店：'+'、'.join(s['name'] for s in diff['missing_stores'])+'。请使用已保存模板，或下载已确认模板后修改再上传，避免覆盖历史。')
                confirmations=new_stores or []
                if not isinstance(confirmations,list) or any(not isinstance(s,dict) or not isinstance(s.get('name'),str) for s in confirmations):
                    raise ReviewInputError('新门店确认格式无效。')
                starts={canonical(s['name']):valid_month(s.get('start_month')) for s in confirmations}
                if len(starts)!=len(confirmations) or set(starts)!={canonical(s['name']) for s in diff['new_stores']}:
                    raise ReviewInputError('请逐家确认新增门店的预计开放月份后再上传。')
                if diff['new_stores'] and not file_hash:raise ReviewInputError('请先预览模板并确认新门店，不能跳过文件确认。')
                next_id=max((s['id'] for s in roster),default=0)+1
                if diff['initial_stores'] and not file_hash:raise ReviewInputError('请先预览并确认首次上传的模板。')
                for i,item in enumerate(diff['initial_stores']+diff['new_stores']):
                    store=dict(item,id=next_id+i,start_month=starts.get(canonical(item['name']),'2000-01'),aliases=[],locked=True)
                    roster.append(store)
                    c.execute('INSERT INTO stores VALUES(?,?)',(store['id'],json.dumps(store,ensure_ascii=False)))
                    c.execute('INSERT INTO audit(created,action,payload) VALUES(?,?,?)',(time.time(),'store_import',json.dumps(store,ensure_ascii=False)))
                regions=self.region_items(c)+diff['new_regions']
                c.execute("INSERT OR REPLACE INTO meta VALUES('regions',?)",(json.dumps(regions,ensure_ascii=False),))
                synced=Path(temporary)/'synced.xlsx';checked=Path(temporary)/'checked.xlsx'
                if diff['restored_months']:
                    restored=Path(temporary)/'restored.xlsx'
                    append_blank_month(source,restored,month)
                    source=restored
                    # Validate the repaired structure as strictly as an ordinary upload.
                    inspect_template(source,self.base_file(c),roster)
                sync_workbook(source,synced,roster,regions)
                project_history(synced,checked,roster)
                # Retain byte-exact input when no structural/lifecycle projection is needed.
                adjusted=bool(diff['restored_stores'] or diff['restored_months'] or diff['new_stores'] or (diff['new_regions'] and not self.awaiting_template(c)) or any(s.get('end_month') or s['start_month']!='2000-01' for s in roster))
                final_content=checked.read_bytes() if adjusted else content
            for store in roster:
                if canonical(store['name']) in diff['names'] and not store.get('locked'):
                    store['locked']=True
                    c.execute('UPDATE stores SET payload=? WHERE id=?',(json.dumps(store,ensure_ascii=False),store['id']))
            state=self.publish_template(c,final_content,roster,'upload',original=content)
            # Reports before this upload no longer describe the user-edited base.
            c.execute("INSERT OR REPLACE INTO meta VALUES('template_uploaded_at',?)",(str(time.time()),))
            return state

    def export_history(self,month):
        from .layout import REGIONAL_LAYOUT_VERSION
        valid_month(month)
        with self.connection() as c:
            base=self.base_file(c)
            stores=[json.loads(r[0]) for r in c.execute('SELECT payload FROM stores ORDER BY id')]
            key=hashlib.sha256(REGIONAL_LAYOUT_VERSION+base.read_bytes()+json.dumps(stores,sort_keys=True,ensure_ascii=False).encode()+month.encode()).hexdigest()
        # Templates are immutable snapshots. Excel rendering needs no database
        # transaction, and must not block stop/delete behind a writer lock.
        folder=self.root/'exports';folder.mkdir(exist_ok=True)
        output=folder/(key+'.xlsx')
        if not output.exists():
            with tempfile.TemporaryDirectory(dir=folder) as temporary_dir:
                temporary=Path(temporary_dir)/'export.xlsx'
                project_history(base,temporary,stores,month)
                if not output.exists():temporary.replace(output)
        return output

    def month_state(self,month):
        valid_month(month)
        with self.connection() as c:
            if self.awaiting_template(c):return {'month':month,'available':False,'report':None}
            uploaded=c.execute("SELECT value FROM meta WHERE key='template_uploaded_at'").fetchone()
            row=c.execute("SELECT token FROM jobs WHERE month=? AND status='succeeded' AND created>? ORDER BY finished DESC LIMIT 1",(month,float(uploaded[0]) if uploaded else 0)).fetchone()
            stores=[json.loads(r[0]) for r in c.execute('SELECT payload FROM stores ORDER BY id')]
            available=month in populated_months(self.base_file(c))
        report=None
        if row:
            _,report=read_counts(self.root/row[0]/'raw.xlsx',month,stores)
            report['store_count']=sum(is_active(s,month) for s in stores)
            saved=self.job(row[0])['report']
            report.update({k:v for k,v in saved.items() if k.startswith('model_') or k=='analysis_mode'})
        return {'month':month,'available':available,'report':report}

    def config(self):
        with self.connection() as c:
            months=[r[0] for r in c.execute("SELECT DISTINCT month FROM jobs WHERE status='succeeded' ORDER BY month")]
            latest=c.execute("SELECT value FROM meta WHERE key='latest'").fetchone()
            active=c.execute("SELECT token,month FROM jobs WHERE status='running' ORDER BY created DESC LIMIT 1").fetchone()
            if c.execute("SELECT 1 FROM meta WHERE key='template_base'").fetchone():latest=None
            template=self.template_state(c)
            available=[] if self.awaiting_template(c) else populated_months(self.base_file(c))
            regions=self.region_names(c)
        now=datetime.now(timezone(timedelta(hours=8)))
        previous=now.replace(day=1)-timedelta(days=1)
        from .llm_analysis import public_config
        return dict(fixed_template=True,template=template,default_month=previous.strftime('%Y-%m'),available_months=available,generated_months=months,protected_months=sorted(set(months+self.initial_months+available)),latest_job=latest[0] if latest else None,brands=BRANDS,regions=regions,max_bytes=32*1024*1024,
                    active_job=dict(active) if active else None,
                    star_analysis_mode='whole_table_stars' if self.portal_stars else 'local_stars', workflow=['stars_optional','analysis_optional'], **public_config(stars=True))

    def duplicate_store(self,name,store_id=None):
        key=canonical(name)
        return next((self.public_store(s) for s in self.stores()
                     if s['id']!=store_id and key in {canonical(n) for n in [s['name'],*s.get('aliases',[])]}),None)

    def save_store(self,payload,store_id=None):
        name=str(payload.get('name','')).strip();brand=payload.get('brand')
        region=payload.get('region') or '未划分门店'
        start=valid_month(payload.get('start_month'))
        aliases=payload.get('aliases',[])
        if not name or len(name)>120 or name.startswith(('=','+','-','@')):raise ReviewInputError('请填写有效的门店全名（最多120字）。')
        valid_region(region,brand)
        if (brand=='示例甲店' and not name.startswith('示例甲店')) or (brand=='乙店' and not name.startswith('乙店')) or (brand=='丙店铺' and '丙店铺' not in name):
            raise ReviewInputError('门店全名须包含对应品牌，避免跨品牌合并。')
        if region!='未划分门店' and not region.startswith(brand):raise ReviewInputError('区域与品牌不一致。')
        if not isinstance(aliases,list) or len(aliases)>20 or any(not isinstance(x,str) or not x.strip() or len(x)>120 for x in aliases):raise ReviewInputError('别名最多20个，每个不超过120字。')
        aliases=list(dict.fromkeys(x.strip() for x in aliases))
        with self.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            if self.awaiting_template(c):raise Conflict('请先上传最新模板，再新增门店；新增门店会同步到该模板。')
            if region not in self.region_names(c):raise ReviewInputError('地区尚未登记，请先新增地区。')
            if c.execute("SELECT 1 FROM jobs WHERE status='running'").fetchone():raise Conflict('正在生成表格，请完成后再维护门店。')
            stores=[json.loads(x[0]) for x in c.execute('SELECT payload FROM stores')]
            old=next((s for s in stores if s['id']==store_id),None)
            if store_id is not None and old is None:raise ReviewInputError('门店不存在。')
            if old and old.get('deleted'):raise Conflict('该门店已删除或归档。')
            if old and 'aliases' not in payload:aliases=old.get('aliases',[])
            if old and old.get('locked') and any(old[k]!=v for k,v in [('name',name),('brand',brand),('region',region),('start_month',start)]):
                raise Conflict('已在历史表使用的门店仅允许维护别名，不能改变名称、品牌、区域或预计开放月份。')
            keys={canonical(x) for x in [name,*aliases]}
            for s in stores:
                if s['id']!=store_id and keys.intersection(canonical(x) for x in [s['name'],*s['aliases']]):
                    raise Conflict(f'门店已存在：{s["name"]}（{s["region"]}）。名称或别名重复，请维护已有门店。')
            ident=store_id or max((s['id'] for s in stores),default=0)+1
            store=dict(old or {},id=ident,name=name,brand=brand,region=region,start_month=start,aliases=aliases,locked=bool(old and old.get('locked')))
            c.execute('INSERT OR REPLACE INTO stores VALUES(?,?)',(ident,json.dumps(store,ensure_ascii=False)))
            c.execute('INSERT INTO audit(created,action,payload) VALUES(?,?,?)',(time.time(),'store_update' if old else 'store_create',json.dumps(store,ensure_ascii=False)))
            self.sync_template(c,{canonical(old['name']):name} if old and old['name']!=name else None)
            # New/edited blank rows have not been calculated against prior raw jobs.
            c.execute("INSERT OR REPLACE INTO meta VALUES('template_uploaded_at',?)",(str(time.time()),))
        return store

    def restore_store(self,ident,month,confirm):
        """Undo a mistaken stop on the same store; never create a second identity."""
        valid_month(month)
        if not confirm:raise ReviewInputError('请确认撤销停用并恢复使用后再操作。')
        with self.connection() as c:
            c.execute('BEGIN IMMEDIATE');self.ensure_idle(c)
            row=c.execute('SELECT payload FROM stores WHERE id=?',(ident,)).fetchone()
            if not row:raise ReviewInputError('门店不存在。')
            store=json.loads(row[0])
            if store.get('deleted'):raise Conflict('该门店已删除或归档，不能按停用门店恢复。')
            if not store.get('end_month'):return {'mode':'restored','store':self.public_store(store)}
            if store['end_month']!=month:raise Conflict('停用月份已变化，请刷新门店列表后再恢复。')
            store.pop('end_month')
            c.execute('UPDATE stores SET payload=? WHERE id=?',(json.dumps(store,ensure_ascii=False),ident))
            c.execute('INSERT INTO audit(created,action,payload) VALUES(?,?,?)',(time.time(),'store_restored',json.dumps(store,ensure_ascii=False)))
            self.sync_template(c)
            c.execute("INSERT OR REPLACE INTO meta VALUES('template_uploaded_at',?)",(str(time.time()),))
        return {'mode':'restored','store':self.public_store(store)}

    def change_store_state(self,ident,month,confirm,delete):
        valid_month(month)
        if not confirm:raise ReviewInputError('请确认生效月份及历史保留规则后再操作。')
        with self.connection() as c:
            c.execute('BEGIN IMMEDIATE');self.ensure_idle(c)
            row=c.execute('SELECT payload FROM stores WHERE id=?',(ident,)).fetchone()
            if not row:raise ReviewInputError('门店不存在。')
            store=json.loads(row[0])
            if store.get('deleted'):raise Conflict('门店已经删除或归档。')
            if month<store['start_month']:raise ReviewInputError('停用月份不能早于预计开放月份。')
            if store.get('end_month') and month>store['end_month']:raise Conflict('不能通过修改停用月份恢复已停止的统计。')
            store['end_month']=month
            if delete:store['deleted']=True
            mode=('archived' if store.get('locked') else 'deleted') if delete else 'stopped'
            if delete and not store.get('locked'):store['end_month']=store['start_month']
            if delete and not store.get('locked'):
                c.execute('DELETE FROM stores WHERE id=?',(ident,))
            else:c.execute('UPDATE stores SET payload=? WHERE id=?',(json.dumps(store,ensure_ascii=False),ident))
            c.execute('INSERT INTO audit(created,action,payload) VALUES(?,?,?)',(time.time(),'store_'+mode,json.dumps(store,ensure_ascii=False)))
            self.sync_template(c)
        return {'mode':mode,'store':self.public_store(store)}

    def reserve(self,month,raw_bytes,replace_month=False):
        valid_month(month)
        token=secrets.token_urlsafe(32)
        with self.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            if not c.execute("SELECT 1 FROM meta WHERE key='template'").fetchone():raise Conflict('请先确认并保存模板版本。')
            if c.execute("SELECT 1 FROM jobs WHERE status='running'").fetchone():raise Conflict('已有星级任务正在处理，请稍后重试。')
            if not replace_month and (month in populated_months(self.base_file(c)) or month in self.initial_months or c.execute("SELECT 1 FROM jobs WHERE month=? AND status='succeeded'",(month,)).fetchone()):
                raise Conflict('该月份已生成。如需更新结果，请勾选“重算所选月份”后再提交。')
            base=c.execute("SELECT value FROM meta WHERE key='latest'").fetchone()
            directory=self.root/token;directory.mkdir(mode=0o700)
            (directory/'raw.xlsx').write_bytes(raw_bytes)
            (directory/'base.xlsx').write_bytes(self.base_file(c).read_bytes())
            c.execute('INSERT INTO jobs(token,month,status,created,input_hash,base_token) VALUES(?,?,?,?,?,?)',
                      (token,month,'running',time.time(),hashlib.sha256(raw_bytes).hexdigest(),base[0] if base else None))
        return token

    def run(self,token):
        job=self.job(token);directory=self.root/token
        with self.connection() as c:base=directory/'base.xlsx' if (directory/'base.xlsx').exists() else self.base_file(c)
        try:
            stores=self.stores()
            from .workbook import month_columns
            from .model_client import save_json
            if self.portal_stars:
                from .star_model import analyse_stars
                model_counts,_,model_metrics=analyse_stars(directory/'raw.xlsx',job['month'],stores,directory)
                if not model_metrics.get('model_used'):
                    raise ReviewInputError('星级模型未实际调用，已中止，避免无模型结果被当成有效星级表。')
                if not (directory/'star-model-result.json').exists():
                    raise ReviewInputError('缺少星级模型结果文件，已中止。')
                report=build_workbook(base,directory/'raw.xlsx',directory/'history.xlsx',job['month'],stores,model_counts=model_counts)
                report.update(model_metrics)
            else:
                report=build_workbook(base,directory/'raw.xlsx',directory/'history.xlsx',job['month'],stores)
                report.update(analysis_mode='local_stars', model_used=False, model_api_calls=0)
            project_history(directory/'history.xlsx',directory/'history-updated.xlsx',stores)
            (directory/'history-updated.xlsx').replace(directory/'history.xlsx')
            staged=directory/'result-staged.xlsx'
            project_history(directory/'history.xlsx',staged,stores,job['month'])
            # Month-agnostic post-check: result target month must equal Python ground truth.
            expected,_ = read_counts(directory/'raw.xlsx', job['month'], stores)
            import openpyxl as _ox
            _wb=_ox.load_workbook(staged, data_only=True)
            _ws=_wb['星级分析']; _months=month_columns(_ws); _col=_months[job['month']]
            _by={canonical(g['name']):g for g in groups(_ws) if not g['summary']}
            for _s in stores:
                if not is_active(_s, job['month']):
                    continue
                _g=_by[canonical(_s['name'])]
                _got=[int(_ws.cell(_g['row']+i, _col).value or 0) for i in range(5)]
                if _got != expected[_s['id']]:
                    _wb.close()
                    raise ReviewInputError(f"结果表与原始星级分不一致：{_s['name']}")
            _wb.close()
            if not self.portal_stars:
                save_json(directory/'star-count-result.json', {
                    'result': {'star_counts': [{'store_id': ident, 'counts': counts} for ident, counts in sorted(expected.items())]},
                    'month': job['month'], 'input_sha256': job['input_hash'], 'stores': stores,
                    'metrics': {'analysis_mode': 'local_stars', 'model': None, 'model_used': False,
                                'platform_filter_version': report.get('platform_filter_version')}})
            staged.replace(directory/'result.xlsx')
            with self.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                c.execute("UPDATE jobs SET status='succeeded',finished=?,report=? WHERE token=?",(time.time(),json.dumps(report,ensure_ascii=False),token))
                c.execute("INSERT OR REPLACE INTO meta VALUES('latest',?)",(token,))
                c.execute("DELETE FROM meta WHERE key='template_base'")
                for s in stores:
                    if not s.get('deleted') and is_active(s,job['month']):
                        s['locked']=True;c.execute('UPDATE stores SET payload=? WHERE id=?',(json.dumps(s,ensure_ascii=False),s['id']))
                self.publish_template(c,(directory/'history.xlsx').read_bytes(),stores,'generation')
                c.execute("DELETE FROM meta WHERE key='template_base'")
        except Exception as e:
            from .llm_analysis import ModelAnalysisError
            known=isinstance(e,(ReviewInputError,ModelAnalysisError))
            if not known:LOGGER.exception('review job failed: %s',token[:8])
            with self.connection() as c:
                c.execute("UPDATE jobs SET status='failed',finished=?,report=?,error=? WHERE token=?",(time.time(),json.dumps(getattr(e,'report',{}),ensure_ascii=False),str(e) if known else '文件处理失败，请检查文件或联系管理员。',token))

    def job(self,token):
        with self.connection() as c:row=c.execute('SELECT * FROM jobs WHERE token=?',(token,)).fetchone()
        if not row:return None
        obj=dict(row);obj['report']=json.loads(obj['report']);obj['duration_seconds']=round((obj['finished'] or time.time())-obj['created'],2)
        obj['processed_at']=datetime.fromtimestamp(obj['finished'],timezone.utc).isoformat() if obj['finished'] else None
        if obj['status']=='running':
            try:obj.update(json.loads((self.root/token/'star-progress.json').read_text(encoding='utf-8')))
            except (OSError,ValueError):obj['stage']='正在本地核对原始点评并生成星级表'
        return obj

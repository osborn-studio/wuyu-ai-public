"""Loopback-only, dry-run host for the synchronized procurement module."""
from pathlib import Path
import argparse
import io
import json
import os
import sqlite3
import zipfile
from contextlib import closing

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

BASE = Path(__file__).resolve().parent


def sample_directory():
    candidates = [BASE.parent / '资料/输入样例', BASE.parent.parent / '资料/输入样例',
                  BASE.parent / '交接资料/01-采购对账/资料/输入样例']
    return next((path for path in candidates if path.is_dir()), candidates[0])


def create_app(data_dir=None):
    data_dir = Path(data_dir or BASE / 'local-data').resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    # Set these before importing the production router; never load .env or remote data.
    os.environ.update(DINGTALK_PUSH_ENABLED='false', DINGTALK_RECEIPT_SYNC_ENABLED='false',
                      DINGTALK_AI_TABLE_DRY_RUN='true', DINGTALK_AI_TABLE_CONFIG='',
                      DINGTALK_MAINTAINER_USER_IDS='',
                      PROCUREMENT_STORE_MASTER_DB=str(data_dir / 'store-master.db'),
                      PYTHONUTF8='1', PYTHONIOENCODING='utf-8', PYTHONDONTWRITEBYTECODE='1')
    from app.procurement.api import build_router
    from app.procurement.domain import BatchRepository
    repository = BatchRepository(data_dir / 'batches.db')
    storage = data_dir / 'batches'
    app = FastAPI(title='物语采购 · 本机测试')
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=['127.0.0.1', 'localhost', 'testserver'])

    @app.middleware('http')
    async def same_origin(request: Request, call_next):
        origin = request.headers.get('origin')
        if request.method not in {'GET', 'HEAD', 'OPTIONS'} and origin:
            from urllib.parse import urlparse
            if urlparse(origin).netloc != request.headers.get('host'):
                return Response('Local requests only', status_code=403)
        return await call_next(request)

    app.include_router(build_router(repository, storage))

    @app.get('/')
    @app.get('/home.html')
    @app.get('/mobile.html')
    def home():
        return FileResponse(BASE / 'public/procurement-local.html')

    @app.get('/local/status')
    def status():
        return {'mode': 'dry-run', 'status': 'ok', 'dataDirectory': str(data_dir), 'sourceDirectory': str(BASE),
                'source': 'local source edition', 'productionConnected': False}

    @app.get('/local/samples/{kind}')
    def sample(kind: str):
        pattern = {'shimei': '供应商甲送货金额*.xlsx', 'songhesheng': '供应商乙送货金额*.xlsx', 'payable': '物语*.xlsx'}.get(kind)
        path = next(sample_directory().glob(pattern), None) if pattern else None
        if path is None:
            raise HTTPException(404, '未找到样例')
        return FileResponse(path, filename=path.name)

    @app.get('/local/batches')
    def batches():
        with closing(sqlite3.connect(data_dir / 'batches.db')) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute('SELECT id, start_date, end_date, status, error_message, created_at FROM procurement_batches ORDER BY created_at DESC LIMIT 30').fetchall()
        return {'batches': [dict(row) for row in rows]}

    @app.get('/local/batches/{batch_id}/files')
    def store_files(batch_id: str):
        try:
            repository.get(batch_id)
        except KeyError as error:
            raise HTTPException(404, '未找到批次') from error
        batch_dir = storage / batch_id
        files_root = (batch_dir / 'store-files').resolve()
        output_dir = files_root
        report = batch_dir / 'dispatch-report.json'
        if report.is_file():
            try:
                output = json.loads(report.read_text(encoding='utf-8')).get('outputDirectory')
                if output:
                    output_dir = Path(output).resolve()
                    if output_dir != files_root and files_root not in output_dir.parents:
                        raise HTTPException(404, '逐店文件路径无效')
            except (OSError, ValueError, AttributeError):
                raise HTTPException(404, '逐店文件报告无效')
        paths = sorted(output_dir.glob('*.xlsx'))
        if not paths:
            raise HTTPException(404, '逐店文件尚未生成，请先审核并生成推送包')
        if report.is_file():
            paths.append(report)
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as bundle:
            for path in paths:
                bundle.write(path, path.name)
        return Response(archive.getvalue(), media_type='application/zip',
                        headers={'Content-Disposition': f'attachment; filename="{batch_id}-store-files.zip"'})

    app.mount('/static', StaticFiles(directory=BASE / 'public'), name='static')
    return app


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=18650)
    parser.add_argument('--data-dir', type=Path, default=BASE / 'local-data')
    args = parser.parse_args()
    import uvicorn
    uvicorn.run(create_app(args.data_dir), host='127.0.0.1', port=args.port)

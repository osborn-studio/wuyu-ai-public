"""Combined local procurement and review workspace. No production credentials loaded."""
import argparse
from contextlib import asynccontextmanager
import json
import os
import secrets
from pathlib import Path

from fastapi import Request
from fastapi.responses import FileResponse, RedirectResponse
from local_procurement import BASE, create_app as procurement_app


def configure_payroll_model(root):
    names = ('PAYROLL_MODEL_BASE_URL', 'PAYROLL_MODEL_API_KEY', 'PAYROLL_MODEL')
    if any(os.environ.get(name) for name in names):
        return all(os.environ.get(name) for name in names)
    saved = Path(root) / 'config/reviews_llm.json'
    if not saved.is_file():
        return False
    config = json.loads(saved.read_text(encoding='utf-8'))
    values = [config.get(key) for key in ('base_url', 'api_key', 'model')]
    if not all(isinstance(value, str) and value.strip() for value in values):
        return False
    os.environ.update(zip(names, values))
    # Reuse the gateway explicitly saved for this local workspace.
    if values[0].startswith('http://'):
        os.environ.setdefault('PAYROLL_MODEL_ALLOW_HTTP', '1')
    return True


def create_app(data_dir=None):
    root = Path(data_dir or BASE / 'local-data/wuyu').resolve()
    configure_payroll_model(root)
    payroll_storage = root / 'payroll'
    payroll_templates = root / 'templates'
    os.environ.setdefault('REVIEW_LLM_CONFIG', str(root / 'config/reviews_llm.json'))
    # Keep payroll local-only and isolated from the review/procurement stores.
    # Keep the local payroll password separate from model credentials and Git.
    if not os.environ.get('PAYROLL_ACCESS_TOKEN'):
        password_file = root / 'config/payroll-access-code.txt'
        password_file.parent.mkdir(parents=True, exist_ok=True)
        if not password_file.exists():
            with password_file.open('x', encoding='utf-8') as handle:
                handle.write(secrets.token_urlsafe(18))
            password_file.chmod(0o600)
        token = password_file.read_text(encoding='utf-8').strip()
        if not token:
            raise ValueError('本地算薪密码文件为空，请设置密码后启动。')
        os.environ['PAYROLL_ACCESS_TOKEN'] = token
    os.environ.update(
        PAYROLL_ENABLED='1',
        PAYROLL_LOCAL_ONLY='1',
        PAYROLL_STORAGE=str(payroll_storage),
        PAYROLL_TEMPLATE_DIR=str(payroll_templates),
        PAYROLL_SOFFICE=os.getenv('PAYROLL_SOFFICE', r'C:\Program Files\LibreOffice\program\soffice.exe'),
    )
    app = procurement_app(root)

    @app.middleware('http')
    async def refresh_portal_assets(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith('/static/portal/') and request.url.path.endswith(('.js', '.css')):
            response.headers['Cache-Control'] = 'no-cache'
        return response

    from app.payroll.api import build_payroll_router
    from app.reviews.api import build_reviews_router
    from app.reviews.service import ReviewService
    from app.reviews.full_analysis import AnalysisService, build_analysis_router
    app.include_router(build_reviews_router(ReviewService(root / 'reviews', BASE / 'app/reviews/assets/star-template.xlsx')))
    analysis = AnalysisService(root / 'full-analysis', star_storage=root / 'reviews')
    app.state.review_analysis = analysis
    app.include_router(build_payroll_router(payroll_storage))
    app.include_router(build_analysis_router(analysis))
    original_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        async with original_lifespan(application) as state:
            analysis.start()
            try:
                yield state
            finally:
                analysis.stop()

    app.router.lifespan_context = lifespan

    app.router.routes = [route for route in app.router.routes if getattr(route, 'path', None) not in {'/', '/home.html', '/mobile.html'}]

    @app.get('/')
    @app.get('/home.html')
    def home():
        return FileResponse(BASE / 'home_page/home.html', headers={'Cache-Control': 'no-store'})

    @app.get('/mobile.html')
    def mobile():
        return FileResponse(BASE / 'home_page/mobile.html', headers={'Cache-Control': 'no-store'})

    @app.get('/procurement')
    def procurement():
        return FileResponse(BASE / 'public/procurement-local.html')

    @app.get('/chat')
    @app.get('/chat/')
    def knowledge():
        return FileResponse(BASE / 'public/knowledge-local.html', headers={'Cache-Control': 'no-store'})

    @app.get('/reviews')
    @app.get('/reviews/analysis')
    def reviews(request: Request):
        from urllib.parse import urlencode
        params = dict(request.query_params)
        params.update(reviews='1', reviewTab=params.get('reviewTab',
                      'analysis' if request.url.path == '/reviews/analysis' else 'stars'))
        return RedirectResponse('/?'+urlencode(params))

    @app.get('/reviews/stars')
    def stars():
        return FileResponse(BASE / 'public/reviews-stars-local.html')

    @app.get('/payroll')
    def payroll():
        return FileResponse(BASE / 'public/payroll.html', headers={'Cache-Control': 'no-store'})

    @app.get('/local/reviews/sample')
    def sample():
        path = BASE.parent.parent / '点评分析/9月点评原始数据.xlsx'
        return FileResponse(path, filename=path.name)

    return app


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=18651)
    parser.add_argument('--data-dir', type=Path, default=None)
    parser.add_argument('--log-dir', type=Path, default=None)
    args = parser.parse_args()
    if args.log_dir:
        import sys
        args.log_dir.mkdir(parents=True, exist_ok=True)
        # WMI starts this server independently of the launching terminal. Keep
        # persistent logs without a shell redirection or an inherited pipe.
        sys.stdout = (args.log_dir / 'wuyu.stdout.log').open('a', encoding='utf-8', buffering=1)
        sys.stderr = (args.log_dir / 'wuyu.stderr.log').open('a', encoding='utf-8', buffering=1)
    import uvicorn
    uvicorn.run(create_app(args.data_dir), host='127.0.0.1', port=args.port)

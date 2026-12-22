"""Local star-only host. Does not import procurement, send messages, or load .env."""
import argparse
import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

BASE = Path(__file__).resolve().parent


def create_app(data_dir=None, config_path=None):
    root = Path(data_dir or BASE / 'local-data/review-stars').resolve()
    if config_path is not None:
        os.environ['REVIEW_LLM_CONFIG'] = str(Path(config_path).resolve())
    os.environ.setdefault('REVIEW_LLM_CONFIG', str(root / 'config/reviews_llm.json'))
    from app.reviews.api import build_reviews_router
    from app.reviews.service import ReviewService
    app = FastAPI(title='物语星级评价')
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=['127.0.0.1', 'localhost', 'testserver'])
    app.include_router(build_reviews_router(ReviewService(root / 'reviews', BASE / 'app/reviews/assets/star-template.xlsx')))
    app.mount('/static', StaticFiles(directory=BASE / 'public'), name='static')

    @app.get('/local/status')
    def status():
        return {'status': 'ok', 'mode': 'dry-run', 'productionConnected': False,
                'sourceDirectory': str(BASE), 'dataDirectory': str(root)}

    @app.get('/')
    @app.get('/reviews')
    def home():
        return RedirectResponse('/reviews/stars')

    @app.get('/reviews/stars')
    def stars():
        return FileResponse(BASE / 'public/reviews-stars.html', headers={'Cache-Control': 'no-cache'})

    return app


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=18653)
    parser.add_argument('--data-dir', type=Path, default=None)
    parser.add_argument('--log-dir', type=Path, default=None)
    parser.add_argument('--config-path', type=Path, default=None)
    args = parser.parse_args()
    if args.log_dir:
        import sys
        args.log_dir.mkdir(parents=True, exist_ok=True)
        sys.stdout = (args.log_dir / 'review-stars.stdout.log').open('a', encoding='utf-8', buffering=1)
        sys.stderr = (args.log_dir / 'review-stars.stderr.log').open('a', encoding='utf-8', buffering=1)
    import uvicorn
    uvicorn.run(create_app(args.data_dir, args.config_path), host='127.0.0.1', port=args.port)

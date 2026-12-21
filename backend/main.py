"""BeanMind 5.0 单机 FastAPI 主入口（零 AI、单一 Beancount 写协调器、SQLite v5 投影）。"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from backend.api.v5 import create_app
from backend.config.logging_config import setup_logging
from backend.config.settings import Settings, load_settings
from backend.ledger.coordinator import LedgerTransactionCoordinator
from backend.persistence.database import open_database
from backend.persistence.projection import Projection
from backend.services.v5_currencies import sync_safe_monthly_rates
from backend.services.v5_recurring import scan_due_rules

logger = logging.getLogger(__name__)
FRONTEND_DIST_DIR = Path(__file__).parent.parent / "frontend" / "dist"


def build_app(cfg: Settings | None = None) -> FastAPI:
    """按显式或环境变量配置装配 BeanMind 5.0 完整单机应用（含 CORS、可选调度与 SPA 静态壳）。"""
    settings = cfg or load_settings()
    settings.ensure_directories()
    setup_logging(log_level=settings.LOG_LEVEL, log_dir=settings.LOG_DIR)

    engine = open_database(settings.DATABASE_FILE)
    projection = Projection(settings.ledger_root, engine)
    v5_app = create_app(
        settings.ledger_root,
        projection,
        recurring_enabled=settings.SCHEDULER_ENABLED,
    )

    v5_app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Projection-State"],
    )

    original_lifespan = v5_app.router.lifespan_context

    @asynccontextmanager
    async def production_lifespan(target: FastAPI):
        scheduler = None
        async with original_lifespan(target):
            if settings.SCHEDULER_ENABLED:
                try:
                    from apscheduler.schedulers.background import BackgroundScheduler
                    from apscheduler.triggers.cron import CronTrigger
                except ModuleNotFoundError:
                    logger.warning("未安装 apscheduler，跳过后台定时调度")
                else:
                    writer = LedgerTransactionCoordinator(projection)
                    scheduler = BackgroundScheduler(timezone=settings.SCHEDULER_TIMEZONE)
                    scheduler.add_job(
                        lambda: scan_due_rules(writer),
                        CronTrigger(
                            hour=settings.SCHEDULER_HOUR,
                            minute=settings.SCHEDULER_MINUTE,
                            timezone=settings.SCHEDULER_TIMEZONE,
                        ),
                        id="v5_recurring_daily",
                        replace_existing=True,
                    )
                    scheduler.add_job(
                        lambda: sync_safe_monthly_rates(
                            writer, uuid4(), year_month=date.today().strftime("%Y-%m")
                        ),
                        CronTrigger(
                            day=1,
                            hour=settings.SCHEDULER_HOUR,
                            minute=settings.SCHEDULER_MINUTE,
                            timezone=settings.SCHEDULER_TIMEZONE,
                        ),
                        id="v5_safe_fx_monthly",
                        replace_existing=True,
                    )
                    scheduler.start()
            try:
                yield
            finally:
                if scheduler is not None:
                    scheduler.shutdown(wait=False)

    v5_app.router.lifespan_context = production_lifespan

    if FRONTEND_DIST_DIR.exists():
        assets_dir = FRONTEND_DIST_DIR / "assets"
        if assets_dir.exists():
            v5_app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @v5_app.get("/{path:path}")
        def serve_spa(request: Request, path: str):
            if path.startswith("api/"):
                return JSONResponse(status_code=404, content={"detail": "Not Found"})
            file_path = FRONTEND_DIST_DIR / path
            if file_path.is_file():
                return FileResponse(file_path)
            index_path = FRONTEND_DIST_DIR / "index.html"
            if index_path.is_file():
                return FileResponse(index_path)
            return JSONResponse(status_code=404, content={"detail": "Frontend not built"})

    return v5_app


app = build_app()


if __name__ == "__main__":
    import uvicorn

    cfg = load_settings()
    uvicorn.run("backend.main:app", host=cfg.API_HOST, port=cfg.API_PORT, reload=cfg.DEBUG)

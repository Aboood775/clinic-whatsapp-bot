"""FastAPI application factory.  Run:  uvicorn app.main:app --reload"""
from __future__ import annotations

import logging
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from sqlalchemy import text

from app.config import get_clinic, get_settings
from app.core.logging import setup_logging
from app.db.seed import ensure_admin, sync_doctors
from app.db.session import create_all, get_engine, init_engine, session_scope

log = logging.getLogger(__name__)


def _bootstrap() -> None:
    settings = get_settings()
    if settings.database_url.startswith("sqlite") or settings.app_env != "prod":
        create_all()  # prod/Postgres uses `alembic upgrade head`
    with session_scope() as s:
        sync_doctors(s, get_clinic())  # adds doctors missing from DB; never overwrites edits
        ensure_admin(s, settings)


def _index_kb_async() -> None:
    def run() -> None:
        try:
            from app.rag.retriever import get_kb

            get_kb().build()
        except Exception:
            log.exception("knowledge base indexing failed")

    threading.Thread(target=run, daemon=True, name="kb-index").start()


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    _bootstrap()
    _index_kb_async()
    scheduler = None
    if settings.scheduler_enabled:
        from app.scheduler.jobs import start_scheduler

        scheduler = start_scheduler()
    log.info("clinic bot started", extra={"event": "startup"})
    yield
    if scheduler:
        scheduler.shutdown(wait=False)


def create_app() -> FastAPI:
    settings = get_settings()
    setup_logging(settings.log_level)
    init_engine(settings.database_url)
    app = FastAPI(title="Clinic WhatsApp Bot", version="1.0.0", lifespan=lifespan,
                  docs_url=None if settings.app_env == "prod" else "/docs", redoc_url=None)

    from app.channels.webhooks import router as webhooks_router
    from app.admin.routes import mount_admin

    app.include_router(webhooks_router)
    mount_admin(app)

    @app.get("/health", tags=["ops"])
    def health() -> dict:
        with get_engine().connect() as c:
            c.execute(text("SELECT 1"))
        return {"status": "ok"}

    @app.get("/", include_in_schema=False)
    def root():
        return RedirectResponse("/admin")

    return app


app = create_app()

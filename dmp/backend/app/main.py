from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from .api.routes import router
from .connectors.sources import mysql as _mysql  # noqa: F401  (registers the MySQL source)
from .core.config import get_settings
from .core.errors import AppError
from .core.logging import configure_logging
from .core.security import redact
from .db.session import init_db
from .services.jobs import manager

log = logging.getLogger("app")


def _err(status: int, code: str, message: str, details: dict | None = None) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message, "details": details or {}}})


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = get_settings()
    configure_logging(s.log_level, s.log_json)
    init_db()
    if len(s.app_secret) < 16:
        log.warning("DM_APP_SECRET is not set or too short: saving credentials will be refused until it is configured")
    n = manager.recover_orphans()
    if n:
        log.warning("marked interrupted transfers as failed", extra={"count": n})
    yield


def create_app() -> FastAPI:
    s = get_settings()
    app = FastAPI(title="Data Migration Platform", version="1.0.0", lifespan=lifespan)
    app.add_middleware(CORSMiddleware, allow_origins=s.cors_origin_list, allow_credentials=False,
                       allow_methods=["GET", "POST", "DELETE", "OPTIONS"], allow_headers=["Content-Type"])

    @app.exception_handler(AppError)
    async def app_error(_: Request, exc: AppError):
        return _err(exc.status_code, exc.code, redact(exc.message), exc.details)

    @app.exception_handler(RequestValidationError)
    async def validation(_: Request, exc: RequestValidationError):
        fields = [{"field": ".".join(str(p) for p in e["loc"][1:]), "message": e["msg"]} for e in exc.errors()]
        return _err(422, "validation_error", "Invalid request: " + "; ".join(f"{f['field']}: {f['message']}" for f in fields[:5]),
                    {"fields": fields})

    @app.exception_handler(StarletteHTTPException)
    async def http_exc(_: Request, exc: StarletteHTTPException):
        return _err(exc.status_code, "http_error", str(exc.detail))

    @app.exception_handler(Exception)
    async def unhandled(_: Request, exc: Exception):
        log.exception("unhandled error")
        return _err(500, "internal_error", "Unexpected server error. See server logs for details.")

    app.include_router(router)
    return app


app = create_app()

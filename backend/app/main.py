"""FastAPI application entrypoint."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.base import BaseHTTPMiddleware

from app import __version__
from app.api.v1.router import api_router
from app.config import get_settings
from app.core.logging import get_logger, setup_logging
from app.database import Base, engine

setup_logging()
logger = get_logger("zpi.api")


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):  # type: ignore[no-untyped-def]
        response: Response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        return response


class SimpleRateLimitMiddleware(BaseHTTPMiddleware):
    """In-memory rate limiter (per-process). Redis-backed limiting can replace this later."""

    def __init__(self, app, limit: int = 120) -> None:  # type: ignore[no-untyped-def]
        super().__init__(app)
        self.limit = limit
        self._hits: dict[str, list[float]] = {}

    async def dispatch(self, request: Request, call_next):  # type: ignore[no-untyped-def]
        import time

        if request.url.path.endswith(("/health/live", "/health/ready")):
            return await call_next(request)
        client = request.client.host if request.client else "unknown"
        now = time.time()
        window = self._hits.setdefault(client, [])
        self._hits[client] = [t for t in window if now - t < 60]
        if len(self._hits[client]) >= self.limit:
            return Response("Rate limit exceeded", status_code=429)
        self._hits[client].append(now)
        return await call_next(request)


@asynccontextmanager
async def lifespan(app: FastAPI):  # type: ignore[no-untyped-def]
    settings = get_settings()
    settings.storage_root.mkdir(parents=True, exist_ok=True)
    # Auto-create tables for local/dev; production uses Alembic
    if not settings.is_production:
        Base.metadata.create_all(bind=engine)
        logger.info("Ensured database schema (create_all)")
    logger.info("ZPI API v%s starting (env=%s)", __version__, settings.app_env)
    yield
    logger.info("ZPI API shutting down")


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version=__version__,
        lifespan=lifespan,
        docs_url="/api/docs" if not settings.is_production else None,
        redoc_url="/api/redoc" if not settings.is_production else None,
        openapi_url="/api/openapi.json" if not settings.is_production else None,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(SimpleRateLimitMiddleware, limit=settings.rate_limit_per_minute)
    app.include_router(api_router, prefix=settings.api_prefix)
    return app


app = create_app()

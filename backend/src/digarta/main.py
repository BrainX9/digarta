"""FastAPI application factory. Run with ``uvicorn digarta.main:create_app --factory``."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from digarta import __version__
from digarta.api import health
from digarta.api.v1 import auth as auth_api
from digarta.core.config import Settings, get_settings
from digarta.core.db import create_engine, create_session_factory
from digarta.core.logging import RequestLoggingMiddleware, configure_logging


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_engine(settings)
        app.state.engine = engine
        app.state.session_factory = create_session_factory(engine)
        try:
            yield
        finally:
            await engine.dispose()

    docs = settings.enable_api_docs
    app = FastAPI(
        title="DIGARTA",
        version=__version__,
        lifespan=lifespan,
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
    )
    app.state.settings = settings
    app.add_middleware(RequestLoggingMiddleware)
    app.include_router(health.router)
    app.include_router(auth_api.router)
    return app

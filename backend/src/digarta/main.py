"""FastAPI application factory. Run with ``uvicorn digarta.main:create_app --factory``."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from digarta import __version__
from digarta.api import errors, health
from digarta.api.v1 import ai as ai_api
from digarta.api.v1 import api_keys as api_keys_api
from digarta.api.v1 import auth as auth_api
from digarta.api.v1 import automations as automations_api
from digarta.api.v1 import chat as chat_api
from digarta.api.v1 import documents as documents_api
from digarta.api.v1 import invoices as invoices_api
from digarta.api.v1 import meta as meta_api
from digarta.api.v1 import paperless as paperless_api
from digarta.api.v1 import revisions as revisions_api
from digarta.api.v1 import rules as rules_api
from digarta.api.v1 import tasks as tasks_api
from digarta.core.config import Settings, get_settings
from digarta.core.db import create_engine, create_session_factory
from digarta.core.logging import RequestLoggingMiddleware, configure_logging
from digarta.core.security_headers import SecurityHeadersMiddleware
from digarta.web.static import mount_frontend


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
    errors.install(app)  # 422 answers never echo submitted values (0.8.0)
    app.add_middleware(RequestLoggingMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    app.include_router(health.router)
    app.include_router(auth_api.router)
    app.include_router(api_keys_api.router)
    app.include_router(documents_api.router)
    app.include_router(revisions_api.router)
    app.include_router(chat_api.router)
    app.include_router(meta_api.router)
    app.include_router(paperless_api.router)
    app.include_router(paperless_api.admin_router)
    app.include_router(invoices_api.admin_router)
    app.include_router(invoices_api.view_router)
    app.include_router(invoices_api.router)
    app.include_router(invoices_api.bulk_router)
    app.include_router(tasks_api.router)
    app.include_router(automations_api.router)
    app.include_router(automations_api.admin_router)
    app.include_router(rules_api.router)
    app.include_router(tasks_api.settings_router)
    app.include_router(ai_api.router)
    app.include_router(ai_api.admin_router)
    app.include_router(ai_api.settings_router)
    # Last: the frontend's catch-all route must not shadow API routes.
    mount_frontend(app, settings.static_dir)
    return app

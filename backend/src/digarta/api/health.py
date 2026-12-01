"""Liveness and readiness endpoints."""

from typing import Annotated, Literal

import structlog
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncEngine

from digarta.core.config import Settings
from digarta.core.db import ping

router = APIRouter(tags=["health"])
log = structlog.get_logger(__name__)


class HealthStatus(BaseModel):
    status: Literal["ok", "unavailable"]


def get_engine(request: Request) -> AsyncEngine:
    engine: AsyncEngine = request.app.state.engine
    return engine


def get_app_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


@router.get("/healthz", response_model=HealthStatus)
async def healthz() -> HealthStatus:
    """Liveness: the process is running. No dependencies are checked."""
    return HealthStatus(status="ok")


@router.get(
    "/readyz",
    response_model=HealthStatus,
    responses={503: {"model": HealthStatus}},
)
async def readyz(
    engine: Annotated[AsyncEngine, Depends(get_engine)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> HealthStatus | JSONResponse:
    """Readiness: the database is reachable."""
    try:
        await ping(engine, settings.readiness_timeout_seconds)
    except Exception as exc:  # any failure means "not ready"; details only in the log
        await log.awarning("readiness check failed", error_type=type(exc).__name__)
        return JSONResponse(status_code=503, content={"status": "unavailable"})
    return HealthStatus(status="ok")

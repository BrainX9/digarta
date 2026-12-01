"""Shared FastAPI dependencies."""

from datetime import UTC, datetime

from fastapi import Request

from digarta.core.config import Settings


def get_app_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_now() -> datetime:
    """Current time; overridden in tests to simulate timeouts."""
    return datetime.now(UTC)

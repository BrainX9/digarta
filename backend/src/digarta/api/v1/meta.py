"""Public instance metadata for the web frontend (FR-55)."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from digarta import __version__, updates
from digarta.auth.dependencies import AdminPrincipal, Now
from digarta.core.config import Settings
from digarta.core.deps import get_app_settings
from digarta.outbound.client import OutboundClient

router = APIRouter(prefix="/api/v1", tags=["meta"])


class InstanceMeta(BaseModel):
    version: str
    source_url: str
    upload_max_bytes: int


@router.get("/meta", response_model=InstanceMeta)
async def meta(settings: Annotated[Settings, Depends(get_app_settings)]) -> InstanceMeta:
    """Version, source code link (AGPL-3.0 §13) and upload limit. No authentication."""
    return InstanceMeta(
        version=__version__,
        source_url=settings.source_url,
        upload_max_bytes=settings.upload_max_mb * 1024 * 1024,
    )


class UpdateStatus(BaseModel):
    enabled: bool = Field(description="False when DIGARTA_UPDATE_CHECK=false")
    current: str
    latest: str | None = Field(description="Latest stable release, if it could be read")
    update_available: bool
    release_url: str | None = Field(description="Release notes of the newer version")
    checked_at: datetime | None


def get_update_client(settings: Annotated[Settings, Depends(get_app_settings)]) -> OutboundClient:
    """Overridden in tests with a client on a fake network."""
    return OutboundClient(
        allowlist=settings.outbound_allowlist, timeout_seconds=updates.TIMEOUT_SECONDS
    )


@router.get("/admin/update", response_model=UpdateStatus, tags=["admin"])
async def update_status(
    _: AdminPrincipal,
    now: Now,
    settings: Annotated[Settings, Depends(get_app_settings)],
    client: Annotated[OutboundClient, Depends(get_update_client)],
) -> UpdateStatus:
    """Is a newer stable release available? Checked at most once a day; never installs."""
    if not settings.update_check:
        return UpdateStatus(
            enabled=False,
            current=__version__,
            latest=None,
            update_available=False,
            release_url=None,
            checked_at=None,
        )
    info = await updates.check(client, now=now)
    return UpdateStatus(
        enabled=True,
        current=info.current,
        latest=info.latest,
        update_available=info.update_available,
        release_url=info.release_url,
        checked_at=info.checked_at,
    )

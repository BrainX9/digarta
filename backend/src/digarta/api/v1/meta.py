"""Public instance metadata for the web frontend (FR-55)."""

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from digarta import __version__
from digarta.core.config import Settings
from digarta.core.deps import get_app_settings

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

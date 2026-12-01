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


@router.get("/meta", response_model=InstanceMeta)
async def meta(settings: Annotated[Settings, Depends(get_app_settings)]) -> InstanceMeta:
    """Version and source code link of this instance (AGPL-3.0 §13). No authentication."""
    return InstanceMeta(version=__version__, source_url=settings.source_url)

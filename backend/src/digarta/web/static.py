"""Serve the built frontend: hashed assets with long caching, everything else falls back to
``index.html`` so client-side routes work on reload. API paths never fall back."""

from pathlib import Path
from typing import Final

from fastapi import FastAPI, HTTPException, status
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.responses import Response
from starlette.types import Scope

# Vite puts content-hashed files into assets/; their names change with every build.
IMMUTABLE: Final = "public, max-age=31536000, immutable"
REVALIDATE: Final = "no-cache"
# Paths owned by the backend; unknown paths below them are a real 404, not the SPA.
BACKEND_PREFIXES: Final = ("api/", "healthz", "readyz", "docs", "redoc", "openapi.json")


class ImmutableStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope: Scope) -> Response:
        # Missing files raise HTTPException(404) in StaticFiles, so this is a 200 or 304.
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = IMMUTABLE
        return response


def mount_frontend(app: FastAPI, static_dir: Path) -> bool:
    """Register the frontend routes if ``static_dir`` holds a build. Returns whether it did."""
    root = static_dir.resolve()
    index = root / "index.html"
    if not index.is_file():
        return False

    assets = root / "assets"
    if assets.is_dir():
        app.mount("/assets", ImmutableStaticFiles(directory=assets), name="assets")

    @app.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    async def frontend(path: str) -> FileResponse:
        if path == "api" or path.startswith(BACKEND_PREFIXES):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
        candidate = (root / path).resolve()
        # Top-level files such as favicon.svg; never anything outside the build directory.
        if path and candidate.parent == root and candidate.is_file():
            return FileResponse(candidate, headers={"Cache-Control": REVALIDATE})
        return FileResponse(index, headers={"Cache-Control": REVALIDATE})

    return True

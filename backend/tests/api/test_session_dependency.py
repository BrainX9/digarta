from typing import Annotated

from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.core.config import Settings
from digarta.core.db import get_session
from digarta.main import create_app


def test_get_session_yields_session_per_request(settings: Settings) -> None:
    app = create_app(settings)
    seen: list[AsyncSession] = []

    @app.get("/session-probe")
    async def probe(session: Annotated[AsyncSession, Depends(get_session)]) -> dict[str, bool]:
        seen.append(session)
        return {"ok": isinstance(session, AsyncSession)}

    with TestClient(app) as client:
        assert client.get("/session-probe").json() == {"ok": True}
        client.get("/session-probe")
    assert len(seen) == 2
    assert seen[0] is not seen[1]

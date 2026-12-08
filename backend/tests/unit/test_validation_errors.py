"""422 answers never echo submitted values (0.8.0)."""

from typing import Annotated

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field, SecretStr

from digarta.api import errors


class Body(BaseModel):
    secret: Annotated[SecretStr, Field(max_length=8)]
    count: Annotated[int, Field(ge=1)]


def _app() -> FastAPI:
    app = FastAPI()
    errors.install(app)

    @app.post("/x")
    def accept(body: Body) -> None:
        return None

    return app


def test_rejected_values_are_not_returned() -> None:
    with TestClient(_app()) as client:
        response = client.post("/x", json={"secret": "geheim-geheim", "count": -5})
    assert response.status_code == 422
    assert "geheim" not in response.text
    assert "-5" not in response.text
    detail = response.json()["detail"]
    assert {e["loc"][-1] for e in detail} == {"secret", "count"}
    assert all("input" not in e for e in detail)
    assert {e["type"] for e in detail} == {"too_long", "greater_than_equal"}
    assert [e["ctx"] for e in detail if e["loc"][-1] == "count"] == [{"ge": 1}]


def test_malformed_json_is_still_a_422() -> None:
    with TestClient(_app()) as client:
        response = client.post("/x", content=b"{nope", headers={"content-type": "application/json"})
    assert response.status_code == 422
    assert "nope" not in response.text

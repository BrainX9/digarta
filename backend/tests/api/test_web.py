"""Frontend serving, security headers and instance metadata."""

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from digarta import __version__, cli
from digarta.core.config import Settings
from digarta.core.security_headers import API_DOCS_CONTENT_SECURITY_POLICY, CONTENT_SECURITY_POLICY
from digarta.main import create_app

INDEX_HTML = '<!doctype html><div id="root"></div><script type="module" src="/assets/app-1a2b.js">'


@pytest.fixture
def build(tmp_path: Path) -> Path:
    """A minimal synthetic frontend build."""
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text(INDEX_HTML)
    (tmp_path / "favicon.svg").write_text("<svg/>")
    (tmp_path / "assets" / "app-1a2b.js").write_text("console.log('app')")
    return tmp_path


@pytest.fixture
def client(settings: Settings, build: Path) -> Iterator[TestClient]:
    app = create_app(settings.model_copy(update={"static_dir": build}))
    with TestClient(app) as test_client:
        yield test_client


def test_index_is_served_without_caching(client: TestClient) -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert response.text == INDEX_HTML
    assert response.headers["cache-control"] == "no-cache"


@pytest.mark.parametrize("path", ["/login", "/documents/123", "/deep/nested/route"])
def test_client_routes_fall_back_to_index(client: TestClient, path: str) -> None:
    response = client.get(path)
    assert response.status_code == 200
    assert response.text == INDEX_HTML


def test_head_requests_are_answered(client: TestClient) -> None:
    for path in ("/", "/login", "/assets/app-1a2b.js"):
        response = client.head(path)
        assert response.status_code == 200, path
        assert response.text == ""


def test_hashed_assets_are_cached_immutably(client: TestClient) -> None:
    response = client.get("/assets/app-1a2b.js")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"


def test_revalidated_asset_keeps_cache_header(client: TestClient) -> None:
    etag = client.get("/assets/app-1a2b.js").headers["etag"]
    response = client.get("/assets/app-1a2b.js", headers={"If-None-Match": etag})
    assert response.status_code == 304
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"


def test_build_without_assets_directory(settings: Settings, tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text(INDEX_HTML)
    with TestClient(create_app(settings.model_copy(update={"static_dir": tmp_path}))) as c:
        assert c.get("/").text == INDEX_HTML
        assert c.get("/assets/app.js").text == INDEX_HTML  # no assets mount: SPA fallback


def test_missing_asset_is_404_not_index(client: TestClient) -> None:
    response = client.get("/assets/missing.js")
    assert response.status_code == 404
    assert "cache-control" not in response.headers


def test_top_level_file_is_served(client: TestClient) -> None:
    response = client.get("/favicon.svg")
    assert response.status_code == 200
    assert response.text == "<svg/>"


@pytest.mark.parametrize("path", ["/api", "/api/v1/unknown", "/docs", "/openapi.json"])
def test_backend_paths_never_fall_back(client: TestClient, path: str) -> None:
    # API docs are disabled in these settings, so the paths are unknown and must stay 404.
    response = client.get(path)
    assert response.status_code == 404
    assert response.text != INDEX_HTML


@pytest.mark.parametrize("path", ["/..%2f..%2fetc%2fpasswd", "/assets/..%2f..%2fsecret.txt"])
def test_path_traversal_is_contained(client: TestClient, build: Path, path: str) -> None:
    (build.parent / "secret.txt").write_text("secret")
    response = client.get(path)
    assert "secret" not in response.text


def test_without_build_no_frontend_routes(settings: Settings, tmp_path: Path) -> None:
    app = create_app(settings.model_copy(update={"static_dir": tmp_path / "missing"}))
    with TestClient(app) as test_client:
        assert test_client.get("/").status_code == 404
        assert test_client.get("/login").status_code == 404


def test_security_headers_on_every_response(client: TestClient) -> None:
    for path in ("/", "/healthz", "/api/v1/meta", "/api/v1/unknown"):
        headers = client.get(path).headers
        assert headers["content-security-policy"] == CONTENT_SECURITY_POLICY
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["referrer-policy"] == "no-referrer"
        assert headers["x-frame-options"] == "DENY"
        assert headers["cross-origin-opener-policy"] == "same-origin"
        assert "camera=()" in headers["permissions-policy"]


def test_strict_csp_forbids_inline_and_foreign_sources() -> None:
    assert "'unsafe-inline'" not in CONTENT_SECURITY_POLICY
    assert "'unsafe-eval'" not in CONTENT_SECURITY_POLICY
    assert "frame-ancestors 'none'" in CONTENT_SECURITY_POLICY
    assert "http" not in CONTENT_SECURITY_POLICY


def test_api_docs_get_their_own_csp(settings: Settings) -> None:
    app = create_app(settings.model_copy(update={"enable_api_docs": True}))
    with TestClient(app) as test_client:
        response = test_client.get("/docs")
        assert response.status_code == 200
        assert response.headers["content-security-policy"] == API_DOCS_CONTENT_SECURITY_POLICY
        assert test_client.get("/healthz").headers["content-security-policy"] == (
            CONTENT_SECURITY_POLICY
        )


def test_meta_returns_version_and_source(client: TestClient) -> None:
    response = client.get("/api/v1/meta")
    assert response.status_code == 200
    assert response.json() == {
        "version": __version__,
        "source_url": "https://github.com/BrainX9/digarta",
        "upload_max_bytes": 100 * 1024 * 1024,
    }


def test_meta_source_url_is_configurable(settings: Settings) -> None:
    custom = settings.model_copy(update={"source_url": "https://example.org/fork"})
    with TestClient(create_app(custom)) as test_client:
        assert test_client.get("/api/v1/meta").json()["source_url"] == "https://example.org/fork"


def test_source_url_must_be_http(settings: Settings) -> None:
    with pytest.raises(ValueError, match="source_url"):
        Settings(database_url=settings.database_url, source_url="javascript:alert(1)")


def test_openapi_command_is_deterministic(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["openapi"]) == 0
    first = capsys.readouterr().out
    assert cli.main(["openapi"]) == 0
    assert capsys.readouterr().out == first
    schema = json.loads(first)
    assert schema["info"]["version"] == __version__
    assert "/api/v1/meta" in schema["paths"]
    assert "/api/v1/auth/login" in schema["paths"]
    assert all(not path.startswith("/{") for path in schema["paths"])  # no SPA catch-all

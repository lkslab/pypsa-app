"""Serving the built frontend, and explaining its absence.

A source checkout that never ran `npm run build` has no `index.html` under
`static/app`. The app must say so instead of serving an unexplained JSON
banner, and must pick up a build that appears mid-run without a restart.
"""

import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend import spa
from pypsa_app.backend.main import create_app

BUILD_COMMAND = "npm run build"


@pytest.fixture
def spa_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A local-mode app whose SPA directory is an (initially empty) tmp dir.

    Patched before create_app, because the /assets mount captures SPA_DIR at
    app-build time.
    """
    spa_dir = tmp_path / "app"
    monkeypatch.setattr(spa, "SPA_DIR", spa_dir)
    monkeypatch.setattr(spa, "SPA_INDEX", spa_dir / "index.html")

    monkeypatch.setattr(settings_module.settings, "mode", "local")
    monkeypatch.setattr(settings_module.settings, "data_dir", str(tmp_path / "data"))
    monkeypatch.setattr(
        settings_module.settings, "database_url", f"sqlite:///{tmp_path}/test.db"
    )
    with TestClient(create_app()) as client:
        yield client, spa_dir


def test_missing_build_explains_itself(spa_client) -> None:
    """Without a build, / and client routes serve a 503 HTML page naming the fix."""
    client, _ = spa_client

    for path in ("/", "/projects"):
        response = client.get(path)
        assert response.status_code == 503, path
        assert response.headers["content-type"].startswith("text/html"), path
        assert BUILD_COMMAND in response.text, path

    # Service and API routes are unaffected by the missing build.
    assert client.get("/docs").status_code == 200
    assert client.get("/health").headers["content-type"].startswith("application/json")
    version = client.get("/api/v1/version/")
    assert version.status_code == 200
    assert "version" in version.json()


def test_missing_build_warns_at_startup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Startup logs a WARNING naming the build command when the build is absent."""
    spa_dir = tmp_path / "app"
    monkeypatch.setattr(spa, "SPA_DIR", spa_dir)
    monkeypatch.setattr(spa, "SPA_INDEX", spa_dir / "index.html")

    monkeypatch.setattr(settings_module.settings, "mode", "local")
    monkeypatch.setattr(settings_module.settings, "data_dir", str(tmp_path / "data"))
    monkeypatch.setattr(
        settings_module.settings, "database_url", f"sqlite:///{tmp_path}/test.db"
    )

    with (
        caplog.at_level(logging.WARNING, logger="pypsa_app.backend.boot"),
        TestClient(create_app()),
    ):
        pass

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert any(BUILD_COMMAND in r.getMessage() for r in warnings)


def test_build_appearing_mid_run_is_served(spa_client) -> None:
    """A build dropped in while the server runs is served without a restart."""
    client, spa_dir = spa_client
    assert client.get("/").status_code == 503

    (spa_dir / "assets").mkdir(parents=True)
    (spa_dir / "index.html").write_text("<html><body>app</body></html>")
    (spa_dir / "assets" / "index-test.js").write_text("console.log('app')")

    for path in ("/", "/assets/index-test.js", "/projects"):
        assert client.get(path).status_code == 200, path


@pytest.mark.parametrize(
    "path", ["/api/anything-unrouted", "/healthz", "/redoc-x", "/openapi.json.bak"]
)
def test_excluded_prefixes_answer_404_not_found(spa_client, path: str) -> None:
    client, _ = spa_client

    response = client.get(path)

    assert response.status_code == 404
    assert response.text == "Not found"

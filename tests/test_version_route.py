"""The /version bootstrap payload.

The frontend branches its whole bootstrap on this single response, so the
thing worth guarding here is that the basemap style URLs it needs for the
map lens ride along with sane defaults.
"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.version import router as version_router
from pypsa_app.backend.settings import Settings, settings


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((version_router, "/version"))


def test_version_carries_default_basemap_style_urls(app: FastAPI) -> None:
    client = TestClient(app)
    response = client.get("/version/")
    assert response.status_code == 200
    body = response.json()
    assert body["map_style_url"] == "https://tiles.openfreemap.org/styles/positron"
    assert body["map_style_url_dark"] == "https://tiles.openfreemap.org/styles/dark"


def test_map_style_url_is_not_server_only() -> None:
    """Both fields must be settable in local mode, not just server mode."""
    s = Settings(mode="local", map_style_url="https://x")
    assert s.map_style_url == "https://x"


def test_sharing_is_both_false_in_local_mode(app: FastAPI) -> None:
    """Local mode is single-user, so neither sharing capability means anything."""
    client = TestClient(app)

    body = client.get("/version/").json()

    assert body["sharing"] == {"instance_visible": False, "member_lookup": False}


def test_sharing_mirrors_the_settings_in_server_mode(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "mode", "server")
    monkeypatch.setattr(settings, "sharing_instance_visible_enabled", False)
    monkeypatch.setattr(settings, "sharing_member_lookup_enabled", True)
    client = TestClient(app)

    body = client.get("/version/").json()

    assert body["sharing"] == {"instance_visible": False, "member_lookup": True}

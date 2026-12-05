"""The /version bootstrap payload.

The frontend branches its whole bootstrap on this single response, so the
thing worth guarding here is that the basemap style URLs it needs for the
map lens ride along with sane defaults.
"""

import uuid

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.routes.version import router as version_router
from pypsa_app.backend.models import User, UserRole, UserStatus
from pypsa_app.backend.settings import Settings
from tests.support.settings import settings_override


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((version_router, "/version"),)


def test_version_carries_default_basemap_style_urls(app: FastAPI) -> None:
    client = TestClient(app)
    response = client.get("/version/")
    assert response.status_code == 200
    body = response.json()
    assert body["map_style_url"] == "https://tiles.openfreemap.org/styles/positron"
    assert body["map_style_url_dark"] == "https://tiles.openfreemap.org/styles/dark"


def test_version_carries_the_billing_currency(app: FastAPI) -> None:
    body = TestClient(app).get("/version/").json()
    assert body["currency"] == "EUR"


def test_map_style_url_is_not_server_only() -> None:
    """Both fields must be settable in local mode, not just server mode."""
    s = Settings(mode="local", map_style_url="https://x")
    assert s.map_style_url == "https://x"


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_sharing_is_both_false_in_local_mode(app: FastAPI) -> None:
    """Local mode is single-user, so neither sharing capability means anything."""
    client = TestClient(app)

    body = client.get("/version/").json()

    assert body["sharing"] == {"instance_visible": False, "member_lookup": False}


def test_sharing_mirrors_the_settings_in_server_mode(app: FastAPI) -> None:
    settings_override(
        mode="server",
        sharing_instance_visible_enabled=False,
        sharing_member_lookup_enabled=True,
    )
    client = TestClient(app)

    body = client.get("/version/").json()

    assert body["sharing"] == {"instance_visible": False, "member_lookup": True}


def _as_user(app: FastAPI, db: Session, role: UserRole) -> None:
    user = User(
        username=f"u-{uuid.uuid4().hex[:8]}", role=role, status=UserStatus.ACTIVE
    )
    db.add(user)
    db.commit()
    app.dependency_overrides[get_current_user_optional] = lambda: user


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_local_mode_capabilities(app: FastAPI, db: Session) -> None:
    settings_override(mode="local")
    _as_user(app, db, UserRole.ADMIN)

    body = TestClient(app).get("/version/").json()

    assert body["local_files"] is True
    assert body["feedback_inbox"] is False
    assert body["model_management"] == "settings_dialog"


def test_server_mode_anonymous_capabilities(app: FastAPI) -> None:
    settings_override(mode="server")
    app.dependency_overrides[get_current_user_optional] = lambda: None

    body = TestClient(app).get("/version/").json()

    assert body["local_files"] is False
    assert body["feedback_inbox"] is True
    assert body["model_management"] is None


def test_server_mode_member_cannot_manage_models(app: FastAPI, db: Session) -> None:
    settings_override(mode="server")
    _as_user(app, db, UserRole.MEMBER)

    body = TestClient(app).get("/version/").json()

    assert body["model_management"] is None


def test_server_mode_admin_manages_models_on_the_admin_page(
    app: FastAPI, db: Session
) -> None:
    settings_override(mode="server")
    _as_user(app, db, UserRole.ADMIN)

    body = TestClient(app).get("/version/").json()

    assert body["model_management"] == "admin_page"


def test_instance_settings_follows_the_admin_surface(app: FastAPI, db: Session) -> None:
    settings_override(mode="server")
    _as_user(app, db, UserRole.ADMIN)
    assert TestClient(app).get("/version/").json()["instance_settings"] == "admin_page"

    _as_user(app, db, UserRole.MEMBER)
    assert TestClient(app).get("/version/").json()["instance_settings"] is None

    app.dependency_overrides[get_current_user_optional] = lambda: None
    assert TestClient(app).get("/version/").json()["instance_settings"] is None


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_instance_settings_is_the_dialog_in_local_mode(
    app: FastAPI, db: Session
) -> None:
    settings_override(mode="local")
    _as_user(app, db, UserRole.ADMIN)

    body = TestClient(app).get("/version/").json()

    assert body["instance_settings"] == "settings_dialog"

"""Read-only serving of a bundle's figure.json, ahead of phase 3's write path.

The bundle layout lives under the app-owned tree at
`.pypsa-app/figures/<id>/figure.json`. This route only reads what phase 3's
write path will later place there, so these tests hand-place the file
directly rather than going through any upload.
"""

import logging
import uuid
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.models import Project, ProjectRole, User
from pypsa_app.backend.services.projects.workdir import (
    PROJECT_FIGURES_DIR,
    ensure_app_dir,
    project_figure_dir,
    project_figure_json_path,
)
from pypsa_app.backend.utils.validation import InvalidPathError
from tests.helpers.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    authenticate_as,
)

VALID_ID = "0123456789abcdef0123456789abcdef"
FIGURE_JSON = b'{"version": 1, "option": {}, "datasets": {}}'
META_JSON = (
    b'{"title": "t", "networks": "custom", '
    b'"created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z"}'
)


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((projects_router, "/projects"))


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


def caller(db: Session) -> User:
    """The admin the app fixture authenticates as."""
    return admin_user(db)


@pytest.fixture
def project(db: Session) -> Project:
    """A project owned by the caller the app fixture authenticates as."""
    return add_project(db, caller(db))


def place_figure(
    project: Project, figure_id: str = VALID_ID, body: bytes = FIGURE_JSON
) -> Path:
    """Hand-place a bundle's figure.json, as phase 3's write path eventually will."""
    path = ensure_app_dir(project) / PROJECT_FIGURES_DIR / figure_id / "figure.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    return path


def place_meta(
    project: Project, figure_id: str = VALID_ID, body: bytes = META_JSON
) -> Path:
    """Hand-place a bundle's meta.json alongside its figure.json."""
    path = ensure_app_dir(project) / PROJECT_FIGURES_DIR / figure_id / "meta.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    return path


def url(project: Project, figure_id: str) -> str:
    return f"/projects/{project.id}/figures/{figure_id}/figure.json"


def meta_url(project: Project, figure_id: str) -> str:
    return f"/projects/{project.id}/figures/{figure_id}/meta.json"


# ---------------------------------------------------------------------------
# Serving
# ---------------------------------------------------------------------------


def test_hand_placed_figure_is_served_verbatim_with_security_headers(
    client: TestClient, project: Project
) -> None:
    place_figure(project)

    res = client.get(url(project, VALID_ID))

    assert res.status_code == 200
    assert res.content == FIGURE_JSON
    assert res.headers["content-type"].startswith("application/json")
    assert res.headers["content-disposition"] == "inline"
    assert res.headers["x-content-type-options"] == "nosniff"


def test_absent_bundle_is_404(client: TestClient, project: Project) -> None:
    res = client.get(url(project, VALID_ID))

    assert res.status_code == 404


def test_a_viewer_can_read(app: FastAPI, client: TestClient, db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    place_figure(project)
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)

    authenticate_as(app, viewer)
    res = client.get(url(project, VALID_ID))

    assert res.status_code == 200
    assert res.content == FIGURE_JSON


def test_a_stranger_is_404(app: FastAPI, client: TestClient, db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    place_figure(project)

    authenticate_as(app, add_user(db))
    res = client.get(url(project, VALID_ID))

    assert res.status_code == 404


def test_an_unknown_project_is_404(client: TestClient) -> None:
    res = client.get(f"/projects/{uuid.uuid4()}/figures/{VALID_ID}/figure.json")

    assert res.status_code == 404


# ---------------------------------------------------------------------------
# Malformed ids: 404 without ever touching the filesystem
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "figure_id",
    [
        "0123456789ABCDEF0123456789ABCDEF",  # uppercase
        "0123456789abcdef0123456789abcde",  # 31 chars, one short
        "0123456789abcdef0123456789abcdef0",  # 33 chars, one long
        f"{VALID_ID}.json",  # suffixed, the session-figure grammar instead
        "..",
        "not-hex-at-all-not-hex-at-all-x",
    ],
)
def test_malformed_id_404s_without_touching_the_filesystem(
    project: Project, figure_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _boom(self: Path) -> bool:
        msg = "filesystem touched during id validation"
        raise AssertionError(msg)

    monkeypatch.setattr(Path, "is_file", _boom)
    monkeypatch.setattr(Path, "exists", _boom)
    monkeypatch.setattr(Path, "stat", _boom)

    with pytest.raises(InvalidPathError, match="Figure not found"):
        project_figure_json_path(project, figure_id)


@pytest.mark.parametrize(
    "figure_id",
    [
        "0123456789ABCDEF0123456789ABCDEF",  # uppercase
        "0123456789abcdef0123456789abcde",  # 31 chars, one short
        "0123456789abcdef0123456789abcdef0",  # 33 chars, one long
        f"{VALID_ID}.json",  # suffixed, the session-figure grammar instead
    ],
)
def test_malformed_id_is_404_over_http(
    client: TestClient, project: Project, figure_id: str
) -> None:
    res = client.get(url(project, figure_id))

    assert res.status_code == 404


def test_malformed_id_404s_out_of_project_figure_dir_without_touching_the_filesystem(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _boom(self: Path) -> bool:
        msg = "filesystem touched during id validation"
        raise AssertionError(msg)

    monkeypatch.setattr(Path, "is_file", _boom)
    monkeypatch.setattr(Path, "exists", _boom)
    monkeypatch.setattr(Path, "stat", _boom)

    with pytest.raises(InvalidPathError, match="Figure not found"):
        project_figure_dir(project, "not-hex-at-all-not-hex-at-all-x")


# ---------------------------------------------------------------------------
# meta.json
# ---------------------------------------------------------------------------


def test_hand_placed_meta_is_served_with_security_headers(
    client: TestClient, project: Project
) -> None:
    place_meta(project)

    res = client.get(meta_url(project, VALID_ID))

    assert res.status_code == 200
    assert res.content == META_JSON
    assert res.headers["content-type"].startswith("application/json")
    assert res.headers["content-disposition"] == "inline"
    assert res.headers["x-content-type-options"] == "nosniff"


def test_absent_meta_is_404(client: TestClient, project: Project) -> None:
    res = client.get(meta_url(project, VALID_ID))

    assert res.status_code == 404


def test_meta_malformed_id_is_404_over_http(
    client: TestClient, project: Project
) -> None:
    res = client.get(meta_url(project, f"{VALID_ID}.json"))

    assert res.status_code == 404


# ---------------------------------------------------------------------------
# Listing bundles
# ---------------------------------------------------------------------------


def list_url(project: Project) -> str:
    return f"/projects/{project.id}/figures"


def test_empty_project_lists_no_figures(client: TestClient, project: Project) -> None:
    res = client.get(list_url(project))

    assert res.status_code == 200
    assert res.json() == []


OLDER_ID = "1" * 32
OLDER_META_JSON = (
    b'{"title": "older", "networks": "custom", '
    b'"created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z"}'
)
NEWER_ID = "2" * 32
NEWER_META_JSON = (
    b'{"title": "newer", "networks": "custom", '
    b'"created_at": "2026-02-01T00:00:00Z", "updated_at": "2026-02-01T00:00:00Z"}'
)


def test_two_bundles_list_newest_first(client: TestClient, project: Project) -> None:
    place_meta(project, OLDER_ID, OLDER_META_JSON)
    place_meta(project, NEWER_ID, NEWER_META_JSON)

    res = client.get(list_url(project))

    assert res.status_code == 200
    body = res.json()
    assert [item["figure_id"] for item in body] == [NEWER_ID, OLDER_ID]
    assert body[0]["title"] == "newer"
    assert body[0]["updated_at"] == "2026-02-01T00:00:00Z"
    assert body[1]["title"] == "older"


def test_a_bundle_with_broken_meta_is_skipped_and_the_rest_still_listed(
    client: TestClient, project: Project, caplog: pytest.LogCaptureFixture
) -> None:
    place_meta(project, OLDER_ID, b"not json at all")
    place_meta(project, NEWER_ID, NEWER_META_JSON)

    with caplog.at_level(logging.WARNING):
        res = client.get(list_url(project))

    assert res.status_code == 200
    body = res.json()
    assert [item["figure_id"] for item in body] == [NEWER_ID]
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert warnings[0].figure_id == OLDER_ID  # type: ignore[attr-defined]
    assert warnings[0].project_id == str(project.id)  # type: ignore[attr-defined]


def test_a_viewer_can_list_figures(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    place_meta(project, NEWER_ID, NEWER_META_JSON)
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)

    authenticate_as(app, viewer)
    res = client.get(list_url(project))

    assert res.status_code == 200
    assert [item["figure_id"] for item in res.json()] == [NEWER_ID]


def test_a_stranger_listing_figures_is_404(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    place_meta(project, NEWER_ID, NEWER_META_JSON)

    authenticate_as(app, add_user(db))
    res = client.get(list_url(project))

    assert res.status_code == 404

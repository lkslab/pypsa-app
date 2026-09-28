"""Figure storage and routes, uploaded over the back-channel and served by session."""

import json
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.error_handlers import install_exception_handlers
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    Project,
    ProjectMember,
    ProjectRole,
    User,
    UserRole,
    UserStatus,
)
from pypsa_app.backend.services.agent.figures import FigureError, figure_path
from pypsa_app.backend.services.projects.workdir import project_dir, session_dir
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.helpers.agent import mint_turn

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"

VALID_FIGURE_JSON = json.dumps(
    {
        "version": 1,
        "option": {
            "dataset": [{"id": "d"}],
            "series": [
                {"type": "line", "datasetId": "d", "encode": {"x": "x", "y": "y"}}
            ],
        },
        "datasets": {"d": {"columns": ["x", "y"], "rows": [[1, 2], [2, 3]]}},
    }
).encode()


def materialize(project: Project) -> None:
    """What a clone leaves behind, as far as the store cares, a .git marker."""
    (project_dir(project) / ".git").mkdir(parents=True, exist_ok=True)
    (project_dir(project) / ".git" / "HEAD").touch()


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory(
        (agent_router, AGENT_PREFIX),
        mode="server",
        agent_service_url="http://agent:8000",
        agent_service_secret="test-secret",
    )


@pytest.fixture
def agent_client(app: FastAPI) -> TestClient:
    return TestClient(app)


def add_user(
    db: Session,
    role: UserRole = UserRole.MEMBER,
    status: UserStatus = UserStatus.ACTIVE,
) -> User:
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", role=role, status=status)
    db.add(user)
    db.commit()
    return user


def _client_as(app: FastAPI, user: User) -> TestClient:
    """A client authenticated as `user`, for routes gated by session ownership
    rather than the turn token."""

    async def _override() -> User | None:
        with new_session() as session:
            return session.get(User, user.id)

    scoped_app = FastAPI()
    install_exception_handlers(scoped_app)
    scoped_app.include_router(agent_router, prefix=AGENT_PREFIX)
    scoped_app.dependency_overrides[get_current_user_optional] = _override
    return TestClient(scoped_app)


@pytest.fixture
def other_user_client(app: FastAPI, db: Session) -> TestClient:
    """A second client authenticated as a different user, same database."""
    stranger = add_user(db)
    return _client_as(app, stranger)


def _add_project(
    db: Session, owner: User, *, instance_visible: bool = False
) -> Project:
    project = Project(name="p", instance_visible=instance_visible)
    project.members.append(ProjectMember(user_id=owner.id, role=ProjectRole.OWNER))
    db.add(project)
    db.commit()
    return project


def _upload(agent_client: TestClient, token: str, **overrides):
    filename = overrides.pop("filename", "chart.png")
    content = overrides.pop("content", b"fake-png-bytes")
    data = {
        "name": overrides.pop("name", "Chart"),
        "caption": overrides.pop("caption", ""),
    }
    return agent_client.post(
        f"{AGENT_PREFIX}/figures",
        files={"file": (filename, content, "application/octet-stream")},
        data=data,
        headers={"Authorization": f"Bearer {token}"},
    )


def test_upload_png_then_get_returns_it_inline(
    app: FastAPI, agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, session = mint_turn(db, user, project)

    r = _upload(agent_client, token, content=b"\x89PNG\r\n\x1a\n")
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["media_type"] == "image/png"
    assert body["name"] == "Chart"
    assert body["caption"] == ""

    got = _client_as(app, user).get(
        f"{AGENT_PREFIX}/sessions/{session.id}/figures/{body['figure_id']}"
    )
    assert got.status_code == 200
    assert got.headers["content-type"].startswith("image/png")
    assert got.headers["content-disposition"] == "inline"
    assert got.headers["x-content-type-options"] == "nosniff"
    assert got.content == b"\x89PNG\r\n\x1a\n"


def test_svg_figure_is_served_with_sandbox_csp_and_nosniff(
    app: FastAPI, agent_client: TestClient, db: Session
) -> None:
    """An inline `<script>` in an agent-authored SVG must not execute on the
    app origin, so the SVG gets the same sandbox CSP as HTML."""
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, session = mint_turn(db, user, project)

    r = _upload(
        agent_client,
        token,
        filename="chart.svg",
        content=b"<svg xmlns='http://www.w3.org/2000/svg'><script>1</script></svg>",
        name="Vector",
    )
    assert r.status_code == 201, r.text
    figure_id = r.json()["figure_id"]

    got = _client_as(app, user).get(
        f"{AGENT_PREFIX}/sessions/{session.id}/figures/{figure_id}"
    )
    assert got.status_code == 200
    assert got.headers["content-type"].startswith("image/svg+xml")
    assert got.headers["content-security-policy"] == "sandbox allow-scripts"
    assert got.headers["x-content-type-options"] == "nosniff"


def test_upload_on_a_provisioned_project_without_checkout_succeeds(
    agent_client: TestClient, db: Session
) -> None:
    """No clone has ever been materialized, but a figure needs only the
    session dir (created at session-create), not the workflow checkout."""
    user = add_user(db)
    project = _add_project(db, user)
    token, _session = mint_turn(db, user, project)

    r = _upload(agent_client, token)

    assert r.status_code == 201, r.text


def test_upload_unsupported_extension_is_422(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    token, _session = mint_turn(db, user, project)

    r = _upload(agent_client, token, filename="report.pdf", content=b"%PDF-1.4")

    assert r.status_code == 422
    assert r.json()["detail"] == "unsupported figure type"


@pytest.mark.parametrize(
    ("filename", "content"),
    [
        ("figure.json", VALID_FIGURE_JSON),
        ("plot.html", b"<html></html>"),
    ],
)
def test_upload_json_or_html_is_422(
    agent_client: TestClient, db: Session, filename: str, content: bytes
) -> None:
    """The JSON/HTML session-figure path is gone: only `.png`/`.svg` upload."""
    user = add_user(db)
    project = _add_project(db, user)
    token, _session = mint_turn(db, user, project)

    r = _upload(agent_client, token, filename=filename, content=content)

    assert r.status_code == 422
    assert r.json()["detail"] == "unsupported figure type"


def test_upload_oversize_is_413_and_leaves_no_file(
    agent_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pypsa_app.backend.settings as settings_module

    monkeypatch.setattr(settings_module.settings, "max_upload_size_mb", 0)
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, session = mint_turn(db, user, project)

    r = _upload(agent_client, token, content=b"x" * 2048)

    assert r.status_code == 413

    figures_dir = session_dir(project, session.id) / "figures"
    assert not figures_dir.exists() or list(figures_dir.iterdir()) == []


def test_get_with_malformed_figure_id_is_404(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    _token, session = mint_turn(db, user, project)

    r = agent_client.get(
        f"{AGENT_PREFIX}/sessions/{session.id}/figures/not-a-figure-id"
    )

    assert r.status_code == 404


def test_get_with_trailing_newline_figure_id_is_404(
    agent_client: TestClient, db: Session
) -> None:
    """`re.fullmatch` (not `$`-anchored `re.match`) must reject a trailing
    newline, which `$` would otherwise let slip through as a valid id."""
    user = add_user(db)
    project = _add_project(db, user)
    _token, session = mint_turn(db, user, project)

    with pytest.raises(FigureError, match="Figure not found"):
        figure_path(project, session.id, f"{uuid.uuid4().hex}.png\n")

    r = agent_client.get(
        f"{AGENT_PREFIX}/sessions/{session.id}/figures/{uuid.uuid4().hex}.png%0A"
    )

    assert r.status_code == 404


def test_get_unknown_figure_id_is_404(agent_client: TestClient, db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, session = mint_turn(db, user, project)
    _upload(agent_client, token)

    r = agent_client.get(
        f"{AGENT_PREFIX}/sessions/{session.id}/figures/{uuid.uuid4().hex}.png"
    )

    assert r.status_code == 404


def test_a_strangers_get_stays_404_even_in_a_public_project(
    agent_client: TestClient, other_user_client: TestClient, db: Session
) -> None:
    """`instance_visible` does not extend figure access beyond the session's creator."""
    user = add_user(db)
    project = _add_project(db, user, instance_visible=True)
    materialize(project)
    token, session = mint_turn(db, user, project)
    figure_id = _upload(agent_client, token).json()["figure_id"]

    r = other_user_client.get(
        f"{AGENT_PREFIX}/sessions/{session.id}/figures/{figure_id}"
    )

    assert r.status_code == 404


def test_unrelated_user_cannot_get_a_private_sessions_figure(
    agent_client: TestClient, other_user_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user, instance_visible=False)
    materialize(project)
    token, session = mint_turn(db, user, project)
    figure_id = _upload(agent_client, token).json()["figure_id"]

    r = other_user_client.get(
        f"{AGENT_PREFIX}/sessions/{session.id}/figures/{figure_id}"
    )

    assert r.status_code == 404


# --- figure_path: card-shaped ids are gone -----------------------------------


@pytest.mark.parametrize(
    "figure_id",
    [
        "3-capacity_mix/figure.png",
        "3-x/../figure.png",
        "3-x/meta.json",
        "x/figure.png",
    ],
)
def test_figure_path_rejects_card_shaped_ids(db: Session, figure_id: str) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    _token, session = mint_turn(db, user, project)

    with pytest.raises(FigureError, match="Figure not found"):
        figure_path(project, session.id, figure_id)


def test_get_with_card_shaped_id_is_404(agent_client: TestClient, db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    _token, session = mint_turn(db, user, project)

    r = agent_client.get(
        f"{AGENT_PREFIX}/sessions/{session.id}/figures/3-capacity_mix/figure.png"
    )

    assert r.status_code == 404


# --- render-failure is gone ---------------------------------------------------


def test_old_figure_render_error_route_answers_405(app: FastAPI, db: Session) -> None:
    """No POST handler answers this path any more. The session figure route's
    `{figure_id:path}` converter still matches the URL shape (it swallows the
    trailing segment), so the framework reports the usual "path matched, no
    method matched" as 405 rather than 404."""
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    _token, session = mint_turn(db, user, project)
    owner_client = _client_as(app, user)

    r = owner_client.post(
        f"{AGENT_PREFIX}/sessions/{session.id}/figures/{uuid.uuid4().hex}.json"
        "/render-failure",
        json={"error": "boom"},
    )

    assert r.status_code == 405

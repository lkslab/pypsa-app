"""Figure storage and routes, uploaded over the back-channel and served by session."""

import json
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    Project,
    User,
    UserRole,
    Visibility,
)
from pypsa_app.backend.services.agent.figures import (
    FigureError,
    figure_path,
    next_figure_index,
)
from pypsa_app.backend.services.project_workdir import project_dir, session_dir
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.helpers.agent import mint_turn

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"


def materialize(project: Project) -> None:
    """What a clone leaves behind, as far as the store cares, a .git marker."""
    (project_dir(project) / ".git").mkdir(parents=True, exist_ok=True)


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


def add_user(db: Session, role: UserRole = UserRole.USER) -> User:
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", role=role)
    db.add(user)
    db.commit()
    return user


@pytest.fixture
def other_user_client(app: FastAPI, db: Session) -> TestClient:
    """A second client authenticated as a different user, same database."""
    stranger = add_user(db)

    async def _override() -> User | None:
        with new_session() as session:
            return session.get(User, stranger.id)

    other_app = FastAPI()
    other_app.include_router(agent_router, prefix=AGENT_PREFIX)
    other_app.dependency_overrides[get_current_user_optional] = _override
    return TestClient(other_app)


def _add_project(
    db: Session, owner: User, visibility: Visibility = Visibility.PRIVATE
) -> Project:
    project = Project(user_id=owner.id, name="p", visibility=visibility)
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
    agent_client: TestClient, db: Session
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

    got = agent_client.get(
        f"{AGENT_PREFIX}/sessions/{session.id}/figures/{body['figure_id']}"
    )
    assert got.status_code == 200
    assert got.headers["content-type"].startswith("image/png")
    assert got.headers["content-disposition"] == "inline"
    assert got.headers["x-content-type-options"] == "nosniff"
    assert got.content == b"\x89PNG\r\n\x1a\n"


def test_html_figure_is_served_with_sandbox_csp(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, session = mint_turn(db, user, project)

    r = _upload(
        agent_client,
        token,
        filename="plot.html",
        content=b"<html></html>",
        name="Interactive",
    )
    assert r.status_code == 201, r.text
    figure_id = r.json()["figure_id"]

    got = agent_client.get(f"{AGENT_PREFIX}/sessions/{session.id}/figures/{figure_id}")
    assert got.status_code == 200
    assert got.headers["content-type"].startswith("text/html")
    assert got.headers["content-security-policy"] == "sandbox allow-scripts"
    assert got.headers["x-content-type-options"] == "nosniff"


def test_svg_figure_is_served_with_sandbox_csp_and_nosniff(
    agent_client: TestClient, db: Session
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

    got = agent_client.get(f"{AGENT_PREFIX}/sessions/{session.id}/figures/{figure_id}")
    assert got.status_code == 200
    assert got.headers["content-type"].startswith("image/svg+xml")
    assert got.headers["content-security-policy"] == "sandbox allow-scripts"
    assert got.headers["x-content-type-options"] == "nosniff"


def _rendered_dir(sdir, name: str, meta: dict) -> None:
    fig_dir = sdir / "figures" / name
    fig_dir.mkdir(parents=True)
    (fig_dir / "meta.json").write_text(json.dumps(meta))
    (fig_dir / "figure.png").write_bytes(b"")


def test_list_figures_returns_every_rendered_card_in_index_order(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, session = mint_turn(db, user, project)
    sdir = session_dir(project, session.id)
    _rendered_dir(
        sdir,
        "2-fleet",
        {"plot_id": "network_map", "params": {"layer": "fleet"}, "caption": "Fleet"},
    )
    _rendered_dir(
        sdir,
        "10-result",
        {"plot_id": "compare_runs", "source": {"run_id": "r1"}, "numbers": {"gw": 3}},
    )
    _rendered_dir(sdir, "1-assumptions", {"plot_id": "assumptions"})
    # An upload and a dir without a usable meta.json are not rendered cards.
    (sdir / "figures" / "deadbeef.png").write_bytes(b"")
    (sdir / "figures" / "3-broken").mkdir()

    r = agent_client.get(
        f"{AGENT_PREFIX}/figures", headers={"Authorization": f"Bearer {token}"}
    )

    assert r.status_code == 200, r.text
    body = r.json()
    assert [f["figure_id"] for f in body] == [
        "1-assumptions/figure.png",
        "2-fleet/figure.png",
        "10-result/figure.png",
    ]
    assert body[1]["params"] == {"layer": "fleet"}
    assert body[1]["caption"] == "Fleet"
    assert body[2]["source"] == {"run_id": "r1"}
    assert body[2]["numbers"] == {"gw": 3}
    assert body[2]["interactive_id"] == "10-result/figure.html"


def test_list_figures_is_empty_before_any_render(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, _session = mint_turn(db, user, project)

    r = agent_client.get(
        f"{AGENT_PREFIX}/figures", headers={"Authorization": f"Bearer {token}"}
    )

    assert r.status_code == 200
    assert r.json() == []


def test_upload_without_a_project_is_409(agent_client: TestClient, db: Session) -> None:
    user = add_user(db)
    token, _session = mint_turn(db, user)

    r = _upload(agent_client, token)

    assert r.status_code == 409
    assert "project" in r.json()["detail"].lower()


def test_upload_on_a_provisioned_project_without_checkout_is_409(
    agent_client: TestClient, db: Session
) -> None:
    """The project exists but no clone has ever been materialized for it."""
    user = add_user(db)
    project = _add_project(db, user)
    token, _session = mint_turn(db, user, project)

    r = _upload(agent_client, token)

    assert r.status_code == 409


def test_upload_unsupported_extension_is_422(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    token, _session = mint_turn(db, user, project)

    r = _upload(agent_client, token, filename="report.pdf", content=b"%PDF-1.4")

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

    from pypsa_app.backend.services.project_workdir import session_dir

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


def test_get_session_without_project_is_404(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    _token, session = mint_turn(db, user)

    r = agent_client.get(
        f"{AGENT_PREFIX}/sessions/{session.id}/figures/{uuid.uuid4().hex}.png"
    )

    assert r.status_code == 404


def test_reader_of_a_public_project_session_can_get(
    agent_client: TestClient, other_user_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user, Visibility.PUBLIC)
    materialize(project)
    token, session = mint_turn(db, user, project)
    figure_id = _upload(agent_client, token).json()["figure_id"]

    r = other_user_client.get(
        f"{AGENT_PREFIX}/sessions/{session.id}/figures/{figure_id}"
    )

    assert r.status_code == 200


def test_unrelated_user_cannot_get_a_private_sessions_figure(
    agent_client: TestClient, other_user_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user, Visibility.PRIVATE)
    materialize(project)
    token, session = mint_turn(db, user, project)
    figure_id = _upload(agent_client, token).json()["figure_id"]

    r = other_user_client.get(
        f"{AGENT_PREFIX}/sessions/{session.id}/figures/{figure_id}"
    )

    assert r.status_code == 404


# --- figure_path: rendered-card id form --------------------------------------


def test_figure_path_accepts_a_rendered_card_id(db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    _token, session = mint_turn(db, user, project)

    path = figure_path(project, session.id, "3-capacity_mix/figure.png")

    expected = (
        session_dir(project, session.id) / "figures" / "3-capacity_mix/figure.png"
    )
    assert path == expected


@pytest.mark.parametrize(
    "figure_id",
    ["3-x/../figure.png", "3-x/meta.json", "x/figure.png"],
)
def test_figure_path_rejects_malformed_rendered_card_ids(
    db: Session, figure_id: str
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    _token, session = mint_turn(db, user, project)

    with pytest.raises(FigureError, match="Figure not found"):
        figure_path(project, session.id, figure_id)


# --- next_figure_index -------------------------------------------------------


def test_next_figure_index_is_one_on_an_empty_dir(db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    _token, session = mint_turn(db, user, project)

    assert next_figure_index(project, session.id) == 1


def test_next_figure_index_is_max_plus_one_with_gaps(db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    _token, session = mint_turn(db, user, project)
    figures_dir = session_dir(project, session.id) / "figures"
    for name in ("1-capacity_mix", "4-dispatch"):
        (figures_dir / name).mkdir(parents=True)
    # An uploaded file sits alongside the rendered dirs and must not confuse
    # the index scan, which only reads directories.
    (figures_dir / f"{uuid.uuid4().hex}.png").write_bytes(b"x")

    assert next_figure_index(project, session.id) == 5

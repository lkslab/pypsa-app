"""Figure storage and routes, uploaded over the back-channel and served by session."""

import json
import re
import shutil
import uuid
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.error_handlers import install_exception_handlers
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    AgentMessage,
    Project,
    ProjectMember,
    ProjectRole,
    User,
    UserRole,
    UserStatus,
)
from pypsa_app.backend.services.agent.figures import FigureError, figure_path
from pypsa_app.backend.services.project_workdir import project_dir, session_dir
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

OTHER_VALID_FIGURE_JSON = json.dumps(
    {
        "version": 1,
        "option": {"series": [{"type": "bar", "data": [1, 2, 3]}]},
        "datasets": {},
    }
).encode()

INVALID_FIGURE_JSON = json.dumps(
    {
        "version": 1,
        "option": {"backgroundColor": "red", "series": [{"type": "line"}]},
        "datasets": {},
    }
).encode()


def materialize(project: Project) -> None:
    """What a clone leaves behind, as far as the store cares, a .git marker."""
    (project_dir(project) / ".git").mkdir(parents=True, exist_ok=True)


COSTS = Path(__file__).parent / "fixtures" / "costs"


def materialize_with_costs(project: Project) -> None:
    """A checkout with the cost config, versions.csv and a retrieved costs CSV."""
    materialize(project)
    root = project_dir(project)
    (root / "config").mkdir(exist_ok=True)
    (root / "config" / "config.default.yaml").write_text(
        yaml.safe_dump(
            {
                "planning_horizons": [2030],
                "costs": {
                    "year": None,
                    "fill_values": {
                        "FOM": 0,
                        "VOM": 0,
                        "efficiency": 1,
                        "fuel": 0,
                        "investment": 0,
                        "lifetime": 25,
                        "discount rate": 0.07,
                    },
                    "overwrites": {},
                },
                "data": {"costs": {"source": "archive", "version": "latest"}},
                "electricity": {
                    "renewable_carriers": ["onwind", "solar"],
                    "conventional_carriers": ["CCGT"],
                    "extendable_carriers": {"StorageUnit": ["battery"]},
                },
            }
        )
    )
    (root / "data").mkdir(exist_ok=True)
    shutil.copy(COSTS / "versions.csv", root / "data" / "versions.csv")
    retrieved = root / "data" / "costs" / "archive" / "v0.15.0"
    retrieved.mkdir(parents=True)
    shutil.copy(COSTS / "costs_2030.csv", retrieved / "costs_2030.csv")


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
    rather than the turn token (e.g. the render-failure report)."""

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
    project = Project(user_id=owner.id, name="p", instance_visible=instance_visible)
    project.members.append(ProjectMember(user_id=owner.id, role=ProjectRole.OWNER))
    db.add(project)
    db.commit()
    return project


def _upload(agent_client: TestClient, token: str, **overrides):
    filename = overrides.pop("filename", "chart.png")
    content = overrides.pop("content", b"fake-png-bytes")
    figure_id = overrides.pop("figure_id", None)
    data = {
        "name": overrides.pop("name", "Chart"),
        "caption": overrides.pop("caption", ""),
    }
    if figure_id is not None:
        data["figure_id"] = figure_id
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


def test_html_figure_is_served_with_sandbox_csp(
    app: FastAPI, agent_client: TestClient, db: Session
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

    got = _client_as(app, user).get(
        f"{AGENT_PREFIX}/sessions/{session.id}/figures/{figure_id}"
    )
    assert got.status_code == 200
    assert got.headers["content-type"].startswith("text/html")
    assert got.headers["content-security-policy"] == "sandbox allow-scripts"
    assert got.headers["x-content-type-options"] == "nosniff"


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


def _figure_message(
    session_id, figures: list[dict], role: str = "assistant"
) -> AgentMessage:
    parts = [{"type": "figure"} | f for f in figures]
    return AgentMessage(
        session_id=session_id, role=role, parts={"version": 1, "parts": parts}
    )


def test_list_figures_returns_every_attached_figure_oldest_first(
    agent_client: TestClient, db: Session
) -> None:
    """The listing reads the figure chips of the session's messages; a
    re-attach under the same id shows once, with its latest name and caption."""
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, session = mint_turn(db, user, project)
    chart = "0123456789abcdef0123456789abcdef.json"
    db.add(
        _figure_message(
            session.id,
            [
                {
                    "figure_id": chart,
                    "name": "fig-result",
                    "caption": "first draft",
                    "media_type": "application/json",
                },
                {
                    "figure_id": "fedcba9876543210fedcba9876543210.png",
                    "name": "fleet",
                    "caption": "",
                    "media_type": "image/png",
                },
            ],
        )
    )
    db.commit()
    db.add(
        _figure_message(
            session.id,
            [
                {
                    "figure_id": chart,
                    "name": "fig-result",
                    "caption": "revised",
                    "media_type": "application/json",
                }
            ],
        )
    )
    db.commit()

    r = agent_client.get(
        f"{AGENT_PREFIX}/figures", headers={"Authorization": f"Bearer {token}"}
    )

    assert r.status_code == 200, r.text
    assert r.json() == [
        {
            "figure_id": "fedcba9876543210fedcba9876543210.png",
            "name": "fleet",
            "caption": "",
            "media_type": "image/png",
        },
        {
            "figure_id": chart,
            "name": "fig-result",
            "caption": "revised",
            "media_type": "application/json",
        },
    ]


def test_list_figures_is_empty_before_any_attach(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, session = mint_turn(db, user, project)
    db.add(
        AgentMessage(
            session_id=session.id,
            role="user",
            parts={"version": 1, "parts": [{"type": "text", "text": "hi"}]},
        )
    )
    db.commit()

    r = agent_client.get(
        f"{AGENT_PREFIX}/figures", headers={"Authorization": f"Bearer {token}"}
    )

    assert r.status_code == 200
    assert r.json() == []


def test_assumptions_figure_is_drawn_from_the_checkouts_cost_data(
    agent_client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    project = _add_project(db, owner)
    materialize_with_costs(project)
    token, session = mint_turn(db, owner, project)

    response = agent_client.post(
        f"{AGENT_PREFIX}/figures/assumptions",
        json={"technologies": None, "horizons": None},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["name"] == "fig-assumptions"
    assert body["media_type"] == "application/json"
    assert body["horizons"] == [2030]
    assert body["source"] == "technology-data v0.15.0 (archive)"
    assert body["technologies"] == [
        "onwind",
        "solar",
        "CCGT",
        "battery inverter",
        "battery storage",
    ]
    assert body["numbers"]["2030"]["onwind"]["capex_eur_per_kw"] == pytest.approx(
        1383.3059
    )
    stored = figure_path(project, session.id, body["figure_id"])
    assert stored.suffix == ".json"
    assert json.loads(stored.read_text())["version"] == 1


def test_assumptions_figure_unknown_technology_is_422_with_a_hint(
    agent_client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    project = _add_project(db, owner)
    materialize_with_costs(project)
    token, _session = mint_turn(db, owner, project)

    response = agent_client.post(
        f"{AGENT_PREFIX}/figures/assumptions",
        json={"technologies": ["onwnd"], "horizons": [2030]},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 422
    assert "onwind" in response.json()["detail"]


def test_assumptions_figure_without_a_checkout_is_409(
    agent_client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    project = _add_project(db, owner)
    token, _session = mint_turn(db, owner, project)

    response = agent_client.post(
        f"{AGENT_PREFIX}/figures/assumptions",
        json={},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 409
    assert "workspace" in response.json()["detail"]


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


# --- figure.json: validated on upload -----------------------------------------


def test_upload_valid_json_stores_and_returns_a_hex_json_id(
    app: FastAPI, agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, session = mint_turn(db, user, project)

    r = _upload(
        agent_client,
        token,
        filename="figure.json",
        content=VALID_FIGURE_JSON,
        name="Chart",
    )

    assert r.status_code == 201, r.text
    body = r.json()
    assert body["media_type"] == "application/json"
    figure_id = body["figure_id"]
    assert re.fullmatch(r"[0-9a-f]{32}\.json", figure_id)

    got = _client_as(app, user).get(
        f"{AGENT_PREFIX}/sessions/{session.id}/figures/{figure_id}"
    )
    assert got.status_code == 200
    assert got.headers["content-type"].startswith("application/json")
    assert got.headers["x-content-type-options"] == "nosniff"
    assert "content-security-policy" not in got.headers
    assert got.json() == json.loads(VALID_FIGURE_JSON)


def test_upload_invalid_json_is_422_with_every_finding(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, _session = mint_turn(db, user, project)

    r = _upload(
        agent_client,
        token,
        filename="figure.json",
        content=INVALID_FIGURE_JSON,
        name="Chart",
    )

    assert r.status_code == 422
    detail = r.json()["detail"]
    assert "backgroundColor" in detail


def test_replace_overwrites_and_keeps_the_id(
    app: FastAPI, agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, session = mint_turn(db, user, project)

    first = _upload(
        agent_client, token, filename="figure.json", content=VALID_FIGURE_JSON
    ).json()
    figure_id = first["figure_id"]

    second = _upload(
        agent_client,
        token,
        filename="figure.json",
        content=OTHER_VALID_FIGURE_JSON,
        figure_id=figure_id,
    )
    assert second.status_code == 201, second.text
    assert second.json()["figure_id"] == figure_id

    got = _client_as(app, user).get(
        f"{AGENT_PREFIX}/sessions/{session.id}/figures/{figure_id}"
    )
    assert got.json() == json.loads(OTHER_VALID_FIGURE_JSON)


def test_replace_unknown_or_non_json_id_is_404(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, _session = mint_turn(db, user, project)

    png_id = _upload(agent_client, token).json()["figure_id"]

    unknown = _upload(
        agent_client,
        token,
        filename="figure.json",
        content=OTHER_VALID_FIGURE_JSON,
        figure_id=f"{uuid.uuid4().hex}.json",
    )
    assert unknown.status_code == 404

    non_json = _upload(
        agent_client,
        token,
        filename="figure.json",
        content=OTHER_VALID_FIGURE_JSON,
        figure_id=png_id,
    )
    assert non_json.status_code == 404


def test_replace_across_sessions_is_404(agent_client: TestClient, db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token1, _session1 = mint_turn(db, user, project)
    token2, _session2 = mint_turn(db, user, project)

    figure_id = _upload(
        agent_client, token1, filename="figure.json", content=VALID_FIGURE_JSON
    ).json()["figure_id"]

    r = _upload(
        agent_client,
        token2,
        filename="figure.json",
        content=OTHER_VALID_FIGURE_JSON,
        figure_id=figure_id,
    )

    assert r.status_code == 404


# --- render-failure -----------------------------------------------------------


def test_render_failure_inserts_one_event_row_readable_via_list_messages(
    app: FastAPI, agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, session = mint_turn(db, user, project)
    owner_client = _client_as(app, user)
    figure_id = _upload(
        agent_client, token, filename="figure.json", content=VALID_FIGURE_JSON
    ).json()["figure_id"]

    r = owner_client.post(
        f"{AGENT_PREFIX}/sessions/{session.id}/figures/{figure_id}/render-failure",
        json={"error": "ReferenceError: x is not defined"},
    )

    assert r.status_code == 204

    messages = owner_client.get(f"{AGENT_PREFIX}/sessions/{session.id}/messages").json()
    events = [m for m in messages if m["role"] == "event"]
    assert len(events) == 1
    text = events[0]["parts"]["parts"][0]["text"]
    assert figure_id in text
    assert "ReferenceError: x is not defined" in text
    assert "Re-attach a corrected figure.json" in text


def test_render_failure_is_owner_only(app: FastAPI, db: Session) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    _token, session = mint_turn(db, user, project)
    stranger_client = _client_as(app, add_user(db))

    r = stranger_client.post(
        f"{AGENT_PREFIX}/sessions/{session.id}/figures/{uuid.uuid4().hex}.json"
        "/render-failure",
        json={"error": "boom"},
    )

    assert r.status_code == 404


def test_render_failure_with_malformed_figure_id_is_404(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    _token, session = mint_turn(db, user, project)
    owner_client = _client_as(app, user)

    r = owner_client.post(
        f"{AGENT_PREFIX}/sessions/{session.id}/figures/not-a-figure-id/render-failure",
        json={"error": "boom"},
    )

    assert r.status_code == 404


def test_render_failure_with_unknown_figure_id_is_404(
    app: FastAPI, db: Session
) -> None:
    """A well-formed id that names no file in this session's figures dir."""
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

    assert r.status_code == 404


def test_render_failure_duplicate_report_inserts_only_one_event(
    app: FastAPI, agent_client: TestClient, db: Session
) -> None:
    """A client that retries the render probe must not flood the history."""
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, session = mint_turn(db, user, project)
    owner_client = _client_as(app, user)
    figure_id = _upload(
        agent_client, token, filename="figure.json", content=VALID_FIGURE_JSON
    ).json()["figure_id"]

    for _ in range(2):
        r = owner_client.post(
            f"{AGENT_PREFIX}/sessions/{session.id}/figures/{figure_id}/render-failure",
            json={"error": "ReferenceError: x is not defined"},
        )
        assert r.status_code == 204

    messages = owner_client.get(f"{AGENT_PREFIX}/sessions/{session.id}/messages").json()
    events = [m for m in messages if m["role"] == "event"]
    assert len(events) == 1


def test_render_failure_with_a_different_error_is_a_new_event(
    app: FastAPI, agent_client: TestClient, db: Session
) -> None:
    """Only an exact repeat is deduped: a re-attach that fails a *different*
    way must still reach the model, or it never learns the fix didn't work."""
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, session = mint_turn(db, user, project)
    owner_client = _client_as(app, user)
    figure_id = _upload(
        agent_client, token, filename="figure.json", content=VALID_FIGURE_JSON
    ).json()["figure_id"]

    first = owner_client.post(
        f"{AGENT_PREFIX}/sessions/{session.id}/figures/{figure_id}/render-failure",
        json={"error": "ReferenceError: x is not defined"},
    )
    assert first.status_code == 204
    second = owner_client.post(
        f"{AGENT_PREFIX}/sessions/{session.id}/figures/{figure_id}/render-failure",
        json={"error": "TypeError: cannot read property 'y' of undefined"},
    )
    assert second.status_code == 204

    messages = owner_client.get(f"{AGENT_PREFIX}/sessions/{session.id}/messages").json()
    events = [m for m in messages if m["role"] == "event"]
    assert len(events) == 2


# --- caps and temp-file hygiene ------------------------------------------------


def test_upload_json_over_the_figure_cap_is_422_naming_the_cap(
    agent_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The .json cap is independent of max_upload_size_mb: even with a huge
    upload limit, an oversized chart spec is refused with a finding naming
    the (much smaller) cap it tripped."""
    import pypsa_app.backend.services.agent.figures as figures_module

    monkeypatch.setattr(figures_module, "FIGURE_JSON_MAX_BYTES", 10)
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, _session = mint_turn(db, user, project)

    r = _upload(agent_client, token, filename="figure.json", content=VALID_FIGURE_JSON)

    assert r.status_code == 422
    assert "10 byte" in r.json()["detail"]


def test_a_failed_json_write_leaves_no_stale_tmp_file(
    agent_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rename, not the write, fails here. The tmp file exists on disk at
    the point of failure, so this only passes if `finally` actually unlinks
    it rather than the tmp file never having been created."""
    original_replace = Path.replace

    def failing_replace(self: Path, target: str | Path) -> Path:
        if self.name.endswith(".tmp"):
            msg = "simulated rename failure"
            raise OSError(msg)
        return original_replace(self, target)

    monkeypatch.setattr(Path, "replace", failing_replace)

    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, session = mint_turn(db, user, project)

    # An uncaught OSError isn't a DomainError, so it hits the bare-Exception
    # handler. The TestClient re-raises server errors like that one by
    # default rather than handing back the 500 response it also sent.
    with pytest.raises(OSError, match="simulated rename failure"):
        _upload(agent_client, token, filename="figure.json", content=VALID_FIGURE_JSON)

    figures_dir = session_dir(project, session.id) / "figures"
    assert list(figures_dir.glob("*.tmp")) == []


def test_replace_uses_a_unique_temp_name_each_time(
    agent_client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    original_write_bytes = Path.write_bytes
    tmp_names: list[str] = []

    def spy_write_bytes(self: Path, data: bytes) -> int:
        if self.name.endswith(".tmp"):
            tmp_names.append(self.name)
        return original_write_bytes(self, data)

    monkeypatch.setattr(Path, "write_bytes", spy_write_bytes)

    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, session = mint_turn(db, user, project)

    figure_id = _upload(
        agent_client, token, filename="figure.json", content=VALID_FIGURE_JSON
    ).json()["figure_id"]
    second = _upload(
        agent_client,
        token,
        filename="figure.json",
        content=OTHER_VALID_FIGURE_JSON,
        figure_id=figure_id,
    )
    assert second.status_code == 201, second.text

    assert len(tmp_names) == 2
    assert tmp_names[0] != tmp_names[1]

    figures_dir = session_dir(project, session.id) / "figures"
    assert list(figures_dir.glob("*.tmp")) == []


def test_replace_with_a_non_json_filename_is_422(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, _session = mint_turn(db, user, project)
    figure_id = _upload(
        agent_client, token, filename="figure.json", content=VALID_FIGURE_JSON
    ).json()["figure_id"]

    r = _upload(
        agent_client,
        token,
        filename="chart.png",
        content=b"fake-png-bytes",
        figure_id=figure_id,
    )

    assert r.status_code == 422
    assert "json" in r.json()["detail"].lower()


# --- the draw route -----------------------------------------------------------


def _draw(agent_client: TestClient, token: str, **body):
    payload = {
        "name": "fig-result",
        "caption": "Optimised capacity, base against no_nuclear.",
        "kind": "grouped_bars",
        "data": {
            "categories": ["onwind", "solar"],
            "series": [
                {"name": "base", "data": [10, 20]},
                {"name": "no_nuclear", "data": [12, 25]},
            ],
            "unit": "GW",
        },
        **body,
    }
    return agent_client.post(
        f"{AGENT_PREFIX}/figures/draw",
        json=payload,
        headers={"Authorization": f"Bearer {token}"},
    )


def test_draw_stores_the_templates_figure_and_serves_it(
    app: FastAPI, agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, session = mint_turn(db, user, project)

    r = _draw(agent_client, token)

    assert r.status_code == 201, r.text
    body = r.json()
    assert body["name"] == "fig-result"
    assert body["media_type"] == "application/json"
    got = _client_as(app, user).get(
        f"{AGENT_PREFIX}/sessions/{session.id}/figures/{body['figure_id']}"
    )
    assert got.status_code == 200
    figure = got.json()
    assert figure["version"] == 1
    assert figure["height"] == 360
    assert figure["option"]["legend"]["data"] == ["base", "no_nuclear"]


def test_draw_replaces_in_place_with_a_figure_id(
    app: FastAPI, agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, session = mint_turn(db, user, project)
    first = _draw(agent_client, token).json()["figure_id"]

    r = _draw(
        agent_client,
        token,
        figure_id=first,
        kind="sankey",
        data={"links": [{"source": "onwind", "target": "electricity", "value": 3}]},
    )

    assert r.status_code == 201, r.text
    assert r.json()["figure_id"] == first
    got = _client_as(app, user).get(
        f"{AGENT_PREFIX}/sessions/{session.id}/figures/{first}"
    )
    assert got.json()["option"]["series"][0]["type"] == "sankey"


def test_draw_refusal_is_422_naming_the_problem(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, _session = mint_turn(db, user, project)

    r = _draw(
        agent_client,
        token,
        kind="sankey",
        data={
            "links": [
                {"source": "a", "target": "b", "value": 1},
                {"source": "b", "target": "a", "value": 1},
            ]
        },
    )

    assert r.status_code == 422
    assert "a -> b -> a" in r.json()["detail"]


def test_draw_reads_regions_from_the_charts_dir_only(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = _add_project(db, user)
    materialize(project)
    token, _session = mint_turn(db, user, project)
    charts = project_dir(project) / ".pypsa-app" / "charts"
    charts.mkdir(parents=True, exist_ok=True)
    regions = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"name": "DE"},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[6, 47], [15, 47], [15, 55], [6, 55], [6, 47]]],
                },
            }
        ],
    }
    (charts / "regions.geojson").write_text(json.dumps(regions))
    data = {
        "buses": [{"name": "DE", "lon": 10.4, "lat": 51.1, "capacity": {"onwind": 5}}],
        "region_values": {"DE": 61.2},
        "region_label": "Average price",
    }

    ok = _draw(
        agent_client,
        token,
        name="fig-capacity-map",
        kind="capacity_map",
        data=data,
        regions_file=".pypsa-app/charts/regions.geojson",
    )
    assert ok.status_code == 201, ok.text

    elsewhere = _draw(
        agent_client,
        token,
        name="fig-capacity-map",
        kind="capacity_map",
        data=data,
        regions_file="config/config.yaml",
    )
    assert elsewhere.status_code == 422
    assert ".pypsa-app/charts/" in elsewhere.json()["detail"]

    missing = _draw(
        agent_client,
        token,
        name="fig-capacity-map",
        kind="capacity_map",
        data=data,
        regions_file=".pypsa-app/charts/nope.geojson",
    )
    assert missing.status_code == 422
    assert "could not read" in missing.json()["detail"]


def _write_tracker(project: Project, session_id: uuid.UUID, **keys: object) -> None:
    sdir = session_dir(project, session_id)
    sdir.mkdir(parents=True, exist_ok=True)
    doc = {
        "schema_version": "1",
        "keys": {k: {"value": v, "why": "agreed"} for k, v in keys.items()},
    }
    (sdir / "tracker.yaml").write_text(yaml.safe_dump(doc))


def test_assumptions_catalogue_lists_the_rows_and_the_default_plan(
    agent_client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    project = _add_project(db, owner)
    materialize_with_costs(project)
    token, session = mint_turn(db, owner, project)
    _write_tracker(project, session.id, sectors=["heating"])

    response = agent_client.get(
        f"{AGENT_PREFIX}/figures/assumptions/catalogue",
        params={"horizons": [2030]},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["horizons"] == [2030]
    assert body["source"] == "technology-data v0.15.0 (archive)"
    plan = body["default_plan"]
    assert plan["technologies"] == [
        "onwind",
        "solar",
        "CCGT",
        "battery inverter",
        "battery storage",
        "central air-sourced heat pump",
    ]
    assert [g["label"] for g in plan["groups"]] == ["Power", "Heat"]
    assert plan["efficiency_kinds"] == {"central air-sourced heat pump": "cop"}
    rows = {r["id"]: r for r in body["catalogue"]}
    assert "efficiency" not in rows["onwind"]["provides"]
    assert rows["biomass-to-methanol"]["side_products"] == ["electricity", "heat"]


def test_assumptions_catalogue_without_a_checkout_is_409(
    agent_client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    project = _add_project(db, owner)
    token, _session = mint_turn(db, owner, project)

    response = agent_client.get(
        f"{AGENT_PREFIX}/figures/assumptions/catalogue",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 409


def test_assumptions_figure_draws_a_posted_plan_and_notes_what_it_dropped(
    agent_client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    project = _add_project(db, owner)
    materialize_with_costs(project)
    token, session = mint_turn(db, owner, project)

    response = agent_client.post(
        f"{AGENT_PREFIX}/figures/assumptions",
        json={
            "plan": {
                "technologies": ["onwind", "warp drive", "biomass-to-methanol"],
                "groups": [{"label": "Wind", "technologies": ["onwind"]}],
                "side_products": {"biomass-to-methanol": ["heat"]},
                "plain_summary": "wind and a fuel",
            }
        },
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["technologies"] == ["onwind", "biomass-to-methanol"]
    assert [g["label"] for g in body["plan"]["groups"]] == ["Wind", "Other"]
    assert body["plan"]["plain_summary"] == "wind and a fuel"
    assert body["notes"] == ["Dropped technologies the cost data lacks: warp drive"]
    assert "Wind, Other blocks" in body["caption"]
    stored = json.loads(figure_path(project, session.id, body["figure_id"]).read_text())
    hollow = [s for s in stored["option"]["series"] if s.get("symbol") == "emptyCircle"]
    assert [(s["name"], s["data"][0]["name"]) for s in hollow] == [
        ("biomass-to-methanol", "heat")
    ]


def test_assumptions_figure_ignores_the_plan_when_technologies_are_explicit(
    agent_client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    project = _add_project(db, owner)
    materialize_with_costs(project)
    token, _session = mint_turn(db, owner, project)

    response = agent_client.post(
        f"{AGENT_PREFIX}/figures/assumptions",
        json={
            "technologies": ["CCGT"],
            "plan": {"technologies": ["onwind"], "plain_summary": "wind"},
        },
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["technologies"] == ["CCGT"]
    assert body["plan"]["plain_summary"] == ""
    assert body["notes"] == []


def test_assumptions_figure_follows_the_trackers_sectors_and_changed_values(
    agent_client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    project = _add_project(db, owner)
    materialize_with_costs(project)
    token, session = mint_turn(db, owner, project)
    _write_tracker(
        project,
        session.id,
        sectors=["heating"],
        assumptions=["onwind investment 1200 EUR/kW (2030)", "make it cheap"],
    )

    response = agent_client.post(
        f"{AGENT_PREFIX}/figures/assumptions",
        json={},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["technologies"][-1] == "central air-sourced heat pump"
    assert [g["label"] for g in body["plan"]["groups"]] == ["Power", "Heat"]
    assert body["numbers"]["2030"]["onwind"]["capex_eur_per_kw"] == 1200
    assert len(body["notes"]) == 1
    assert body["notes"][0].startswith("Ignored assumption 'make it cheap'")
    stored = json.loads(figure_path(project, session.id, body["figure_id"]).read_text())
    series = stored["option"]["series"]
    bars = next(s for s in series if s["type"] == "bar")
    onwind = next(d for d in bars["data"] if d["name"] == "onwind")
    assert onwind["value"] == 1200
    assert onwind["detail"].startswith("investment changed by you from 1383.31")
    assert any(s["name"] == "sectors" for s in series)
    cops = [
        s
        for s in series
        if s["type"] == "scatter" and s["data"] and s["data"][0]["name"] == "cop"
    ]
    assert len(cops) == 1

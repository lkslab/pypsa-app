"""Custom figure bundles: `.pypsa-app/figures/<id>/` dirs with `figure.json`,
`generate.py` and `meta.json`, written and validated only by the api.

Exercises both the service functions directly against a tmp project (no
workflow clone needed, unlike a bundle run) and the back-channel HTTP routes a
turn calls through.
"""

import json
import shutil
import uuid
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.kernel.workdir import (
    app_dir,
    project_dir,
    write_project_figure_bundle,
)
from pypsa_app.backend.models import (
    Project,
    ProjectMember,
    ProjectRole,
    User,
    UserStatus,
)
from pypsa_app.backend.services.figures.bundles import (
    FigureBundleError,
    FigureMeta,
    FigureNotFoundError,
    create_bundle,
    figure_directive,
    read_bundle,
    replace_figure_json,
)
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.helpers.agent import mint_turn
from tests.helpers.networks import add_network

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

SCRIPT = "print('hello')\n"


# ---------------------------------------------------------------------------
# Service functions, direct
# ---------------------------------------------------------------------------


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


def add_user(db: Session) -> User:
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", status=UserStatus.ACTIVE)
    db.add(user)
    db.commit()
    return user


def add_project(db: Session, owner: User) -> Project:
    project = Project(name="p")
    project.members.append(ProjectMember(user_id=owner.id, role=ProjectRole.OWNER))
    db.add(project)
    db.commit()
    return project


def _meta(**overrides: object) -> FigureMeta:
    defaults: dict[str, object] = {"title": "Chart", "networks": "custom"}
    defaults.update(overrides)
    return FigureMeta(**defaults)


def test_create_bundle_writes_the_three_files(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)

    figure_id = create_bundle(
        project, figure_json=VALID_FIGURE_JSON, script=SCRIPT, meta=_meta()
    )

    bundle_dir = app_dir(project) / "figures" / figure_id
    assert (bundle_dir / "figure.json").read_bytes() == VALID_FIGURE_JSON
    assert (bundle_dir / "generate.py").read_text() == SCRIPT
    meta = json.loads((bundle_dir / "meta.json").read_bytes())
    assert meta["title"] == "Chart"
    assert meta["networks"] == "custom"
    assert meta["created_at"] == meta["updated_at"]


def test_create_bundle_meta_carries_session_id(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session_id = uuid.uuid4()

    figure_id = create_bundle(
        project,
        figure_json=VALID_FIGURE_JSON,
        script=SCRIPT,
        meta=_meta(session_id=session_id),
    )

    bundle = read_bundle(project, figure_id)
    assert bundle.meta.session_id == session_id


def test_create_bundle_with_invalid_json_is_a_bundle_error_and_leaves_no_directory(
    db: Session,
) -> None:
    user = add_user(db)
    project = add_project(db, user)

    with pytest.raises(FigureBundleError, match="backgroundColor"):
        create_bundle(
            project, figure_json=INVALID_FIGURE_JSON, script=SCRIPT, meta=_meta()
        )

    figures_dir = app_dir(project) / "figures"
    assert not figures_dir.exists() or list(figures_dir.iterdir()) == []


def test_read_bundle_of_an_unknown_id_is_figure_not_found(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)

    with pytest.raises(FigureNotFoundError):
        read_bundle(project, uuid.uuid4().hex)


def test_replace_figure_json_bumps_updated_at_and_keeps_the_script(
    db: Session,
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    figure_id = create_bundle(
        project, figure_json=VALID_FIGURE_JSON, script=SCRIPT, meta=_meta()
    )
    before = read_bundle(project, figure_id)

    updated = replace_figure_json(project, figure_id, OTHER_VALID_FIGURE_JSON)

    assert updated.updated_at > before.meta.updated_at
    assert updated.created_at == before.meta.created_at
    after = read_bundle(project, figure_id)
    assert after.script == SCRIPT
    bundle_dir = app_dir(project) / "figures" / figure_id
    assert (bundle_dir / "figure.json").read_bytes() == OTHER_VALID_FIGURE_JSON


def test_write_bundle_restores_the_old_dir_when_the_swap_fails(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A crash between the two renames of a replace must not lose the bundle:
    the old dir is moved back rather than left stranded."""
    user = add_user(db)
    project = add_project(db, user)
    figure_id = create_bundle(
        project, figure_json=VALID_FIGURE_JSON, script=SCRIPT, meta=_meta()
    )
    bundle_dir = app_dir(project) / "figures" / figure_id

    original_replace = Path.replace
    call_count = 0

    def failing_second_replace(self: Path, target: str | Path) -> Path:
        nonlocal call_count
        call_count += 1
        # The first call in the swap moves the live bundle dir aside (`dest`
        # -> `old`). The second is the new dir landing (`tmp` -> `dest`),
        # which is the one this test fails to reproduce the mid-swap crash.
        if call_count == 2:
            msg = "simulated rename failure"
            raise OSError(msg)
        return original_replace(self, target)

    monkeypatch.setattr(Path, "replace", failing_second_replace)

    with pytest.raises(OSError, match="simulated rename failure"):
        write_project_figure_bundle(
            project, figure_id, {"figure.json": OTHER_VALID_FIGURE_JSON}
        )

    assert (bundle_dir / "figure.json").read_bytes() == VALID_FIGURE_JSON
    figures_dir = app_dir(project) / "figures"
    assert [p.name for p in figures_dir.iterdir()] == [figure_id]


def test_replace_figure_json_of_an_unknown_id_is_figure_not_found(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)

    with pytest.raises(FigureNotFoundError):
        replace_figure_json(project, uuid.uuid4().hex, VALID_FIGURE_JSON)


def test_replace_figure_json_with_invalid_json_leaves_the_bundle_untouched(
    db: Session,
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    figure_id = create_bundle(
        project, figure_json=VALID_FIGURE_JSON, script=SCRIPT, meta=_meta()
    )

    with pytest.raises(FigureBundleError):
        replace_figure_json(project, figure_id, INVALID_FIGURE_JSON)

    bundle = read_bundle(project, figure_id)
    assert bundle.script == SCRIPT
    bundle_dir = app_dir(project) / "figures" / figure_id
    assert (bundle_dir / "figure.json").read_bytes() == VALID_FIGURE_JSON


def test_figure_directive() -> None:
    assert figure_directive("abc123") == '::figure{id="abc123"}'


# ---------------------------------------------------------------------------
# Back channel, over HTTP
# ---------------------------------------------------------------------------


def _create(
    agent_client: TestClient,
    token: str,
    *,
    figure_json: bytes = VALID_FIGURE_JSON,
    script: str = SCRIPT,
    title: str = "Chart",
    networks: list[str] | None = None,
):
    meta = {"title": title, "networks": networks or []}
    return agent_client.post(
        f"{AGENT_PREFIX}/project-figures",
        files={"file": ("figure.json", figure_json, "application/json")},
        data={"script": script, "meta": json.dumps(meta)},
        headers={"Authorization": f"Bearer {token}"},
    )


def test_post_project_figures_writes_a_bundle_readable_by_get(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    token, session = mint_turn(db, user, project)

    r = _create(agent_client, token)

    assert r.status_code == 201, r.text
    body = r.json()
    assert body["project_id"] == str(project.id)
    assert body["title"] == "Chart"
    assert body["directive"] == f'::figure{{id="{body["figure_id"]}"}}'

    got = agent_client.get(
        f"{AGENT_PREFIX}/project-figures/{body['figure_id']}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert got.status_code == 200, got.text
    detail = got.json()
    assert detail["script"] == SCRIPT
    assert detail["meta"]["title"] == "Chart"
    assert detail["meta"]["networks"] == "custom"
    assert detail["meta"]["session_id"] == str(session.id)


def test_post_project_figures_with_a_network_from_another_project_is_404(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    other_project = add_project(db, user)
    foreign_network = add_network(other_project)
    token, _session = mint_turn(db, user, project)

    r = _create(agent_client, token, networks=[foreign_network])

    assert r.status_code == 404
    assert r.json()["detail"] == "Network not found"


def test_post_project_figures_with_a_network_in_project_stores_it(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    network = add_network(project)
    token, _session = mint_turn(db, user, project)

    r = _create(agent_client, token, networks=[network])

    assert r.status_code == 201, r.text
    figure_id = r.json()["figure_id"]
    got = agent_client.get(
        f"{AGENT_PREFIX}/project-figures/{figure_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert got.json()["meta"]["networks"] == [{"path": network, "missing": False}]


def test_a_figure_citing_a_deleted_upload_reports_it_missing(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    network = add_network(project)
    token, _session = mint_turn(db, user, project)
    figure_id = _create(agent_client, token, networks=[network]).json()["figure_id"]

    shutil.rmtree(project_dir(project) / network)

    got = agent_client.get(
        f"{AGENT_PREFIX}/project-figures/{figure_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert got.json()["meta"]["networks"] == [{"path": network, "missing": True}]


def test_post_project_figures_with_invalid_json_is_422_with_findings(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    token, _session = mint_turn(db, user, project)

    r = _create(agent_client, token, figure_json=INVALID_FIGURE_JSON)

    assert r.status_code == 422
    assert "backgroundColor" in r.json()["detail"]


def test_post_project_figures_with_malformed_meta_json_is_422(
    agent_client: TestClient, db: Session
) -> None:
    """A `meta` field that isn't valid JSON, or doesn't match
    `AgentFigureBundleCreate`, is a 422 like any other bad request body -- not
    an uncaught `ValidationError` bubbling up as a 500."""
    user = add_user(db)
    project = add_project(db, user)
    token, _session = mint_turn(db, user, project)

    r = agent_client.post(
        f"{AGENT_PREFIX}/project-figures",
        files={"file": ("figure.json", VALID_FIGURE_JSON, "application/json")},
        data={"script": SCRIPT, "meta": "not-json"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 422, r.text


def test_put_project_figures_replaces_figure_json_and_keeps_script(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    token, _session = mint_turn(db, user, project)
    figure_id = _create(agent_client, token).json()["figure_id"]

    r = agent_client.put(
        f"{AGENT_PREFIX}/project-figures/{figure_id}",
        files={"file": ("figure.json", OTHER_VALID_FIGURE_JSON, "application/json")},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 200, r.text
    assert r.json()["figure_id"] == figure_id

    detail = agent_client.get(
        f"{AGENT_PREFIX}/project-figures/{figure_id}",
        headers={"Authorization": f"Bearer {token}"},
    ).json()
    assert detail["script"] == SCRIPT


def test_get_project_figures_of_unknown_id_is_404(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    token, _session = mint_turn(db, user, project)

    r = agent_client.get(
        f"{AGENT_PREFIX}/project-figures/{uuid.uuid4().hex}",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert r.status_code == 404


def test_post_project_figures_stores_the_canonical_path_once(
    agent_client: TestClient, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    network = add_network(project)
    token, _session = mint_turn(db, user, project)

    r = _create(agent_client, token, networks=[f"./{network}", network])

    assert r.status_code == 201, r.text
    got = agent_client.get(
        f"{AGENT_PREFIX}/project-figures/{r.json()['figure_id']}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert got.json()["meta"]["networks"] == [{"path": network, "missing": False}]

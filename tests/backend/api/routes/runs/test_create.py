"""Run routes: creation, backend allowlist, callbacks, layout and snakemake args."""

import shutil
import uuid
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.bucket.client import BucketUnavailableError
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    BackendType,
    ComputeBackendRow,
    Job,
    Project,
    ProjectRole,
    Run,
    User,
)
from pypsa_app.backend.services.metering import update_wallet
from pypsa_app.backend.workdir.paths import project_dir
from tests.backend.api.routes.runs.helpers import (
    _add_hpc_backend,
    add_local_backend,
    add_pinned_project,
    add_run,
)
from tests.support.git import mark_checkout
from tests.support.settings import settings_override
from tests.support.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    authenticate_as,
)

JSON = {"Accept": "application/json"}


def add_allowlist_row(db: Session, backend: ComputeBackendRow, user: User) -> None:
    backend.allowlist_users.append(user)
    db.commit()


# --- backend allowlist: open by default, restricted once a row exists -----


def test_member_sees_and_uses_an_unrestricted_backend(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    backend = add_local_backend(app, db)
    owner = add_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    member = add_user(db)
    add_member(db, project, member, ProjectRole.EDITOR)
    authenticate_as(app, member)
    client = TestClient(app)

    listing = client.get("/runs/backends")
    assert listing.status_code == 200
    assert [b["id"] for b in listing.json()] == [str(backend.id)]

    res = client.post("/runs/", headers=JSON, json={"project_id": str(project.id)})
    assert res.status_code == 201, res.text


def test_allowlisting_another_user_restricts_the_backend(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """A second, unrestricted backend keeps ``available`` non-empty, so the
    request lands on the specific-backend 403 branch rather than the
    no-backends-at-all 503."""
    backend = add_local_backend(app, db)
    _add_hpc_backend(db)
    owner = add_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    member = add_user(db)
    other = add_user(db)
    add_member(db, project, member, ProjectRole.EDITOR)
    add_allowlist_row(db, backend, other)
    authenticate_as(app, member)
    client = TestClient(app)

    listing = client.get("/runs/backends")
    assert listing.status_code == 200
    assert backend.id not in {uuid.UUID(b["id"]) for b in listing.json()}

    res = client.post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "backend_id": str(backend.id)},
    )
    assert res.status_code == 403
    assert res.json()["detail"] == "You don't have access to the requested backend"


def test_member_on_the_allowlist_sees_and_uses_the_backend(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    backend = add_local_backend(app, db)
    owner = add_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    member = add_user(db)
    add_member(db, project, member, ProjectRole.EDITOR)
    add_allowlist_row(db, backend, member)
    authenticate_as(app, member)
    client = TestClient(app)

    listing = client.get("/runs/backends")
    assert [b["id"] for b in listing.json()] == [str(backend.id)]

    res = client.post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "backend_id": str(backend.id)},
    )
    assert res.status_code == 201, res.text


def test_admin_uses_a_restricted_backend_without_being_allowlisted(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    backend = add_local_backend(app, db)
    other = add_user(db)
    add_allowlist_row(db, backend, other)
    admin = admin_user(db)
    project = add_pinned_project(db, admin, str(tmp_path / "no-such-origin"))
    authenticate_as(app, admin)
    client = TestClient(app)

    listing = client.get("/runs/backends")
    assert [b["id"] for b in listing.json()] == [str(backend.id)]

    res = client.post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "backend_id": str(backend.id)},
    )
    assert res.status_code == 201, res.text


def test_create_with_two_non_local_backends_and_no_pick_is_422(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _add_hpc_backend(db)
    _add_hpc_backend(db)
    admin = admin_user(db)
    project = add_pinned_project(db, admin, str(tmp_path / "no-such-origin"))
    authenticate_as(app, admin)

    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(project.id)}
    )

    assert res.status_code == 422
    assert (
        res.json()["detail"]
        == "A backend is required when multiple backends are available"
    )


def test_inactive_backend_stays_hidden_regardless_of_allowlist(
    app: FastAPI, db: Session
) -> None:
    backend = ComputeBackendRow(name="off", type=BackendType.SLURM_SSH, is_active=False)
    db.add(backend)
    db.commit()
    member = add_user(db)
    add_allowlist_row(db, backend, member)

    authenticate_as(app, member)
    member_listing = TestClient(app).get("/runs/backends")
    assert member_listing.json() == []

    authenticate_as(app, admin_user(db))
    admin_listing = TestClient(app).get("/runs/backends")
    assert admin_listing.json() == []


def test_create_by_viewer_is_403(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    add_local_backend(app, db)
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)

    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(project.id)}
    )

    assert res.status_code == 403


def test_create_by_editor_succeeds(app: FastAPI, db: Session, tmp_path: Path) -> None:
    owner = add_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    add_local_backend(app, db)
    editor = add_user(db)
    add_member(db, project, editor, ProjectRole.EDITOR)
    authenticate_as(app, editor)

    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(project.id)}
    )

    assert res.status_code == 201, res.text
    assert res.json()["effective_role"] == "editor"


def _cold_editor_post(
    app: FastAPI, db: Session, tmp_path: Path
) -> tuple[Project, TestClient]:
    owner = add_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    project.snapshot_version = 3
    db.commit()
    shutil.rmtree(project_dir(project))
    add_local_backend(app, db)
    editor = add_user(db)
    add_member(db, project, editor, ProjectRole.EDITOR)
    authenticate_as(app, editor)
    return project, TestClient(app)


def test_create_accepts_a_cold_workdir_that_has_a_snapshot(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The api rebuilds a cold workdir before it reads the layout and config."""
    ensured: list[uuid.UUID] = []
    holder: list[Project] = []

    def restore(project_id: uuid.UUID) -> None:
        ensured.append(project_id)
        mark_checkout(project_dir(holder[0]))

    monkeypatch.setattr(
        "pypsa_app.backend.services.runs.dispatch.ensure_current", restore
    )
    project, client = _cold_editor_post(app, db, tmp_path)
    holder.append(project)

    res = client.post("/runs/", headers=JSON, json={"project_id": str(project.id)})

    assert res.status_code == 201, res.text
    assert ensured == [project.id]


def test_create_refuses_when_ensure_current_leaves_the_workdir_cold(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ensure_current may return without restoring, e.g. while another run is live."""
    monkeypatch.setattr(
        "pypsa_app.backend.services.runs.dispatch.ensure_current", lambda _id: None
    )
    project, client = _cold_editor_post(app, db, tmp_path)

    res = client.post("/runs/", headers=JSON, json={"project_id": str(project.id)})

    assert res.status_code == 409, res.text
    assert res.json()["code"] == "workflow_not_ready"


def test_create_answers_503_when_the_workdir_cannot_be_restored(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_id: uuid.UUID) -> None:
        raise BucketUnavailableError("bucket down")

    monkeypatch.setattr("pypsa_app.backend.services.runs.dispatch.ensure_current", fail)
    project, client = _cold_editor_post(app, db, tmp_path)

    res = client.post("/runs/", headers=JSON, json={"project_id": str(project.id)})

    assert res.status_code == 503, res.text


def test_create_refuses_a_cold_workdir_without_a_snapshot(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    owner = add_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    shutil.rmtree(project_dir(project))
    add_local_backend(app, db)
    editor = add_user(db)
    add_member(db, project, editor, ProjectRole.EDITOR)
    authenticate_as(app, editor)

    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(project.id)}
    )

    assert res.status_code == 409, res.text
    assert res.json()["code"] == "workflow_not_ready"


def test_create_is_refused_while_an_earlier_run_is_unpublished(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    owner = add_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    add_local_backend(app, db)
    pending = add_run(db, project)
    pending.published = False
    editor = add_user(db)
    add_member(db, project, editor, ProjectRole.EDITOR)
    authenticate_as(app, editor)

    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(project.id)}
    )

    assert res.status_code == 409
    assert res.json()["code"] == "publish_pending"
    assert res.json()["run_id"] == str(pending.id)
    assert db.scalar(select(Run).where(Run.id != pending.id)) is None


def test_create_stores_and_echoes_pull(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    owner = add_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    add_local_backend(app, db)
    editor = add_user(db)
    add_member(db, project, editor, ProjectRole.EDITOR)
    authenticate_as(app, editor)

    res = TestClient(app).post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "pull": ["results/**", "logs/**"]},
    )

    assert res.status_code == 201, res.text
    body = res.json()
    assert body["pull"] == ["results/**", "logs/**"]

    with new_session() as session:
        row = session.get(Run, uuid.UUID(body["id"]))
        assert row is not None
        assert row.pull == ["results/**", "logs/**"]


def test_create_with_a_callback_host_outside_the_allowed_domains_is_422(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    settings_override(mode="server", callback_url_allowed_domains="example.com")
    owner = admin_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    add_local_backend(app, db)

    res = TestClient(app).post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "callback_url": "https://evil.test/x"},
    )

    assert res.status_code == 422
    assert res.json()["detail"] == (
        "callback_url host 'evil.test' is not in the allowed domains"
    )
    assert db.scalar(select(Run)) is None


def test_create_with_a_callback_while_callbacks_are_disabled_is_422(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    settings_override(mode="server", callback_url_allowed_domains="")
    owner = admin_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    add_local_backend(app, db)

    res = TestClient(app).post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "callback_url": "https://example.com/x"},
    )

    assert res.status_code == 422
    assert res.json()["detail"] == "Callbacks are not enabled on this server"


def test_the_run_detail_redacts_the_callback_url(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    run.callback_url = "https://hooks.example.com/secret/token?k=v"
    db.commit()

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 200
    assert res.json()["callback_url"] == "https://hooks.example.com/***"


def _layout_project(
    app: FastAPI, db: Session, tmp_path: Path, layout: str | None
) -> tuple[Project, TestClient]:
    owner = add_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    if layout is not None:
        (project_dir(project) / "workdir-layout.yaml").write_text(layout)
    add_local_backend(app, db)
    editor = add_user(db)
    add_member(db, project, editor, ProjectRole.EDITOR)
    authenticate_as(app, editor)
    return project, TestClient(app)


def _stored_run(run_id: str) -> Run:
    with new_session() as session:
        row = session.get(Run, uuid.UUID(run_id))
        assert row is not None
        session.expunge(row)
        return row


def test_create_stores_the_workflows_declared_layout(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    project, client = _layout_project(
        app, db, tmp_path, "pull: [results/**]\nkeep: [/resources/]\n"
    )

    res = client.post("/runs/", headers=JSON, json={"project_id": str(project.id)})

    assert res.status_code == 201, res.text
    body = res.json()
    assert body["pull"] == ["results/**"]
    assert body["keep"] == ["/resources/"]
    row = _stored_run(body["id"])
    assert row.pull == ["results/**"]
    assert row.keep == ["/resources/"]


def test_request_pull_overrides_the_file_but_keep_still_comes_from_it(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    project, client = _layout_project(
        app, db, tmp_path, "pull: [results/**]\nkeep: [/resources/]\n"
    )

    res = client.post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "pull": ["logs/**"]},
    )

    assert res.status_code == 201, res.text
    assert res.json()["pull"] == ["logs/**"]
    assert res.json()["keep"] == ["/resources/"]


def test_create_without_a_layout_file_pulls_everything_and_keeps_nothing(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    project, client = _layout_project(app, db, tmp_path, None)

    res = client.post("/runs/", headers=JSON, json={"project_id": str(project.id)})

    assert res.status_code == 201, res.text
    assert res.json()["pull"] is None
    assert res.json()["keep"] == []
    assert _stored_run(res.json()["id"]).pull is None


@pytest.mark.parametrize(
    ("layout", "fragment"),
    [
        ("pull: [unclosed", "not valid YAML"),
        ("pul: [a]\n", "unknown key 'pul'"),
        ("keep: results\n", "'keep' must be a list of strings"),
    ],
)
def test_malformed_layout_is_422_and_leaves_no_run_behind(
    app: FastAPI, db: Session, tmp_path: Path, layout: str, fragment: str
) -> None:
    project, client = _layout_project(app, db, tmp_path, layout)

    res = client.post("/runs/", headers=JSON, json={"project_id": str(project.id)})

    assert res.status_code == 422, res.text
    assert res.json()["detail"].startswith("workdir-layout.yaml")
    assert fragment in res.json()["detail"]
    assert str(tmp_path) not in res.json()["detail"]
    db.expire_all()
    assert db.scalars(select(Run).where(Run.project_id == project.id)).all() == []


@pytest.mark.parametrize(
    ("args", "named"),
    [
        (["--unlock"], ["--unlock"]),
        (["-n"], ["--dry-run"]),
        (["-pn"], ["--dry-run"]),
        (["--profile", "x"], ["--profile", "compute backend"]),
        (["--configfile", "x.yaml"], ["--configfile", "set by the run request"]),
    ],
)
def test_refused_snakemake_arg_is_422_and_leaves_no_run_behind(
    app: FastAPI,
    db: Session,
    tmp_path: Path,
    args: list[str],
    named: list[str],
) -> None:
    project, client = _layout_project(app, db, tmp_path, "pull: []\n")
    res = client.post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "snakemake_args": args},
    )

    assert res.status_code == 422, res.text
    for fragment in named:
        assert fragment in res.json()["detail"]
    db.expire_all()
    assert db.scalars(select(Run).where(Run.project_id == project.id)).all() == []
    assert db.scalars(select(Job)).all() == []


@pytest.mark.parametrize(
    "args",
    [
        ["--set-resources", "a:mem=1", "--set-resources", "b:mem=2"],
        ["--cores", "2", "--forceall"],
        ["--config", "a=1", "--cores", "4"],
    ],
)
def test_allowed_snakemake_args_are_accepted_and_stored_raw(
    app: FastAPI, db: Session, tmp_path: Path, args: list[str]
) -> None:
    project, client = _layout_project(app, db, tmp_path, "pull: []\n")

    res = client.post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "snakemake_args": args},
    )

    assert res.status_code == 201, res.text
    assert _stored_run(res.json()["id"]).snakemake_args == args


def test_create_in_unknown_project_is_404(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db))

    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(uuid.uuid4())}
    )

    assert res.status_code == 404


# --- a backend that cannot be built refuses at request time --------


def add_slurm_ssh_backend(db: Session) -> ComputeBackendRow:
    """An active row added straight to the DB, bypassing ``sync_backends``: no
    backends file declares it, so ``compute_backend_for`` cannot build it.
    """
    b = ComputeBackendRow(name="cluster", type=BackendType.SLURM_SSH, is_active=True)
    db.add(b)
    db.commit()
    return b


def test_create_on_a_backend_it_cannot_build_is_503(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    owner = admin_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    backend = add_slurm_ssh_backend(db)

    res = TestClient(app).post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "backend_id": str(backend.id)},
    )

    assert res.status_code == 503
    assert (
        res.json()["detail"] == "backend 'cluster' is not declared in the backends file"
    )
    with new_session() as session:
        row = session.scalar(select(Run).where(Run.backend_id == backend.id))
        assert row is None


# --- the budget gate -------------------------------------------------------


def _gated_run(app: FastAPI, db: Session, tmp_path: Path, **settings: object):
    settings_override(mode="server", **settings)
    add_local_backend(app, db)
    user = add_user(db)
    project = add_pinned_project(db, user, str(tmp_path / "no-such-origin"))
    add_member(db, project, user, ProjectRole.EDITOR)
    authenticate_as(app, user)
    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(project.id)}
    )
    return user, res


def test_a_hard_wallet_at_zero_is_refused_with_402(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _, res = _gated_run(app, db, tmp_path, billing_enabled=True)
    assert res.status_code == 402, res.text
    assert res.json()["code"] == "budget_exhausted"
    assert "0" in res.json()["detail"]
    assert "balance" in res.json()["detail"]
    assert db.scalar(select(Run.id)) is None


def test_a_soft_wallet_at_zero_dispatches(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    settings_override(mode="server", billing_enabled=True)
    add_local_backend(app, db)
    user = add_user(db)
    update_wallet(db, user.id, {"hard_limit": False})
    project = add_pinned_project(db, user, str(tmp_path / "no-such-origin"))
    add_member(db, project, user, ProjectRole.EDITOR)
    authenticate_as(app, user)
    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(project.id)}
    )
    assert res.status_code == 201, res.text


def test_a_run_dispatches_with_gating_off(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _, res = _gated_run(app, db, tmp_path, billing_enabled=False)
    assert res.status_code == 201, res.text

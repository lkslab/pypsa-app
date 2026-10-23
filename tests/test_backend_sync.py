"""Startup backend-sync (`sync_backends`, `load_configured_backends`), plus
dispatch by type (`compute_backend_for`).

Boot does not probe any compute backend. `/health`'s `checks["exec_host"]`
(`tests/test_health.py`) asks the exec host itself, outside this module.

The lifespan assertion (a real `create_app` run syncing the rows) lives in
`test_run_reconcile.py`, extending its existing lifespan test.
"""

import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.models import BackendType, ComputeBackendRow
from pypsa_app.backend.services.runs.access import default_backend
from pypsa_app.backend.services.runs.backend_sync import (
    LOCAL_BACKEND_NAME,
    is_local_backend,
    load_configured_backends,
    sync_backends,
)
from pypsa_app.backend.services.runs.backends_file import (
    LocalBackendSpec,
    SlurmSshBackendSpec,
)
from pypsa_app.backend.services.runs.compute import compute_backend_for
from pypsa_app.backend.services.runs.compute.local import LocalComputeBackend
from pypsa_app.backend.services.runs.compute.slurm_ssh import SlurmSshComputeBackend
from pypsa_app.backend.settings import settings


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory()


def add_backend(
    db: Session,
    name: str,
    *,
    type_: BackendType = BackendType.LOCAL,
    is_active: bool = True,
) -> ComputeBackendRow:
    backend = ComputeBackendRow(name=name, type=type_, is_active=is_active)
    db.add(backend)
    db.commit()
    return backend


def slurm_spec(name: str = "cluster") -> SlurmSshBackendSpec:
    return SlurmSshBackendSpec(
        name=name,
        type="slurm-ssh",
        host="cluster.invalid",
        user="runner",
        key_path="/keys/id_ed25519",
        known_hosts="/keys/known_hosts",
        remote_root="/scratch/pypsa-app",
    )


# --- sync_backends -----------------------------------------------------------


def test_sync_backends_carries_the_default_flag_both_ways(
    app: FastAPI, db: Session
) -> None:
    plain = slurm_spec("plain")
    flagged = slurm_spec("flagged")
    flagged.default = True

    rows = {r.name: r for r in sync_backends(db, [plain, flagged])}
    assert (rows["plain"].is_default, rows["flagged"].is_default) == (False, True)

    plain.default, flagged.default = True, False
    rows = {r.name: r for r in sync_backends(db, [plain, flagged])}
    assert (rows["plain"].is_default, rows["flagged"].is_default) == (True, False)


def test_default_backend_prefers_the_flagged_row_over_the_sentinel(
    app: FastAPI, db: Session
) -> None:
    local = add_backend(db, LOCAL_BACKEND_NAME)
    a = add_backend(db, "a", type_=BackendType.SLURM_SSH)
    b = add_backend(db, "b", type_=BackendType.SLURM_SSH)

    assert default_backend([local, a, b]) is local
    b.is_default = True
    assert default_backend([local, a, b]) is b
    assert default_backend([local, a]) is local
    assert default_backend([a, b]) is b
    assert default_backend([a]) is a


def test_sync_backends_inserts_the_local_spec(app: FastAPI, db: Session) -> None:
    rows = sync_backends(db, [LocalBackendSpec()])

    assert [r.name for r in rows] == [LOCAL_BACKEND_NAME]
    assert rows[0].type == BackendType.LOCAL
    assert rows[0].is_active is True


def test_sync_backends_inserts_a_slurm_ssh_spec(app: FastAPI, db: Session) -> None:
    rows = sync_backends(db, [slurm_spec()])

    assert [r.name for r in rows] == ["cluster"]
    assert rows[0].type == BackendType.SLURM_SSH
    assert rows[0].is_active is True


def test_sync_backends_deactivates_a_row_no_longer_configured(
    app: FastAPI, db: Session
) -> None:
    add_backend(db, "stale")

    rows = sync_backends(db, [slurm_spec("fresh")])

    by_name = {r.name: r for r in rows}
    assert by_name["stale"].is_active is False
    assert by_name["fresh"].is_active is True


def test_sync_backends_reactivates_a_row_configured_again(
    app: FastAPI, db: Session
) -> None:
    add_backend(db, "cluster", is_active=False)

    rows = sync_backends(db, [slurm_spec("cluster")])

    assert rows[0].is_active is True
    assert rows[0].type == BackendType.SLURM_SSH


def test_sync_backends_commits(app: FastAPI, db: Session) -> None:
    sync_backends(db, [slurm_spec("cluster")])

    with_fresh_read = db.scalars(select(ComputeBackendRow)).all()
    assert [r.name for r in with_fresh_read] == ["cluster"]


def test_sync_backends_second_sync_of_local_spec_reuses_the_row(
    app: FastAPI, db: Session
) -> None:
    first = sync_backends(db, [LocalBackendSpec()])
    second = sync_backends(db, [LocalBackendSpec()])

    assert first[0].id == second[0].id
    rows = db.scalars(select(ComputeBackendRow)).all()
    assert len(rows) == 1


# --- is_local_backend ----------------------------------------------------------


def test_is_local_backend_true_only_for_the_local_type(
    app: FastAPI, db: Session
) -> None:
    local = add_backend(db, "local", type_=BackendType.LOCAL)
    slurm = add_backend(db, "slurm", type_=BackendType.SLURM_SSH)

    assert is_local_backend(local) is True
    assert is_local_backend(slurm) is False
    assert is_local_backend(None) is False


# --- compute_backend_for ---------------------------------------------------------


def test_compute_backend_for_local_returns_the_local_adapter() -> None:
    row = ComputeBackendRow(name="local", type=BackendType.LOCAL, is_active=True)

    assert isinstance(compute_backend_for(row), LocalComputeBackend)


def test_compute_backend_for_refuses_an_inactive_row_with_503() -> None:
    row = ComputeBackendRow(name="local", type=BackendType.LOCAL, is_active=False)

    with pytest.raises(UnavailableError, match="inactive") as exc_info:
        compute_backend_for(row)

    assert exc_info.value.status_code == 503


def test_compute_backend_for_slurm_ssh_raises_unavailable_when_not_declared(
    app: FastAPI,
) -> None:
    """`app` (via `app_factory`) points `settings.data_dir` at an empty
    `tmp_path`, so no `backends.yaml` exists and the row's name matches
    nothing.
    """
    row = ComputeBackendRow(name="cluster", type=BackendType.SLURM_SSH, is_active=True)

    with pytest.raises(UnavailableError) as exc_info:
        compute_backend_for(row)

    assert "cluster" in exc_info.value.detail


def test_compute_backend_for_slurm_ssh_returns_the_adapter_when_declared(
    app: FastAPI,
) -> None:
    settings.backends_file_path.write_text("""\
backends:
  - name: cluster
    type: slurm-ssh
    host: cluster.invalid
    user: runner
    key_path: /keys/id_ed25519
    known_hosts: /keys/known_hosts
    remote_root: /scratch/pypsa-app
""")
    row = ComputeBackendRow(name="cluster", type=BackendType.SLURM_SSH, is_active=True)

    backend = compute_backend_for(row)

    assert isinstance(backend, SlurmSshComputeBackend)


# --- load_configured_backends ---------------------------------------------------

_CLUSTER_ENTRY = "- {name: cluster, type: slurm-ssh, host: cluster.invalid}\n"


def test_load_configured_backends_syncs_the_sentinel_and_the_file_in_local_mode(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "mode", "local")
    settings.backends_file_path.write_text("backends:\n" + _CLUSTER_ENTRY)

    rows = load_configured_backends(db)

    by_name = {r.name: r for r in rows}
    assert set(by_name) == {LOCAL_BACKEND_NAME, "cluster"}
    assert all(r.is_active for r in rows)
    assert by_name["cluster"].type == BackendType.SLURM_SSH
    assert by_name[LOCAL_BACKEND_NAME].type == BackendType.LOCAL


def test_load_configured_backends_retires_an_entry_removed_from_the_file(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "mode", "local")
    settings.backends_file_path.write_text("backends:\n" + _CLUSTER_ENTRY)
    load_configured_backends(db)

    settings.backends_file_path.write_text("backends: []\n")
    rows = load_configured_backends(db)

    cluster = next(r for r in rows if r.name == "cluster")
    assert cluster.is_active is False
    with pytest.raises(UnavailableError, match="inactive"):
        compute_backend_for(cluster)


def test_load_configured_backends_has_no_sentinel_without_an_exec_runtime(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "mode", "server")
    monkeypatch.setattr(settings, "exec_runtime", "disabled")

    rows = load_configured_backends(db)

    assert rows == []


def test_load_configured_backends_fails_on_an_explicit_missing_file(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "mode", "server")
    monkeypatch.setattr(settings, "backends_file", "/nowhere/backends.yaml")

    with pytest.raises(UnavailableError, match="does not exist"):
        load_configured_backends(db)

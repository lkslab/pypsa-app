"""Startup backend-sync: the DB half (`sync_backends`) and the registry it
feeds (`BackendRegistry.load`), plus dispatch by type (`compute_backend_for`).

The startup health probe over the registry is `verify_launcher_runtimes`
(`tests/test_spawners.py`); it used to be a separate `probe_backends` pass
here, folded away to stop probing every backend twice at boot.

The lifespan assertion (a real `create_app` run populating
`app.state.backend_registry`) lives in `test_run_reconcile.py`, extending its
existing lifespan test.
"""

import uuid

import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.models import BackendType, SnakedispatchBackend
from pypsa_app.backend.services.runs.backend_registry import (
    LOCAL_BACKEND_NAME,
    BackendRegistry,
    is_local_backend,
    sync_backends,
)
from pypsa_app.backend.services.runs.backends_file import (
    LauncherBackendSpec,
    LocalBackendSpec,
    SlurmSshBackendSpec,
)
from pypsa_app.backend.services.runs.compute import ComputeError, compute_backend_for
from pypsa_app.backend.services.runs.compute.http import HttpComputeBackend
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
    type_: BackendType = BackendType.LAUNCHER,
    url: str | None = "http://one.invalid",
    is_active: bool = True,
) -> SnakedispatchBackend:
    backend = SnakedispatchBackend(name=name, type=type_, url=url, is_active=is_active)
    db.add(backend)
    db.commit()
    return backend


def launcher_spec(
    name: str = "one", url: str = "http://one.invalid"
) -> LauncherBackendSpec:
    return LauncherBackendSpec(name=name, type="launcher", url=url)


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


def test_sync_backends_inserts_a_launcher_spec(app: FastAPI, db: Session) -> None:
    rows = sync_backends(db, [launcher_spec()])

    assert [r.name for r in rows] == ["one"]
    assert rows[0].type == BackendType.LAUNCHER
    assert rows[0].url == "http://one.invalid"
    assert rows[0].is_active is True


def test_sync_backends_inserts_the_local_spec_with_a_null_url(
    app: FastAPI, db: Session
) -> None:
    rows = sync_backends(db, [LocalBackendSpec()])

    assert [r.name for r in rows] == [LOCAL_BACKEND_NAME]
    assert rows[0].type == BackendType.LOCAL
    assert rows[0].url is None
    assert rows[0].is_active is True


def test_sync_backends_inserts_a_slurm_ssh_spec_with_a_null_url(
    app: FastAPI, db: Session
) -> None:
    rows = sync_backends(db, [slurm_spec()])

    assert [r.name for r in rows] == ["cluster"]
    assert rows[0].type == BackendType.SLURM_SSH
    assert rows[0].url is None
    assert rows[0].is_active is True


def test_sync_backends_deactivates_a_row_no_longer_configured(
    app: FastAPI, db: Session
) -> None:
    add_backend(db, "stale", url="http://stale.invalid")

    rows = sync_backends(db, [launcher_spec("fresh", "http://fresh.invalid")])

    by_name = {r.name: r for r in rows}
    assert by_name["stale"].is_active is False
    assert by_name["fresh"].is_active is True


def test_sync_backends_updates_a_changed_url(app: FastAPI, db: Session) -> None:
    add_backend(db, "one", url="http://old.invalid")

    rows = sync_backends(db, [launcher_spec("one", "http://new.invalid")])

    assert [r.name for r in rows] == ["one"]
    assert rows[0].url == "http://new.invalid"
    assert rows[0].is_active is True


def test_sync_backends_commits(app: FastAPI, db: Session) -> None:
    sync_backends(db, [launcher_spec()])

    with_fresh_read = db.scalars(select(SnakedispatchBackend)).all()
    assert [r.name for r in with_fresh_read] == ["one"]


def test_sync_backends_second_sync_of_local_spec_reuses_the_row(
    app: FastAPI, db: Session
) -> None:
    first = sync_backends(db, [LocalBackendSpec()])
    second = sync_backends(db, [LocalBackendSpec()])

    assert first[0].id == second[0].id
    rows = db.scalars(select(SnakedispatchBackend)).all()
    assert len(rows) == 1


# --- is_local_backend ----------------------------------------------------------


def test_is_local_backend_true_only_for_the_local_type(
    app: FastAPI, db: Session
) -> None:
    local = add_backend(db, "local", type_=BackendType.LOCAL, url=None)
    launcher = add_backend(db, "launcher", type_=BackendType.LAUNCHER)
    slurm = add_backend(db, "slurm", type_=BackendType.SLURM_SSH, url=None)

    assert is_local_backend(local) is True
    assert is_local_backend(launcher) is False
    assert is_local_backend(slurm) is False
    assert is_local_backend(None) is False


# --- compute_backend_for ---------------------------------------------------------


def test_compute_backend_for_local_returns_the_local_adapter() -> None:
    row = SnakedispatchBackend(name="local", type=BackendType.LOCAL, url=None)

    assert isinstance(compute_backend_for(row), LocalComputeBackend)


def test_compute_backend_for_launcher_returns_the_http_adapter() -> None:
    row = SnakedispatchBackend(
        name="cluster", type=BackendType.LAUNCHER, url="http://cluster.invalid"
    )

    assert isinstance(compute_backend_for(row), HttpComputeBackend)


def test_compute_backend_for_slurm_ssh_raises_500_when_not_declared(
    app: FastAPI,
) -> None:
    """`app` (via `app_factory`) points `settings.data_dir` at an empty
    `tmp_path`, so no `backends.yaml` exists and the row's name matches
    nothing.
    """
    row = SnakedispatchBackend(name="cluster", type=BackendType.SLURM_SSH, url=None)

    with pytest.raises(ComputeError) as exc_info:
        compute_backend_for(row)

    assert exc_info.value.status_code == 500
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
    row = SnakedispatchBackend(name="cluster", type=BackendType.SLURM_SSH, url=None)

    backend = compute_backend_for(row)

    assert isinstance(backend, SlurmSshComputeBackend)


# --- BackendRegistry.load -------------------------------------------------------


def test_load_registers_only_active_rows(app: FastAPI, db: Session) -> None:
    active = add_backend(db, "active", url="http://active.invalid")
    inactive = add_backend(
        db, "inactive", url="http://inactive.invalid", is_active=False
    )
    registry = BackendRegistry()

    registry.load([active, inactive])

    assert registry.get_backend(active.id) is not None
    assert registry.get_name(active.id) == "active"
    assert registry.get_backend(inactive.id) is None
    assert registry.get_name(inactive.id) is None


def test_load_raises_for_a_slurm_ssh_row_not_declared_in_the_backends_file(
    app: FastAPI, db: Session
) -> None:
    """Every active row `sync_backends` produces matches a current backends
    file entry by construction, so a mismatch here is a misconfiguration
    (the file changed since the last sync), not the old no-adapter-yet case
    (`compute_backend_for` raises 500, not 501) -- `register` re-raises it
    rather than silently skipping the row.
    """
    slurm = add_backend(db, "cluster", type_=BackendType.SLURM_SSH, url=None)
    registry = BackendRegistry()

    with pytest.raises(ComputeError) as exc_info:
        registry.load([slurm])

    assert exc_info.value.status_code == 500
    assert registry.get_backend(slurm.id) is None


def test_load_registers_a_slurm_ssh_row_declared_in_the_backends_file(
    app: FastAPI, db: Session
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
    slurm = add_backend(db, "cluster", type_=BackendType.SLURM_SSH, url=None)
    registry = BackendRegistry()

    registry.load([slurm])

    assert isinstance(registry.get_backend(slurm.id), SlurmSshComputeBackend)


def test_load_raises_for_a_launcher_row_with_no_url(app: FastAPI, db: Session) -> None:
    broken = add_backend(db, "cluster", type_=BackendType.LAUNCHER, url=None)
    registry = BackendRegistry()

    with pytest.raises(ComputeError) as exc_info:
        registry.load([broken])

    assert exc_info.value.status_code == 500


def test_load_drops_previous_entries(app: FastAPI, db: Session) -> None:
    first = add_backend(db, "first", url="http://first.invalid")
    second = add_backend(db, "second", url="http://second.invalid")
    registry = BackendRegistry()
    registry.load([first])
    assert registry.get_backend(first.id) is not None

    registry.load([second])

    assert registry.get_backend(first.id) is None
    assert registry.get_name(first.id) is None
    assert registry.get_backend(second.id) is not None


def test_load_on_an_unrelated_backend_id_is_a_noop() -> None:
    registry = BackendRegistry()

    registry.load([])

    assert registry.get_backend(uuid.uuid4()) is None

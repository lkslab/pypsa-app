"""Startup backend-sync: the DB half (`sync_backends`) and the registry it
feeds (`BackendRegistry.load`), plus dispatch by type (`compute_backend_for`).

Boot does not probe any compute backend. `/health`'s `checks["runs"]`
(`tests/test_health.py`) reports the resolved run runtime straight from
config, no round trip.

The lifespan assertion (a real `create_app` run populating
`app.state.backend_registry`) lives in `test_run_reconcile.py`, extending its
existing lifespan test.
"""

import uuid

import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.models import BackendType, ComputeBackendRow
from pypsa_app.backend.services.runs.access import default_backend
from pypsa_app.backend.services.runs.backend_registry import (
    LOCAL_BACKEND_NAME,
    BackendRegistry,
    RunsProbe,
    is_local_backend,
    load_configured_backends,
    sync_backends,
)
from pypsa_app.backend.services.runs.backends_file import (
    BackendsFileError,
    LocalBackendSpec,
    SlurmSshBackendSpec,
)
from pypsa_app.backend.services.runs.compute import ComputeError, compute_backend_for
from pypsa_app.backend.services.runs.compute.local import LocalComputeBackend
from pypsa_app.backend.services.runs.compute.slurm_ssh import SlurmSshComputeBackend
from pypsa_app.backend.settings import settings
from tests.helpers.settings import settings_override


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
    row = ComputeBackendRow(name="local", type=BackendType.LOCAL)

    assert isinstance(compute_backend_for(row), LocalComputeBackend)


def test_compute_backend_for_slurm_ssh_raises_500_when_not_declared(
    app: FastAPI,
) -> None:
    """`app` (via `app_factory`) points `settings.data_dir` at an empty
    `tmp_path`, so no `backends.yaml` exists and the row's name matches
    nothing.
    """
    row = ComputeBackendRow(name="cluster", type=BackendType.SLURM_SSH)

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
    row = ComputeBackendRow(name="cluster", type=BackendType.SLURM_SSH)

    backend = compute_backend_for(row)

    assert isinstance(backend, SlurmSshComputeBackend)


# --- load_configured_backends ---------------------------------------------------

_CLUSTER_ENTRY = "- {name: cluster, type: slurm-ssh, host: cluster.invalid}\n"


def test_load_configured_backends_syncs_the_sentinel_and_the_file_in_local_mode(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "mode", "local")
    settings.backends_file_path.write_text("backends:\n" + _CLUSTER_ENTRY)
    registry = BackendRegistry()

    rows = load_configured_backends(db, registry)

    by_name = {r.name: r for r in rows}
    assert set(by_name) == {LOCAL_BACKEND_NAME, "cluster"}
    assert all(r.is_active for r in rows)
    assert isinstance(
        registry.get_backend(by_name["cluster"].id), SlurmSshComputeBackend
    )
    assert registry.get_backend(by_name[LOCAL_BACKEND_NAME].id) is not None


def test_load_configured_backends_retires_an_entry_removed_from_the_file(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "mode", "local")
    settings.backends_file_path.write_text("backends:\n" + _CLUSTER_ENTRY)
    registry = BackendRegistry()
    load_configured_backends(db, registry)

    settings.backends_file_path.write_text("backends: []\n")
    rows = load_configured_backends(db, registry)

    cluster = next(r for r in rows if r.name == "cluster")
    assert cluster.is_active is False
    assert registry.get_backend(cluster.id) is None


def test_load_configured_backends_has_no_sentinel_without_a_run_runtime(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "mode", "server")
    monkeypatch.setattr(settings, "run_runtime", "disabled")

    rows = load_configured_backends(db, BackendRegistry())

    assert rows == []


def test_load_configured_backends_fails_on_an_explicit_missing_file(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "mode", "server")
    monkeypatch.setattr(settings, "backends_file", "/nowhere/backends.yaml")

    with pytest.raises(BackendsFileError, match="does not exist"):
        load_configured_backends(db, BackendRegistry())


# --- BackendRegistry.load -------------------------------------------------------


def test_load_registers_only_active_rows(app: FastAPI, db: Session) -> None:
    active = add_backend(db, "active")
    inactive = add_backend(db, "inactive", is_active=False)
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
    slurm = add_backend(db, "cluster", type_=BackendType.SLURM_SSH)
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
    slurm = add_backend(db, "cluster", type_=BackendType.SLURM_SSH)
    registry = BackendRegistry()

    registry.load([slurm])

    assert isinstance(registry.get_backend(slurm.id), SlurmSshComputeBackend)


def test_load_drops_previous_entries(app: FastAPI, db: Session) -> None:
    first = add_backend(db, "first")
    second = add_backend(db, "second")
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


# --- RunsProbe ---------------------------------------------------------------

SERVER = {
    "mode": "server",
    "database_url": "postgresql://x/y",
    "redis_url": "redis://localhost:6379/0",
}


@pytest.mark.parametrize(
    ("overrides", "check"),
    [
        ({"mode": "local"}, {"status": "healthy", "detail": "unsafe-process"}),
        (SERVER, {"status": "healthy", "detail": "disabled"}),
        (
            SERVER | {"run_runtime": "unsafe-process"},
            {"status": "unconfined", "detail": "unsafe-process"},
        ),
    ],
    ids=["local", "server-default", "server-unsafe-process"],
)
async def test_runs_probe_reports_the_resolved_runtime(
    overrides: dict[str, object], check: dict[str, str]
) -> None:
    settings_override(**overrides)

    assert RunsProbe.name == "runs"
    assert await RunsProbe().check() == check

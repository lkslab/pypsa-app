"""The files door over a real `SlurmSshTransport` on the fake ssh/rsync shims.

Only the cluster is faked: the transport, the compute adapter and the door's
store are the production ones. The manifest is written by `index_source`, as
the worker does at collect.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.database import new_session
from pypsa_app.backend.main import create_app
from pypsa_app.backend.models import BackendType, ComputeBackendRow, Project
from pypsa_app.backend.services.runs import compute
from pypsa_app.backend.services.runs.backends_file import SlurmSshBackendSpec
from pypsa_app.backend.services.runs.compute import slurm_transport
from pypsa_app.backend.services.runs.compute.adapter import slurm_backend
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.manifest import index_source
from pypsa_app.backend.workdir.paths import project_dir, store_dir
from tests.support.flows import create_project_full
from tests.support.settings import settings_override
from tests.support.slurm_shim import write_slurm_shims
from tests.support.worker import IdleWorker

pytestmark = pytest.mark.skipif(
    shutil.which("rsync") is None, reason="rsync is not installed"
)

API = "/api/v1"
JSON = {"Accept": "application/json"}
CONTENT = b"netcdf-ish bytes" * 64
DIGEST = hashlib.sha256(CONTENT).hexdigest()


@pytest.fixture
def cluster(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    shims = write_slurm_shims(tmp_path / "shims")
    monkeypatch.setenv("PATH", f"{shims}:{os.environ['PATH']}")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    remote = tmp_path / "remote"
    remote.mkdir()
    return remote


@pytest.fixture
def client(tmp_path: Path, cluster: Path) -> TestClient:
    settings_override(mode="local", data_dir=str(tmp_path))
    with TestClient(create_app(worker_factory=IdleWorker)) as test_client:
        yield test_client


def _rsync_calls(tmp_path: Path) -> int:
    log = tmp_path / "shims" / "calls.log"
    lines = log.read_text().splitlines() if log.exists() else []
    return sum("rsync --server" in line for line in lines)


def _collect(project_id: str, cluster: Path, spec: SlurmSshBackendSpec) -> None:
    """Put `resources/x.nc` on the project's mirror and index it into the manifest."""
    transport = slurm_transport(spec)
    backend = slurm_backend(transport, spec)
    with new_session() as db:
        project = db.get(Project, uuid.UUID(project_id))
        workdir = project_dir(project)
        mirror = Path(asyncio.run(transport.mirror(str(workdir))))
        (mirror / "resources").mkdir(parents=True)
        (mirror / "resources" / "x.nc").write_bytes(CONTENT)
        asyncio.run(
            index_source(
                backend, workdir, "slurm", None, settings.files_index_hash_budget
            )
        )


def test_remote_file_is_listed_fetched_linked_and_shared_across_projects(
    client: TestClient, cluster: Path, tmp_path: Path
) -> None:
    spec = SlurmSshBackendSpec(
        name="slurm", type="slurm-ssh", host="cluster", user="u",
        remote_root=str(cluster),
    )  # fmt: skip
    with new_session() as db:
        db.add(ComputeBackendRow(name="slurm", type=BackendType.SLURM_SSH))
        db.commit()
    compute.resolver.install(lambda _row: slurm_backend(slurm_transport(spec), spec))
    first = create_project_full(client)
    _collect(first, cluster, spec)

    listing = client.get(
        f"{API}/projects/{first}/workdir", params={"path": "resources"}, headers=JSON
    )
    assert listing.status_code == 200, listing.text
    (entry,) = listing.json()["entries"]
    assert (entry["path"], entry["state"], entry["size"], entry["source"]) == (
        "resources/x.nc",
        "remote",
        len(CONTENT),
        "slurm",
    )
    assert _rsync_calls(tmp_path) == 0

    dl = client.get(f"{API}/projects/{first}/workdir/resources/x.nc", headers=JSON)
    assert dl.status_code == 200, dl.text
    assert dl.content == CONTENT
    obj = store_dir() / "objects" / DIGEST[:2] / DIGEST
    assert obj.read_bytes() == CONTENT
    link = project_dir(Project(id=uuid.UUID(first), name="p")) / "resources/x.nc"
    assert link.is_symlink()
    assert link.resolve() == obj.resolve()
    rsyncs = _rsync_calls(tmp_path)
    assert rsyncs >= 1

    second = create_project_full(client)
    _collect(second, cluster, spec)
    dl2 = client.get(f"{API}/projects/{second}/workdir/resources/x.nc", headers=JSON)
    assert dl2.status_code == 200, dl2.text
    assert dl2.content == CONTENT
    link2 = project_dir(Project(id=uuid.UUID(second), name="p")) / "resources/x.nc"
    assert link2.is_symlink()
    assert link2.resolve() == obj.resolve()
    assert _rsync_calls(tmp_path) == rsyncs

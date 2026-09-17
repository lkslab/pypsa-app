"""Shared network-row and upload/import helpers for network tests."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Network, Project, User
from pypsa_app.backend.services.record import write_network_record
from tests.helpers.waiting import wait_for

if TYPE_CHECKING:
    from pathlib import Path

    import pypsa
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session


def solved(network: pypsa.Network) -> pypsa.Network:
    """Optimize ``network`` with HiGHS in place and return it.

    Asserts the optimize call reaches the optimal termination condition. Drops
    the ``obj`` column pypsa's optimize adds to ``sub_networks``, if present,
    since a record cannot represent it - `write_network_record` would
    otherwise refuse the solved network.
    """
    _status, condition = network.optimize(solver_name="highs")
    assert condition == "optimal", condition
    if "obj" in network.sub_networks.columns:
        network.sub_networks = network.sub_networks.drop(columns=["obj"])
    return network


def add_network(
    db: Session,
    project: Project,
    *,
    user: User | None = None,
    name: str = "net",
    record_path: str | None = None,
    source_run_id: uuid.UUID | None = None,
) -> Network:
    """A committed network row in ``project``, owned by ``user`` (default the
    project's creator).

    ``record_path`` defaults to a fake, nonexistent path; pass a real one for
    tests that exercise on-disk record cleanup.
    """
    network = Network(
        user_id=user.id if user is not None else project.user_id,
        project_id=project.id,
        filename=f"{name}.nc",
        record_path=record_path or f"/nonexistent/{uuid.uuid4()}",
        name=name,
        source_run_id=source_run_id,
    )
    db.add(network)
    db.commit()
    db.refresh(network)
    return network


def write_record_network(network: pypsa.Network, tmp_path: Path) -> uuid.UUID:
    """Write ``network`` as a record under ``tmp_path`` and register it.

    Adds a project and a ``Network`` row owned by the single ``User`` the test
    database seeds, and returns the network id. For tests that want a record on
    disk without an upload/import round trip.
    """
    record_path = tmp_path / "records" / uuid.uuid4().hex
    record_path.parent.mkdir(parents=True, exist_ok=True)
    write_network_record(network, record_path)

    with new_session() as db:
        owner = db.scalars(select(User)).one()
        project = Project(user_id=owner.id, name="p")
        db.add(project)
        db.flush()
        row = Network(
            user_id=owner.id,
            project_id=project.id,
            filename="grid.nc",
            record_path=str(record_path),
        )
        db.add(row)
        db.commit()
        return row.id


def upload(client: TestClient, path: Path, project_id: str | None = None) -> str:
    """Upload ``path`` and return the queued task id.

    Absent ``project_id`` lands in the caller's personal project.
    """
    data = {"project_id": project_id} if project_id is not None else {}
    res = client.post(
        "/networks/",
        files={"file": (path.name, path.read_bytes(), "application/octet-stream")},
        data=data,
    )
    assert res.status_code == 202, res.text
    return res.json()["task_id"]


def await_task(client: TestClient, task_id: str) -> dict:
    """Poll a queued task until it settles, and return its result envelope."""

    def _check() -> dict | None:
        res = client.get(f"/tasks/status/{task_id}")
        assert res.status_code == 200, res.text
        body = res.json()
        if body["state"] in {"SUCCESS", "FAILURE"}:
            return body["result"] or {"status": "error", "error": body["error"]}
        return None

    return wait_for(
        _check, timeout=10.0, interval=0.05, message=f"task {task_id} never finished"
    )


def imported_network(client: TestClient, path: Path) -> dict:
    """Upload ``path``, wait for the import, and return the network resource."""
    result = await_task(client, upload(client, path))
    assert result["status"] == "success", result
    network_id = result["data"]["network_id"]
    res = client.get(f"/networks/{network_id}")
    assert res.status_code == 200, res.text
    return res.json()

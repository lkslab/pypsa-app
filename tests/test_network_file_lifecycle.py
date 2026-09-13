"""record_missing reports the disk, and deleting a network takes its record.

record_missing was a property hardcoded to False while three UI surfaces
rendered warnings off it, so the first test here is the one that was missing.
"""

import shutil
import uuid
from pathlib import Path

import pytest
from fastapi import FastAPI
from sqlalchemy.orm import Session

from pypsa_app.backend.models import Network, Project, User, UserRole, UserStatus
from pypsa_app.backend.services.network_queries import delete_network_and_record
from pypsa_app.backend.settings import settings


@pytest.fixture
def app(app_factory) -> FastAPI:
    """A migrated database, no routers. The shared `db` fixture builds on it."""
    return app_factory()


def make_network(db: Session, record_path: Path) -> Network:
    owner = User(
        username=f"u-{uuid.uuid4().hex[:8]}",
        role=UserRole.MEMBER,
        status=UserStatus.ACTIVE,
    )
    db.add(owner)
    db.flush()
    project = Project(user_id=owner.id, name="p")
    db.add(project)
    db.commit()
    network = Network(
        user_id=owner.id,
        project_id=project.id,
        filename=f"{record_path.name}.nc",
        record_path=str(record_path),
    )
    db.add(network)
    db.commit()
    return network


def test_record_missing_is_false_while_the_record_is_there(
    db: Session, tmp_path: Path, make_record
) -> None:
    path = make_record(tmp_path / "present")

    assert make_network(db, path).record_missing is False


def test_record_missing_turns_true_when_the_record_goes(
    db: Session, tmp_path: Path, make_record
) -> None:
    path = make_record(tmp_path / "vanishing")
    network = make_network(db, path)

    shutil.rmtree(path)

    assert network.record_missing is True


def test_delete_removes_the_row_and_the_record(db: Session, make_record) -> None:
    # An owned record under networks_path, which delete removes.
    path = make_record(settings.networks_path / "doomed")
    network = make_network(db, path)
    network_id = network.id

    message = delete_network_and_record(network, db)

    assert db.get(Network, network_id) is None
    assert not path.exists()
    assert "deleted successfully" in message


def test_delete_survives_a_record_that_is_already_gone(db: Session) -> None:
    path = settings.networks_path / "already-gone"
    network = make_network(db, path)
    network_id = network.id

    message = delete_network_and_record(network, db)

    assert db.get(Network, network_id) is None
    assert "cleanup may be needed" in message


def test_delete_leaves_a_record_outside_the_app_storage_alone(
    db: Session, tmp_path: Path, make_record
) -> None:
    """A record inside a directory the user registered is theirs, not ours."""
    path = make_record(tmp_path / "user-dir" / "record")
    network = make_network(db, path)

    message = delete_network_and_record(network, db)

    assert path.is_dir()
    assert "removed from database" in message

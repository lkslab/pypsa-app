"""file_missing reports the disk, and deleting a network takes its file with it.

file_missing was a property hardcoded to False while three UI surfaces rendered
warnings off it, so the first test here is the one that was missing.
"""

import uuid
from pathlib import Path

import pytest
from fastapi import FastAPI
from sqlalchemy.orm import Session

from pypsa_app.backend.models import Network, User, UserRole
from pypsa_app.backend.services.network import delete_network_and_file
from pypsa_app.backend.settings import settings


@pytest.fixture
def app(app_factory) -> FastAPI:
    """A migrated database, no routers. The shared `db` fixture builds on it."""
    return app_factory()


def make_network(db: Session, file_path: Path) -> Network:
    owner = User(username=f"u-{uuid.uuid4().hex[:8]}", role=UserRole.USER)
    db.add(owner)
    db.commit()
    network = Network(
        user_id=owner.id,
        filename=file_path.name,
        file_path=str(file_path),
    )
    db.add(network)
    db.commit()
    return network


def test_file_missing_is_false_while_the_file_is_there(
    db: Session, tmp_path: Path
) -> None:
    path = tmp_path / "present.nc"
    path.write_bytes(b"not really netcdf")

    assert make_network(db, path).file_missing is False


def test_file_missing_turns_true_when_the_file_goes(
    db: Session, tmp_path: Path
) -> None:
    path = tmp_path / "vanishing.nc"
    path.write_bytes(b"not really netcdf")
    network = make_network(db, path)

    path.unlink()

    assert network.file_missing is True


def test_delete_removes_the_row_and_the_file(db: Session, tmp_path: Path) -> None:
    # An owned file under networks_path, which delete unlinks.
    path = settings.networks_path / "doomed.nc"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"not really netcdf")
    network = make_network(db, path)
    network_id = network.id

    message = delete_network_and_file(network, db)

    assert db.get(Network, network_id) is None
    assert not path.exists()
    assert "deleted successfully" in message


def test_delete_survives_a_file_that_is_already_gone(
    db: Session, tmp_path: Path
) -> None:
    path = settings.networks_path / "already-gone.nc"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"not really netcdf")
    network = make_network(db, path)
    network_id = network.id
    path.unlink()

    message = delete_network_and_file(network, db)

    assert db.get(Network, network_id) is None
    assert "cleanup may be needed" in message

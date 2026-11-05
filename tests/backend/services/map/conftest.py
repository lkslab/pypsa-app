"""Fixtures for the map source tests."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.workdir.record import write_network_record
from tests.backend.services.map.helpers import _catalog_network, _dispatch_network
from tests.support.networks import (
    solved,
)

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def record_path(tmp_path: Path) -> Path:
    path = tmp_path / "record"
    write_network_record(_catalog_network(), path)
    return path


@pytest.fixture
def dispatch_record_path(tmp_path: Path) -> Path:
    path = tmp_path / "dispatch-record"
    write_network_record(solved(_dispatch_network()), path)
    return path

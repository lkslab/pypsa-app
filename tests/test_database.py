"""The database health probe: a `SELECT 1` through `new_session`."""

from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.exc import OperationalError

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend import database
from pypsa_app.backend.database import DatabaseProbe, check_database


@pytest.fixture(autouse=True)
def _isolated_database(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        settings_module.settings, "database_url", f"sqlite:///{tmp_path}/probe.db"
    )


def test_check_database_is_healthy_against_sqlite() -> None:
    assert check_database() == {"status": "healthy", "detail": ""}


async def test_database_probe_reports_the_error_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _raise_new_session() -> Any:
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    monkeypatch.setattr(database, "new_session", _raise_new_session)

    check = await DatabaseProbe().check()

    assert DatabaseProbe.name == "database"
    assert check["status"] == "unhealthy"
    assert "connection refused" in check["detail"]

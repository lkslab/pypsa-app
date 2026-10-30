"""Session-scoped statistics fixtures: each network is solved once."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.recordstats.fixtures import FixtureStore

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


@pytest.fixture(scope="session")
def stats_fixtures(tmp_path_factory: pytest.TempPathFactory) -> Iterator[FixtureStore]:
    """Builds the parity fixtures on first use and keeps them for the session."""
    root: Path = tmp_path_factory.mktemp("statistics-records")
    store = FixtureStore(root)
    yield store
    store.close()

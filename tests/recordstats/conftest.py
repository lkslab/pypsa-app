"""Session-scoped statistics fixtures: each network is solved once per worker."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from tests.recordstats.fixtures import FixtureStore

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence


@pytest.fixture(scope="session")
def stats_fixtures(tmp_path_factory: pytest.TempPathFactory) -> Iterator[FixtureStore]:
    """Builds the parity fixtures on first use and keeps them for the session."""
    root: Path = tmp_path_factory.mktemp("statistics-records")
    store = FixtureStore(root)
    yield store
    store.close()


def require_stats_group(items: Sequence[pytest.Item]) -> None:
    """Refuse a `stats_fixtures` test outside exactly one xdist group.

    xdist joins the names of every group mark on an item into a new group.
    """
    offenders = []
    for item in items:
        if "stats_fixtures" not in getattr(item, "fixturenames", ()):
            continue
        groups = {
            str(mark.args[0]) if mark.args else str(mark.kwargs.get("name"))
            for mark in item.iter_markers("xdist_group")
        }
        if len(groups) != 1:
            offenders.append(f"{item.nodeid} ({', '.join(sorted(groups)) or 'none'})")
    if offenders:
        msg = "stats_fixtures tests need exactly one xdist_group, as group_of(...):\n"
        raise pytest.UsageError(msg + "\n".join(offenders))


def items_under(directory: Path, items: Sequence[pytest.Item]) -> list[pytest.Item]:
    """The items under `directory`, since a conftest hook sees the whole session."""
    return [item for item in items if item.path.is_relative_to(directory)]


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    require_stats_group(items_under(Path(__file__).parent, items))

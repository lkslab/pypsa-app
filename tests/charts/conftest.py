"""Chart tests reuse the session-scoped statistics fixtures and the chart corpus,
and the synthetic run the input maps read."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.corpus.store import corpus_store
from tests.helpers.rundata import write_demo_run
from tests.statistics.conftest import stats_fixtures

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["corpus_store", "demo_run", "stats_fixtures"]


@pytest.fixture(scope="session")
def demo_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The input fixture plus synthetic rasters, plants and a base network
    (`tests/helpers/rundata.py`), written once per session."""
    return write_demo_run(tmp_path_factory.mktemp("demo-run") / "workdir")

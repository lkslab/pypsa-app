"""Chart tests reuse the session-scoped statistics fixtures."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from tests.recordstats.conftest import (
    items_under,
    require_stats_group,
    stats_fixtures,
)

if TYPE_CHECKING:
    import pytest

__all__ = ["stats_fixtures"]


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    require_stats_group(items_under(Path(__file__).parent, items))

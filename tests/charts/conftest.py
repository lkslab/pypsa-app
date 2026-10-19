"""Chart tests reuse the session-scoped statistics fixtures and the chart corpus."""

from __future__ import annotations

from tests.corpus.store import corpus_store
from tests.statistics.conftest import stats_fixtures

__all__ = ["corpus_store", "stats_fixtures"]

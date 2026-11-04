"""Fixtures for the run job tests."""

from __future__ import annotations

import pytest


@pytest.fixture
def app(app_factory):
    """A migrated database plus the admin user; no HTTP router needed."""
    return app_factory()

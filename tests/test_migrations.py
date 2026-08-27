"""Alembic schema checks.

Built-in pytest-alembic checks, re-exported so pytest collects them.
See https://pytest-alembic.readthedocs.io/en/latest/running.html
"""

from pytest_alembic.tests import (  # noqa: F401
    test_model_definitions_match_ddl,
    test_single_head_revision,
    test_upgrade,
)

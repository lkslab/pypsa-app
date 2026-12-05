"""The Postgres leg: each xdist worker owns a database on the session's server."""

import os
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import Engine

from tests.support import backends

pytest_plugins = ["pytester"]

REPO_ROOT = Path(__file__).resolve().parents[2]

_CONFTEST = """
from tests.conftest import (
    pytest_configure,
    pytest_configure_node,
    pytest_unconfigure,
)
from tests.support.worlds import postgres_worker_url
"""

_TEST_MODULE = """
import os
import sqlalchemy as sa

def test_database(postgres_worker_url):
    with sa.create_engine(postgres_worker_url).connect() as conn:
        name = conn.execute(sa.text("select current_database()")).scalar_one()
    with open(os.environ["REPORT_FILE"], "a") as handle:
        handle.write(f"{os.environ['PYTEST_XDIST_WORKER']} {name}\\n")
"""


def test_postgres_leg_runs_on_the_workers_own_database(db_engine: Engine) -> None:
    if db_engine.dialect.name == "sqlite":
        pytest.skip("sqlite leg")
    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    with db_engine.connect() as conn:
        name = conn.execute(sa.text("select current_database()")).scalar_one()
    assert db_engine.dialect.name == "postgresql"
    assert name == f"test_{worker}"


@pytest.mark.skipif(
    not backends.docker_reachable(), reason="needs a docker daemon for the real leg"
)
def test_two_workers_get_different_databases(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key in ("PYPSA_APP_TEST_REDIS", "TEST_POSTGRES_URL", "TEST_REDIS_URL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("PYTHONPATH", str(REPO_ROOT))
    monkeypatch.setenv("PYPSA_APP_TEST_BACKENDS", "postgres")
    monkeypatch.setenv("PYPSA_APP_TEST_REDIS", "fake")
    report = pytester.path / "report.txt"
    monkeypatch.setenv("REPORT_FILE", str(report))
    pytester.makeconftest(_CONFTEST)
    pytester.makepyfile(test_child=_TEST_MODULE)

    result = pytester.runpytest_subprocess(
        "-p", "no:cacheprovider", "-n", "2", "--dist", "each"
    )

    result.assert_outcomes(passed=2)
    seen = dict(line.split() for line in report.read_text().splitlines())
    assert seen == {"gw0": "test_gw0", "gw1": "test_gw1"}
    assert len(set(seen.values())) == 2

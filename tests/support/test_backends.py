"""The session backend set: pins, overrides, the skip summary and the require switch.

Each case runs a child pytest with the root conftest's hooks, so the session
start, the xdist hand-over and the summary line are exercised as a user sees them.
"""

from pathlib import Path

import pytest

from tests.support import backends
from tests.support.backends import Backends, S3Coordinates

pytest_plugins = ["pytester"]

REPO_ROOT = Path(__file__).resolve().parents[2]
S3_URL = "http://GKkey:sec%2Fret@127.0.0.1:3900/?region=garage"

_CONFTEST = """
from tests.conftest import (
    pytest_configure,
    pytest_configure_node,
    pytest_terminal_summary,
    pytest_unconfigure,
)
"""

_TEST_MODULE = """
from tests.support import backends

def test_report():
    import os
    current = backends.current()
    line = (f"BACKENDS pg={current.postgres_url} redis={current.redis_url} "
            f"s3={current.s3_url} "
            f"started={','.join(sorted(current.started))} "
            f"skipped={','.join(sorted(current.skipped))}")
    with open(os.environ["REPORT_FILE"], "a") as handle:
        handle.write(line + "\\n")
"""

_ENV_KEYS = (
    "PYPSA_APP_TEST_BACKENDS",
    "PYPSA_APP_TEST_REDIS",
    "PYPSA_APP_TEST_S3",
    "PYPSA_APP_TEST_REQUIRE_POSTGRES",
    "PYPSA_APP_TEST_REQUIRE_REDIS",
    "PYPSA_APP_TEST_REQUIRE_S3",
    "TEST_POSTGRES_URL",
    "TEST_REDIS_URL",
    "TEST_S3_URL",
    "DOCKER_HOST",
)


def _docker_available() -> bool:
    return backends.docker_reachable()


@pytest.fixture
def child(pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch):
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("PYTHONPATH", str(REPO_ROOT))
    pytester.makeconftest(_CONFTEST)
    pytester.makepyfile(test_child=_TEST_MODULE)

    report = pytester.path / "report.txt"
    monkeypatch.setenv("REPORT_FILE", str(report))

    def run(*args: str, **env: str) -> pytest.RunResult:
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        result = pytester.runpytest_subprocess("-p", "no:cacheprovider", *args)
        result.report = report.read_text().splitlines() if report.exists() else []
        return result

    return run


def test_sqlite_pin_starts_nothing_and_prints_the_summary(child) -> None:
    result = child(PYPSA_APP_TEST_BACKENDS="sqlite")
    result.assert_outcomes(passed=1)
    assert result.report == [
        "BACKENDS pg=None redis=None s3=None started= skipped=postgres,redis,s3"
    ]
    result.stdout.fnmatch_lines(["real backends skipped: postgres, redis, s3 (*"])


_PARAMS_MODULE = """
import os
from tests.support.worlds import engine_params

def test_params():
    legs = [(p.id, bool(p.marks)) for p in engine_params()]
    with open(os.environ["REPORT_FILE"], "a") as handle:
        handle.write(repr(legs) + "\\n")
"""


def test_sqlite_pin_collects_no_postgres_param(child, pytester) -> None:
    pytester.makepyfile(test_params=_PARAMS_MODULE)
    result = child("test_params.py", PYPSA_APP_TEST_BACKENDS="sqlite")
    result.assert_outcomes(passed=1)
    assert result.report == ["[('sqlite', False)]"]


def test_no_daemon_without_pin_keeps_a_skipped_postgres_param(child, pytester) -> None:
    pytester.makepyfile(test_params=_PARAMS_MODULE)
    result = child("test_params.py", DOCKER_HOST="unix:///nonexistent")
    result.assert_outcomes(passed=1)
    assert result.report == ["[('sqlite', False), ('postgres', True)]"]


def test_no_daemon_without_pin_skips_with_the_reason(child) -> None:
    result = child(DOCKER_HOST="unix:///nonexistent")
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(
        ["real backends skipped: postgres, redis, s3 (no docker daemon*"]
    )


def test_require_switch_fails_the_session_without_a_daemon(child) -> None:
    result = child(
        DOCKER_HOST="unix:///nonexistent", PYPSA_APP_TEST_REQUIRE_POSTGRES="1"
    )
    assert result.ret != 0
    result.stderr.fnmatch_lines(["*PYPSA_APP_TEST_REQUIRE_POSTGRES*no docker daemon*"])


def test_a_pin_naming_a_real_leg_implies_require(child) -> None:
    result = child(DOCKER_HOST="unix:///nonexistent", PYPSA_APP_TEST_BACKENDS="both")
    assert result.ret != 0
    result.stderr.fnmatch_lines(["*no docker daemon*"])


def test_url_overrides_start_no_container_and_reach_workers(child) -> None:
    result = child(
        "-n",
        "2",
        DOCKER_HOST="unix:///nonexistent",
        PYPSA_APP_TEST_BACKENDS="both",
        TEST_POSTGRES_URL="postgresql://u:p@h:1/d",
        TEST_REDIS_URL="redis://h:2/0",
        TEST_S3_URL=S3_URL,
    )
    result.assert_outcomes(passed=1)
    assert result.report == [
        (
            f"BACKENDS pg=postgresql://u:p@h:1/d redis=redis://h:2/0 s3={S3_URL} "
            "started= skipped="
        )
    ]


def test_redis_sibling_overrides_the_pin(child) -> None:
    result = child(
        DOCKER_HOST="unix:///nonexistent",
        PYPSA_APP_TEST_BACKENDS="both",
        TEST_POSTGRES_URL="postgresql://u:p@h:1/d",
        PYPSA_APP_TEST_REDIS="fake",
        TEST_S3_URL=S3_URL,
    )
    result.assert_outcomes(passed=1)
    assert result.report == [
        (
            f"BACKENDS pg=postgresql://u:p@h:1/d redis=None s3={S3_URL} "
            "started= skipped=redis"
        )
    ]
    result.stdout.fnmatch_lines(
        ["real backends skipped: redis (PYPSA_APP_TEST_REDIS=fake)"]
    )


def test_s3_sibling_overrides_the_pin(child) -> None:
    result = child(
        DOCKER_HOST="unix:///nonexistent",
        PYPSA_APP_TEST_BACKENDS="both",
        TEST_POSTGRES_URL="postgresql://u:p@h:1/d",
        TEST_REDIS_URL="redis://h:2/0",
        PYPSA_APP_TEST_S3="moto",
    )
    result.assert_outcomes(passed=1)
    assert result.report == [
        (
            "BACKENDS pg=postgresql://u:p@h:1/d redis=redis://h:2/0 s3=None "
            "started= skipped=s3"
        )
    ]
    result.stdout.fnmatch_lines(["real backends skipped: s3 (PYPSA_APP_TEST_S3=moto)"])


def test_s3_url_override_starts_nothing_and_reaches_workers(child) -> None:
    result = child("-n", "2", DOCKER_HOST="unix:///nonexistent", TEST_S3_URL=S3_URL)
    result.assert_outcomes(passed=1)
    (line,) = result.report
    assert f" s3={S3_URL} " in line
    assert line.endswith("started= skipped=postgres,redis")


def test_s3_require_switch_fails_the_session_without_a_daemon(child) -> None:
    result = child(DOCKER_HOST="unix:///nonexistent", PYPSA_APP_TEST_REQUIRE_S3="1")
    assert result.ret != 0
    result.stderr.fnmatch_lines(["*PYPSA_APP_TEST_REQUIRE_S3*no docker daemon*"])


def test_s3_real_mode_implies_require(child) -> None:
    result = child(DOCKER_HOST="unix:///nonexistent", PYPSA_APP_TEST_S3="real")
    assert result.ret != 0
    result.stderr.fnmatch_lines(["*PYPSA_APP_TEST_S3*no docker daemon*"])


def test_s3_coordinates_parse_from_the_url() -> None:
    coords = S3Coordinates.from_url(S3_URL)
    assert coords == S3Coordinates(
        endpoint="http://127.0.0.1:3900",
        access_key_id="GKkey",
        secret_access_key="sec/ret",
        region="garage",
    )


@pytest.mark.parametrize(
    ("url", "missing"),
    [
        ("http://GKkey:secret@127.0.0.1/?region=garage", "port"),
        ("http://127.0.0.1:3900/?region=garage", "credentials"),
        ("http://GKkey@127.0.0.1:3900/?region=garage", "credentials"),
        ("http://GKkey:secret@127.0.0.1:3900/", "region"),
    ],
)
def test_s3_coordinates_reject_a_url_missing_a_part(url: str, missing: str) -> None:
    with pytest.raises(ValueError, match=missing):
        S3Coordinates.from_url(url)


def test_garage_image_matches_the_dev_compose_pin() -> None:
    compose = (REPO_ROOT / "compose" / "compose.dev.yaml").read_text()
    assert f"image: {backends.GARAGE_IMAGE}\n" in compose


def test_unknown_pin_is_a_usage_error(child) -> None:
    result = child(PYPSA_APP_TEST_BACKENDS="mysql")
    assert result.ret != 0
    result.stderr.fnmatch_lines(["*PYPSA_APP_TEST_BACKENDS*mysql*"])


@pytest.mark.skipif(not _docker_available(), reason="needs a docker daemon")
def test_real_backends_start_once_and_workers_share_them(child) -> None:
    result = child("-n", "2", PYPSA_APP_TEST_BACKENDS="both")
    result.assert_outcomes(passed=1)
    (line,) = result.report
    assert line.startswith("BACKENDS pg=postgresql://")
    assert " redis=redis://" in line
    assert " s3=http://" in line
    assert line.endswith("started=postgres,redis,s3 skipped=")


def test_workerinput_round_trips() -> None:
    original = Backends(
        postgres_url="postgresql://u:p@h:1/d",
        redis_url=None,
        s3_url="http://k:s@h:1/?region=garage",
        skipped={"redis": "pinned to fake"},
        started=frozenset({"postgres"}),
        pin="postgres",
    )
    assert Backends.from_workerinput(original.to_workerinput()) == original

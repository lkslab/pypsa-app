"""The shard hook: every item lands in exactly one `PYPSA_APP_TEST_SHARD=i/n` slice.

Each case runs a child pytest whose conftest imports only the hook.
"""

from pathlib import Path

import pytest

from tests.support.shard import parse_shard

pytest_plugins = ["pytester"]

REPO_ROOT = Path(__file__).resolve().parents[2]

_CONFTEST = "from tests.support.shard import pytest_collection_modifyitems\n"

_MODULES = {
    "test_alpha": (
        "import pytest\n"
        + "".join(f"def test_plain_{i}(): pass\n" for i in range(8))
        + "@pytest.mark.parametrize('x', range(6))\ndef test_param(x): pass\n"
    ),
    "test_beta": (
        "import pytest\n"
        + "".join(f"def test_other_{i}(): pass\n" for i in range(4))
        + "@pytest.mark.parametrize('a', 'xyz')\ndef test_letters(a): pass\n"
    ),
}
_TOTAL = 8 + 6 + 4 + 3


@pytest.fixture
def suite(pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PYTHONPATH", str(REPO_ROOT))
    monkeypatch.delenv("PYPSA_APP_TEST_SHARD", raising=False)
    pytester.makeconftest(_CONFTEST)
    pytester.makepyfile(**_MODULES)

    def collect(spec: str | None = None) -> pytest.RunResult:
        if spec is not None:
            monkeypatch.setenv("PYPSA_APP_TEST_SHARD", spec)
        return pytester.runpytest_subprocess(
            "-p", "no:cacheprovider", "--collect-only", "-q"
        )

    return collect


def _ids(result: pytest.RunResult) -> list[str]:
    return [line for line in result.outlines if "::" in line]


@pytest.mark.parametrize("n", [3, 4])
def test_shards_partition_the_suite(suite, n: int) -> None:
    everything = _ids(suite())
    assert len(everything) == _TOTAL
    seen: list[str] = []
    for i in range(1, n + 1):
        result = suite(f"{i}/{n}")
        assert result.ret == 0
        seen += _ids(result)
    assert sorted(seen) == sorted(everything)


def test_unset_variable_selects_everything(suite) -> None:
    assert len(_ids(suite())) == _TOTAL


def test_empty_variable_selects_everything(suite) -> None:
    assert len(_ids(suite(""))) == _TOTAL


@pytest.mark.parametrize(
    "spec", ["x", "3", "1/0", "0/3", "4/3", "a/3", "1/b", "1/2/3", "-1/3"]
)
def test_malformed_spec_is_a_usage_error(suite, spec: str) -> None:
    result = suite(spec)
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(
        [f"*PYPSA_APP_TEST_SHARD={spec!r} must be i/n with 1 <= i <= n*"]
    )


def test_parse_shard() -> None:
    assert parse_shard("2/4") == (2, 4)
    assert parse_shard("1/1") == (1, 1)
    assert parse_shard(None) is None
    assert parse_shard("") is None

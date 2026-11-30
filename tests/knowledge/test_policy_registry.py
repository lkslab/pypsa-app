"""The installed `policy-registry` package as the policy root."""

import sys
from pathlib import Path

import pytest

from knowledge import TABLES, Policy, registry_root


def test_absent_package_gives_no_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "policy_registry", None)

    assert registry_root() is None
    assert Policy.open(registry_root()) is None


def test_installed_package_root_holds_the_csvs() -> None:
    pytest.importorskip("policy_registry")

    root = registry_root()

    assert isinstance(root, Path)
    assert (root / "targets.csv").is_file()


def test_de_coverage_spans_every_table() -> None:
    pytest.importorskip("policy_registry")
    policy = Policy.open(registry_root())
    assert policy is not None

    assert set(policy.coverage("DE")) == set(TABLES)

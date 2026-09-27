"""The workflow catalog: which model ids map to a repo, pinned ref and token.

`pinned_ref` for pypsa-eur must track the workflows/pypsa-eur submodule
gitlink, so that assertion reads the gitlink straight from git instead of
hardcoding the sha, and skips when the checkout has none (e.g. an sdist build
with no .git). Relocated from test_workspace_defaults.py's
test_default_workflow_ref_matches_the_submodule_gitlink.
"""

import subprocess
import tomllib
from pathlib import Path
from typing import Any

import pytest

from pypsa_app.backend.workflow_catalog import (
    CATALOG,
    catalog_entries,
    entry_for_url,
    get_entry,
    supported_ids,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
PYPSA_EUR_PIXI = REPO_ROOT / "workflows" / "pypsa-eur" / "pixi.toml"
FIXTURE_PIXI = (
    REPO_ROOT / "tests" / "integration" / "fixtures" / "workflow" / "pixi.toml"
)


def _submodule_pin() -> str | None:
    result = subprocess.run(
        ["git", "ls-tree", "HEAD", "workflows/pypsa-eur"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0 or not result.stdout.strip():
        return None
    # "160000 commit <sha>\tworkflows/pypsa-eur"
    fields = result.stdout.strip().split()
    return fields[2] if len(fields) >= 3 else None


def _snakemake_git_pin(table: dict[str, Any]) -> dict[str, Any] | None:
    """The first `snakemake` entry with a `git` key anywhere in a parsed manifest."""
    entry = table.get("snakemake")
    if isinstance(entry, dict) and "git" in entry:
        return entry
    for value in table.values():
        if isinstance(value, dict) and (found := _snakemake_git_pin(value)):
            return found
    return None


def _read_snakemake_pin(path: Path) -> tuple[str, str]:
    pin = _snakemake_git_pin(tomllib.loads(path.read_text()))
    assert pin is not None, f"no git-pinned snakemake in {path.name}"
    return pin["git"], pin["rev"]


def test_get_entry_returns_the_entry_for_a_known_id() -> None:
    entry = get_entry("pypsa-eur")
    assert entry is not None
    assert entry.model == "pypsa-eur"
    assert entry.repo_url == "https://github.com/lkslab/pypsa-eur"
    assert entry.display_name == "PyPSA-Eur"
    assert entry.token_setting == "pypsa_eur_workflow_token"
    assert entry.private is True


def test_get_entry_returns_none_for_an_unknown_id() -> None:
    assert get_entry("not-a-model") is None


def test_get_entry_returns_none_for_pypsa_earth() -> None:
    # Catalog is keyed by ModelName but deliberately not total over it.
    assert get_entry("pypsa-earth") is None


def test_catalog_entries_lists_exactly_the_curated_set() -> None:
    entries = catalog_entries()
    assert [entry.model for entry in entries] == ["pypsa-eur"]
    assert entries == list(CATALOG.values())


def test_entry_for_url_matches_with_and_without_dot_git_suffix() -> None:
    plain = entry_for_url("https://github.com/lkslab/pypsa-eur")
    suffixed = entry_for_url("https://github.com/lkslab/pypsa-eur.git")
    assert plain is not None
    assert suffixed is not None
    assert plain.model == "pypsa-eur"
    assert suffixed.model == "pypsa-eur"


def test_entry_for_url_rejects_a_same_host_different_path_url() -> None:
    assert entry_for_url("https://github.com/lkslab/pypsa-earth") is None


def test_entry_for_url_rejects_a_different_scheme() -> None:
    assert entry_for_url("http://github.com/lkslab/pypsa-eur") is None


def test_entry_for_url_rejects_a_different_host() -> None:
    assert entry_for_url("https://example.com/lkslab/pypsa-eur") is None


def test_supported_ids_lists_the_curated_ids() -> None:
    assert supported_ids() == ["pypsa-eur"]


def test_pinned_ref_matches_the_submodule_gitlink() -> None:
    pin = _submodule_pin()
    if pin is None:
        pytest.skip("no git checkout with the workflows/pypsa-eur gitlink")
    entry = get_entry("pypsa-eur")
    assert entry is not None
    assert entry.pinned_ref == pin


def test_snakemake_git_pin_finds_a_feature_table_entry() -> None:
    manifest = {
        "dependencies": {"snakemake": ">=9"},
        "feature": {
            "run": {"pypi-dependencies": {"snakemake": {"git": "u", "rev": "r"}}}
        },
    }
    assert _snakemake_git_pin(manifest) == {"git": "u", "rev": "r"}


def test_fixture_snakemake_matches_the_pypsa_eur_pin() -> None:
    if not PYPSA_EUR_PIXI.exists():
        pytest.skip("workflows/pypsa-eur submodule not initialised")
    production = _read_snakemake_pin(PYPSA_EUR_PIXI)
    fixture = _read_snakemake_pin(FIXTURE_PIXI)
    assert fixture == production, (
        f"fixture workflow pins snakemake {fixture}, pypsa-eur pins {production}; "
        "copy the pin into tests/integration/fixtures/workflow/pixi.toml and "
        "run `pixi lock` there"
    )


def test_fixture_snakemake_pin_check_skips_without_the_submodule(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        "tests.test_workflow_catalog.PYPSA_EUR_PIXI", tmp_path / "pixi.toml"
    )
    with pytest.raises(pytest.skip.Exception):
        test_fixture_snakemake_matches_the_pypsa_eur_pin()

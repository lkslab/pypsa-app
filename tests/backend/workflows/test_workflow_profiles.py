"""Workflow profiles: which model ids map to a repo, pinned ref and run data.

Checks that read the pypsa-eur tree skip when `workflows/pypsa-eur` is not
fetched (`make deps`).
"""

import json
import shutil
import tomllib
from pathlib import Path

import pytest
import yaml

from knowledge import KnowledgeError, Manifest, Registry, default_root
from pypsa_app.backend.services.study.checks.config_static import schema_admits
from pypsa_app.backend.settings import install_overrides
from pypsa_app.backend.workflows import profile as profile_module
from pypsa_app.backend.workflows.config import MISSING, deep_get, first_present
from pypsa_app.backend.workflows.profile import (
    GENERIC_CONFIG,
    SpecsRules,
    get_profile,
    profile_for_url,
    profile_from_manifest,
    profiles,
    resolve_workflow,
    result_pattern,
    supported_ids,
)
from pypsa_app.backend.workflows.selection import resolve_workflow_selection
from tests.support.knowledge import FIXTURE_TREE

REPO_ROOT = Path(__file__).resolve().parents[3]
PACKAGED_EUR = REPO_ROOT / "src/knowledge/base/models/pypsa-eur/model.yaml"
EUR_ROOT = REPO_ROOT / "workflows" / "pypsa-eur"
PYPSA_EUR_PIXI = EUR_ROOT / "pixi.toml"
FIXTURE_PIXI = (
    REPO_ROOT / "tests" / "integration" / "fixtures" / "workflow" / "pixi.toml"
)


def _read_snakemake_pin(path: Path) -> tuple[str, str]:
    pin = tomllib.loads(path.read_text())["pypi-dependencies"]["snakemake"]
    return pin["git"], pin["rev"]


def test_packaged_pypsa_eur_profile_carries_the_catalog_values() -> None:
    profile = get_profile("pypsa-eur")
    assert profile is not None
    assert profile.id == "pypsa-eur"
    assert profile.display_name == "PyPSA-Eur"
    assert profile.currency == "EUR"
    assert profile.repo_url == "https://github.com/LukasFrankenQ/pypsa-eur"
    assert profile.retrieved_inputs == ("data/", "cutouts/")
    assert profile.config == GENERIC_CONFIG.model_copy(
        update={"schema_file": "config/schema.default.json"}
    )
    assert profile.run.targets == (
        "resources/{run_dir}networks/composed_{planning_horizons}.nc",
        "results/{run_dir}networks/solved_{planning_horizons}.nc",
        "cell_capacity_factors",
        "availability_rasters",
    )
    assert profile.run.verify == {
        "prepared": profile.run.targets[0],
        "solved": profile.run.targets[1],
    }
    assert profile.run.base_config == {
        "solving": {"solver": {"name": "highs", "options": "highs-default"}}
    }
    assert profile.run.run_dir == ("run.prefix", "run.name")
    assert profile.specs.min_nodes_all_countries == 40
    assert profile.specs.single_horizon_overnight is True
    assert "emissions_target" in profile.specs.keys


def test_get_profile_returns_none_for_an_unknown_id() -> None:
    assert get_profile("not-a-model") is None
    assert get_profile("pypsa-earth") is None


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/LukasFrankenQ/pypsa-eur",
        "https://github.com/PyPSA/pypsa-eur.git",
        "https://github.com/PyPSA/PyPSA-Eur/",
        "git@github.com:PyPSA/pypsa-eur.git",
    ],
)
def test_resolve_workflow_matches_the_repo_basename(url: str) -> None:
    resolved = resolve_workflow(url)
    assert resolved.model_id == "pypsa-eur"
    assert resolved.profile == profiles()["pypsa-eur"]
    assert profile_for_url(url) == profiles()["pypsa-eur"]


def test_resolve_workflow_keeps_the_id_of_an_uncurated_repo() -> None:
    assert resolve_workflow("http://gitserver/workflow.git") == ("workflow", None)
    assert resolve_workflow("https://github.com/PyPSA/pypsa-earth") == (
        "pypsa-earth",
        None,
    )


@pytest.mark.parametrize("url", [None, "", "/"])
def test_resolve_workflow_without_a_url(url: str | None) -> None:
    assert resolve_workflow(url) == (None, None)


def test_supported_ids_lists_the_curated_ids() -> None:
    assert supported_ids() == ["pypsa-eur"]


def _registry_with_malformed(tmp_path: Path, old: str, new: str) -> Path:
    """The fixture registry with `alpha`'s manifest edited by one replacement."""
    root = tmp_path / "kb"
    shutil.copytree(FIXTURE_TREE, root)
    path = root / "models" / "alpha" / "model.yaml"
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new, 1))
    return root


def test_the_profile_is_built_from_the_manifest() -> None:
    manifest = Registry.open(default_root()).manifest("pypsa-eur")

    profile = profile_from_manifest(manifest)

    assert profile.repo_url == manifest.workflow.repository
    assert profile.currency == manifest.card.currency == "EUR"
    assert profile.pinned_ref == manifest.workflow.pinned_ref
    assert profile.run == manifest.workflow.run
    assert profile.specs == manifest.workflow.specs
    assert profile == profiles()["pypsa-eur"]


def test_profiles_read_the_configured_registry() -> None:
    install_overrides(knowledge_dir=str(FIXTURE_TREE), default_workflow="alpha")

    assert set(profiles()) == {"alpha"}
    assert get_profile("alpha") is not None
    assert get_profile("pypsa-eur") is None
    assert supported_ids() == ["alpha"]


def test_a_second_model_is_added_by_data_alone(tmp_path: Path) -> None:
    root = tmp_path / "kb"
    shutil.copytree(default_root(), root)
    second = root / "models" / "pypsa-earth"
    second.mkdir()
    text = PACKAGED_EUR.read_text()
    current_ref = next(
        line for line in text.splitlines() if line.strip().startswith("pinned_ref:")
    )
    (second / "model.yaml").write_text(
        text.replace("id: pypsa-eur", "id: pypsa-earth")
        .replace(
            "repository: https://github.com/LukasFrankenQ/pypsa-eur",
            "repository: https://github.com/pypsa-meets-earth/pypsa-earth",
        )
        .replace(current_ref, "  pinned_ref: abc123")
    )
    install_overrides(knowledge_dir=str(root))

    assert set(profiles()) == {"pypsa-eur", "pypsa-earth"}
    assert resolve_workflow_selection("pypsa-earth", None) == (
        "https://github.com/pypsa-meets-earth/pypsa-earth",
        "abc123",
    )


def _profiles_of(root: Path) -> dict[str, profile_module.WorkflowProfile]:
    """`profiles()` with settings pointed at `root`, a URL default so boot passes."""
    install_overrides(knowledge_dir=str(root), default_workflow="https://x.org/w.git")
    return profiles()


def test_a_manifest_with_an_unknown_field_refuses_to_load(tmp_path: Path) -> None:
    root = _registry_with_malformed(
        tmp_path, "display_name: Alpha", "bogus: 1\ndisplay_name: Alpha"
    )

    with pytest.raises(KnowledgeError, match="bogus"):
        _profiles_of(root)


@pytest.mark.parametrize("code", ["eur", "EU", "EURO", "E1R", ""])
def test_a_manifest_with_a_malformed_currency_refuses_to_load(
    tmp_path: Path, code: str
) -> None:
    root = _registry_with_malformed(tmp_path, "currency: EUR", f"currency: '{code}'")

    with pytest.raises(KnowledgeError, match="currency"):
        _profiles_of(root)


def test_a_manifest_with_malformed_yaml_refuses_to_load(tmp_path: Path) -> None:
    root = _registry_with_malformed(tmp_path, "id: alpha", "id: [unclosed")

    with pytest.raises(KnowledgeError, match=r"alpha/model\.yaml"):
        _profiles_of(root)


def test_a_manifest_in_the_wrong_directory_refuses_to_load(tmp_path: Path) -> None:
    root = tmp_path / "kb"
    shutil.copytree(FIXTURE_TREE, root)
    (root / "models" / "alpha").rename(root / "models" / "other")

    with pytest.raises(KnowledgeError, match="expected 'other'"):
        _profiles_of(root)


def test_a_manifest_without_the_vocabulary_fields_loads_empty() -> None:
    doc = yaml.safe_load(PACKAGED_EUR.read_text())
    del doc["workflow"]["specs"]["sectors"], doc["workflow"]["specs"]["config_paths"]

    loaded = profile_from_manifest(Manifest.model_validate(doc))

    assert loaded.specs.sectors == ()
    assert loaded.specs.config_paths == {}


def test_fixture_snakemake_matches_the_pypsa_eur_pin() -> None:
    if not PYPSA_EUR_PIXI.exists():
        pytest.skip("workflows/pypsa-eur not fetched (make deps)")
    production = _read_snakemake_pin(PYPSA_EUR_PIXI)
    fixture = _read_snakemake_pin(FIXTURE_PIXI)
    assert fixture == production, (
        f"fixture workflow pins snakemake {fixture}, pypsa-eur pins {production}; "
        "copy the pin into tests/integration/fixtures/workflow/pixi.toml and "
        "run `pixi lock` there"
    )


def test_fixture_snakemake_pin_check_skips_without_the_fork(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        "tests.backend.workflows.test_workflow_profiles.PYPSA_EUR_PIXI",
        tmp_path / "pixi.toml",
    )
    with pytest.raises(pytest.skip.Exception):
        test_fixture_snakemake_matches_the_pypsa_eur_pin()


def test_packaged_profile_carries_the_specs_vocabulary() -> None:
    profile = get_profile("pypsa-eur")
    assert profile is not None
    assert profile.specs.sectors == (
        "transport",
        "heating",
        "biomass",
        "industry",
        "shipping",
        "aviation",
        "agriculture",
        "fossil_fuels",
    )
    assert profile.specs.config_paths == {
        "sectors": "sector",
        "spatial_resolution": "clustering.cluster_network.n_clusters",
        "temporal_resolution": "clustering.temporal.averaging",
        "emissions_target": "co2_budget.upper",
        "carbon_price": "costs.emission_prices.co2",
    }


def test_sectors_without_a_sectors_config_path_are_rejected() -> None:
    with pytest.raises(ValueError, match="config_paths"):
        SpecsRules(keys=("sectors",), sectors=("heating",))
    with pytest.raises(ValueError, match="config_paths"):
        SpecsRules(
            keys=("sectors",),
            sectors=("heating",),
            config_paths={"spatial_resolution": "x.y"},
        )


@pytest.mark.parametrize("profile_id", Registry.open(default_root()).ids())
def test_specs_config_paths_exist_in_the_workflow(profile_id: str) -> None:
    _check_specs_paths(profiles()[profile_id])


def _check_specs_paths(profile: profile_module.WorkflowProfile) -> None:
    root = REPO_ROOT / "workflows" / profile.id
    schema_file = profile.config.schema_file
    if schema_file is None or not (root / schema_file).is_file():
        pytest.skip(f"workflows/{profile.id} not fetched (make deps)")
    schema = json.loads((root / schema_file).read_text())
    rel = first_present(root, profile.config.defaults)
    assert rel is not None, f"{profile.id}: no default config under {root}"
    default_cfg = yaml.safe_load((root / rel).read_text())

    paths = list(profile.specs.config_paths.values())
    if profile.specs.sectors:
        block = profile.specs.config_paths["sectors"]
        paths += [f"{block}.{toggle}" for toggle in profile.specs.sectors]
    for path in paths:
        assert deep_get(default_cfg, path) is not MISSING, (
            f"{profile.id}: {path} is not in the default config"
        )
        assert schema_admits(schema, path, default_cfg), (
            f"{profile.id}: {path} is not admitted by the config schema"
        )


def test_specs_drift_test_skips_without_a_schema_file() -> None:
    eur = profiles()["pypsa-eur"]
    bare = eur.model_copy(
        update={"config": eur.config.model_copy(update={"schema_file": None})}
    )
    with pytest.raises(pytest.skip.Exception):
        _check_specs_paths(bare)


@pytest.mark.parametrize(
    ("path", "run_dir", "horizon"),
    [
        ("results/networks/solved_2030.nc", None, "2030"),
        ("results/base/networks/solved_2040.nc", "base/", "2040"),
        ("results/pre/base/networks/solved_2050.nc", "pre/base/", "2050"),
    ],
)
def test_result_pattern_matches_solved_paths(
    path: str, run_dir: str | None, horizon: str
) -> None:
    pattern = result_pattern(profiles()["pypsa-eur"])
    assert pattern is not None
    match = pattern.fullmatch(path)
    assert match is not None
    assert match["run_dir"] == (run_dir or "")
    assert match["planning_horizons"] == horizon


def test_result_pattern_rejects_intermediates() -> None:
    pattern = result_pattern(profiles()["pypsa-eur"])
    assert pattern is not None
    assert pattern.fullmatch("resources/networks/composed_2030.nc") is None


def test_result_pattern_is_none_without_a_solved_entry() -> None:
    profile = profiles()["pypsa-eur"]
    run = profile.run.model_copy(update={"verify": {"prepared": "a/{run_dir}b.nc"}})
    assert result_pattern(profile.model_copy(update={"run": run})) is None


def test_result_pattern_turns_other_placeholders_into_wildcards() -> None:
    profile = profiles()["pypsa-eur"]
    run = profile.run.model_copy(
        update={"verify": {"solved": "r.s/{scenario.name}/x_{planning_horizons}.nc"}}
    )
    pattern = result_pattern(profile.model_copy(update={"run": run}))
    assert pattern is not None
    assert pattern.fullmatch("r.s/foo/x_2030.nc")
    assert pattern.fullmatch("rxs/foo/x_2030.nc") is None

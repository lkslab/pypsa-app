"""Workflow profiles: which model ids map to a repo, pinned ref and run data.

The pypsa-eur `pinned_ref` is checked against the submodule gitlink, and
skipped when the checkout has none (e.g. an sdist build).
"""

import json
import subprocess
import tomllib
from pathlib import Path

import pytest
import yaml

from pypsa_app.backend.services.study.checks.config_static import schema_admits
from pypsa_app.backend.workflows import profile as profile_module
from pypsa_app.backend.workflows.config import MISSING, deep_get, first_present
from pypsa_app.backend.workflows.profile import (
    GENERIC_CONFIG,
    PROFILES,
    SpecsRules,
    get_profile,
    load_profiles,
    profile_for_url,
    result_pattern,
    resolve_workflow,
    supported_ids,
)
from pypsa_app.backend.workflows.selection import resolve_workflow_selection

REPO_ROOT = Path(__file__).resolve().parents[3]
PACKAGED_EUR = REPO_ROOT / "src/pypsa_app/backend/workflows/profiles/pypsa-eur.yaml"
EUR_ROOT = REPO_ROOT / "workflows" / "pypsa-eur"
PYPSA_EUR_PIXI = EUR_ROOT / "pixi.toml"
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
    assert profile.knowledge_model == "pypsa-eur"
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
    assert resolved.profile == PROFILES["pypsa-eur"]
    assert profile_for_url(url) == PROFILES["pypsa-eur"]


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


def _write_second_profile(directory: Path, **changes: str) -> None:
    text = PACKAGED_EUR.read_text()
    for old, new in changes.items():
        text = text.replace(old, new)
    (directory / "pypsa-earth.yaml").write_text(text)


def _earth_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "profiles"
    directory.mkdir()
    (directory / "pypsa-eur.yaml").write_text(PACKAGED_EUR.read_text())
    _write_second_profile(
        directory,
        **{
            "id: pypsa-eur": "id: pypsa-earth",
            "repo_url: https://github.com/LukasFrankenQ/pypsa-eur": (
                "repo_url: https://github.com/pypsa-meets-earth/pypsa-earth"
            ),
            "pinned_ref: 8ac32b87db61256db24d133791ed13fa101bb68f": (
                "pinned_ref: abc123"
            ),
            "knowledge_model: pypsa-eur": "knowledge_model: pypsa-earth",
        },
    )
    return directory


def test_a_second_model_is_added_by_data_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    loaded = load_profiles(_earth_dir(tmp_path))
    assert set(loaded) == {"pypsa-eur", "pypsa-earth"}
    assert loaded["pypsa-earth"].knowledge_model == "pypsa-earth"

    monkeypatch.setattr(profile_module, "PROFILES", loaded)
    assert resolve_workflow_selection("pypsa-earth", None) == (
        "https://github.com/pypsa-meets-earth/pypsa-earth",
        "abc123",
    )


def test_load_profiles_rejects_a_stem_that_differs_from_the_id(
    tmp_path: Path,
) -> None:
    (tmp_path / "other.yaml").write_text(PACKAGED_EUR.read_text())
    with pytest.raises(ValueError, match="expected 'other'"):
        load_profiles(tmp_path)


def test_load_profiles_rejects_an_unknown_field(tmp_path: Path) -> None:
    (tmp_path / "pypsa-eur.yaml").write_text(PACKAGED_EUR.read_text() + "bogus: 1\n")
    with pytest.raises(ValueError, match="bogus"):
        load_profiles(tmp_path)


@pytest.mark.parametrize("code", ["eur", "EU", "EURO", "E1R", ""])
def test_load_profiles_rejects_a_malformed_currency(tmp_path: Path, code: str) -> None:
    text = PACKAGED_EUR.read_text().replace("currency: EUR", f"currency: '{code}'")
    (tmp_path / "pypsa-eur.yaml").write_text(text)
    with pytest.raises(ValueError, match="currency"):
        load_profiles(tmp_path)


def test_load_profiles_rejects_malformed_yaml(tmp_path: Path) -> None:
    (tmp_path / "pypsa-eur.yaml").write_text("id: [unclosed\n")
    with pytest.raises(ValueError, match=r"pypsa-eur\.yaml"):
        load_profiles(tmp_path)


def test_pinned_ref_matches_the_submodule_gitlink() -> None:
    pin = _submodule_pin()
    if pin is None:
        pytest.skip("no git checkout with the workflows/pypsa-eur gitlink")
    profile = get_profile("pypsa-eur")
    assert profile is not None
    assert profile.pinned_ref == pin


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


def test_a_profile_without_the_vocabulary_fields_loads_empty(tmp_path: Path) -> None:
    doc = yaml.safe_load(PACKAGED_EUR.read_text())
    del doc["specs"]["sectors"], doc["specs"]["config_paths"]
    (tmp_path / "pypsa-eur.yaml").write_text(yaml.safe_dump(doc))

    loaded = load_profiles(tmp_path)["pypsa-eur"]

    assert loaded.specs.sectors == ()
    assert loaded.specs.config_paths == {}


def test_sectors_without_a_sectors_config_path_are_rejected() -> None:
    with pytest.raises(ValueError, match="config_paths"):
        SpecsRules(keys=("sectors",), sectors=("heating",))
    with pytest.raises(ValueError, match="config_paths"):
        SpecsRules(
            keys=("sectors",),
            sectors=("heating",),
            config_paths={"spatial_resolution": "x.y"},
        )


@pytest.mark.parametrize("profile_id", sorted(PROFILES))
def test_specs_config_paths_exist_in_the_workflow(profile_id: str) -> None:
    profile = PROFILES[profile_id]
    root = REPO_ROOT / "workflows" / profile.id
    schema_file = profile.config.schema_file
    if schema_file is None or not (root / schema_file).is_file():
        pytest.skip(f"{profile.id} submodule not checked out")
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


def test_specs_drift_test_skips_without_a_schema_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    eur = PROFILES["pypsa-eur"]
    bare = eur.model_copy(
        update={"config": eur.config.model_copy(update={"schema_file": None})}
    )
    monkeypatch.setitem(PROFILES, "pypsa-eur", bare)
    with pytest.raises(pytest.skip.Exception):
        test_specs_config_paths_exist_in_the_workflow("pypsa-eur")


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
    pattern = result_pattern(PROFILES["pypsa-eur"])
    assert pattern is not None
    match = pattern.fullmatch(path)
    assert match is not None
    assert match["run_dir"] == (run_dir or "")
    assert match["planning_horizons"] == horizon


def test_result_pattern_rejects_intermediates() -> None:
    pattern = result_pattern(PROFILES["pypsa-eur"])
    assert pattern is not None
    assert pattern.fullmatch("resources/networks/composed_2030.nc") is None


def test_result_pattern_is_none_without_a_solved_entry() -> None:
    profile = PROFILES["pypsa-eur"]
    run = profile.run.model_copy(update={"verify": {"prepared": "a/{run_dir}b.nc"}})
    assert result_pattern(profile.model_copy(update={"run": run})) is None


def test_result_pattern_turns_other_placeholders_into_wildcards() -> None:
    profile = PROFILES["pypsa-eur"]
    run = profile.run.model_copy(
        update={"verify": {"solved": "r.s/{scenario.name}/x_{planning_horizons}.nc"}}
    )
    pattern = result_pattern(profile.model_copy(update={"run": run}))
    assert pattern is not None
    assert pattern.fullmatch("r.s/foo/x_2030.nc")
    assert pattern.fullmatch("rxs/foo/x_2030.nc") is None

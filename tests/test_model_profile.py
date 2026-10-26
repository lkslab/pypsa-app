"""model_profile: the app-owned execution profile and zygon's render helpers."""

from pathlib import Path

import pytest
import yaml

from pypsa_app.backend.referee.bundle import Invocation, VerifyNetwork
from pypsa_app.backend.services.agent.model_profile import (
    ModelProfile,
    ProfileError,
    deep_merge,
    deep_set,
    effective_config,
    load_profile,
    prefixed,
    render_templates,
    run_targets,
    verify_pairs,
)

MODEL = "pypsa-eur"


def test_load_profile_names_the_network_heads() -> None:
    profile = load_profile(MODEL)

    assert profile.model == MODEL
    assert len(profile.targets) == 2
    assert profile.verify["prepared"].startswith("resources/{run.name}/")
    assert profile.verify["solved"].startswith("results/{run.name}/")
    assert "{planning_horizons}" in profile.verify["solved"]


def test_load_profile_seeds_the_solver_and_the_eligibility_grid() -> None:
    profile = load_profile(MODEL)

    assert profile.base_config == {
        "solving": {"solver": {"name": "highs", "options": "highs-default"}},
        "atlite": {"save_availability_grid": True},
    }


def test_load_profile_carries_the_run_flags() -> None:
    profile = load_profile(MODEL)

    assert profile.flags == [
        "--workflow-profile",
        "none",
        "--cores",
        "1",
        "--keep-going",
    ]


def test_load_profile_unknown_model_raises() -> None:
    with pytest.raises(ProfileError, match="pypsa-earth"):
        load_profile("pypsa-earth")


def test_deep_merge_overlays_nested_dicts_and_replaces_lists() -> None:
    base = {"a": {"b": 1, "c": 2}, "lst": [1, 2, 3]}
    overlay = {"a": {"b": 10}, "lst": [9]}

    merged = deep_merge(base, overlay)

    assert merged == {"a": {"b": 10, "c": 2}, "lst": [9]}


def test_effective_config_layers_default_installed_and_overlay(tmp_path: Path) -> None:
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.default.yaml").write_text(
        yaml.safe_dump({"run": {"name": "default"}, "planning_horizons": [2050]})
    )
    (tmp_path / "config" / "config.yaml").write_text(
        yaml.safe_dump({"run": {"name": "installed"}, "countries": ["GB"]})
    )
    overlay_text = yaml.safe_dump({"run": {"name": "overlay"}})

    cfg = effective_config(tmp_path, overlay_text)

    assert cfg["run"]["name"] == "overlay"
    assert cfg["countries"] == ["GB"]
    assert cfg["planning_horizons"] == [2050]


def test_effective_config_without_an_installed_config(tmp_path: Path) -> None:
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.default.yaml").write_text(
        yaml.safe_dump({"run": {"name": ""}, "planning_horizons": [2050]})
    )

    cfg = effective_config(tmp_path, yaml.safe_dump({"run": {"name": "study"}}))

    assert cfg == {"run": {"name": "study"}, "planning_horizons": [2050]}


def test_render_templates_collapses_single_element_list() -> None:
    cfg = {"run": {"name": "study"}, "planning_horizons": [2040]}

    rendered = render_templates(
        ["results/{run.name}/networks/solved_{planning_horizons}.nc"], cfg
    )

    assert rendered == ["results/study/networks/solved_2040.nc"]


def test_render_templates_fans_out_multi_element_list() -> None:
    cfg = {"planning_horizons": [2030, 2050]}

    rendered = render_templates(["networks/solved_{planning_horizons}.nc"], cfg)

    assert rendered == [
        "networks/solved_2030.nc",
        "networks/solved_2050.nc",
    ]


def test_render_templates_missing_key_raises() -> None:
    with pytest.raises(ProfileError, match=r"run\.missing"):
        render_templates(["base_{run.missing}.nc"], {"run": {}})


# --- deep_set ----------------------------------------------------------------


def test_deep_set_creates_nested_keys() -> None:
    cfg: dict = {}

    deep_set(cfg, "clustering.cluster_network.n_clusters", 5)

    assert cfg == {"clustering": {"cluster_network": {"n_clusters": 5}}}


def test_deep_set_overwrites_a_scalar_intermediate() -> None:
    cfg = {"clustering": "flat"}

    deep_set(cfg, "clustering.n_clusters", 5)

    assert cfg == {"clustering": {"n_clusters": 5}}


def test_deep_set_replaces_an_existing_leaf() -> None:
    cfg = {"clustering": {"n_clusters": 3, "mode": "busmap"}}

    deep_set(cfg, "clustering.n_clusters", 5)

    assert cfg == {"clustering": {"n_clusters": 5, "mode": "busmap"}}


# --- run_targets / verify_pairs ----------------------------------------------


def _profile(**overrides: object) -> ModelProfile:
    defaults: dict = {
        "model": MODEL,
        "targets": ["all"],
        "verify": {"prepared": "resources/base.nc", "solved": "results/base.nc"},
        "base_config": {},
    }
    defaults.update(overrides)
    return ModelProfile(**defaults)


def test_run_targets_extends_by_default_with_no_invocation() -> None:
    profile = _profile()

    assert run_targets(profile, None) == ["all"]


def test_run_targets_extends_with_extra_targets() -> None:
    profile = _profile()
    invocation = Invocation(extra_targets=["extra"])

    assert run_targets(profile, invocation) == ["all", "extra"]


def test_run_targets_replaces_when_targets_is_set() -> None:
    profile = _profile()
    invocation = Invocation(targets=["only"], extra_targets=["ignored"])

    assert run_targets(profile, invocation) == ["only"]


def test_verify_pairs_default_is_profile_in_prepared_solved_order() -> None:
    profile = _profile()

    assert verify_pairs(profile, None) == [
        ("prepared", "resources/base.nc"),
        ("solved", "results/base.nc"),
    ]


def test_verify_pairs_puts_the_bundles_verify_networks_first() -> None:
    profile = _profile()
    invocation = Invocation(
        verify_networks=[VerifyNetwork(stage="collected", path="results/extra.nc")]
    )

    assert verify_pairs(profile, invocation) == [
        ("collected", "results/extra.nc"),
        ("prepared", "resources/base.nc"),
        ("solved", "results/base.nc"),
    ]


def test_a_methods_own_solved_network_leads_the_profiles() -> None:
    """The settlement picks the first existing solved path as the scenario's
    network, so a method's variant network must come before the profile's
    plain solve."""
    profile = _profile()
    invocation = Invocation(
        verify_networks=[VerifyNetwork(stage="solved", path="results/cfe/v.nc")]
    )

    assert [p for s, p in verify_pairs(profile, invocation) if s == "solved"] == [
        "results/cfe/v.nc",
        "results/base.nc",
    ]


def test_verify_pairs_replaces_wholesale_behind_the_bundles_own() -> None:
    profile = _profile()
    invocation = Invocation(
        replace_verify_networks=[VerifyNetwork(stage="solved", path="results/only.nc")],
        verify_networks=[VerifyNetwork(stage="collected", path="results/extra.nc")],
    )

    assert verify_pairs(profile, invocation) == [
        ("collected", "results/extra.nc"),
        ("solved", "results/only.nc"),
    ]


def test_prefixed_injects_after_the_results_and_resources_roots() -> None:
    got = prefixed("results/a/b", "sessions/s/runs/1")
    assert got == "results/sessions/s/runs/1/a/b"
    assert prefixed("resources/x.nc", "p") == "resources/p/x.nc"


def test_prefixed_is_identity_for_empty_prefix_and_other_roots() -> None:
    assert prefixed("results/a/b", "") == "results/a/b"
    assert prefixed("logs/x", "p") == "logs/x"

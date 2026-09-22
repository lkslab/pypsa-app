"""baseline: pure port of zygon's workspace.py profile/render helpers."""

import sys
from pathlib import Path

import pytest
import yaml

from pypsa_app.backend.referee.bundle import Invocation, VerifyNetwork
from pypsa_app.backend.services.agent.baseline import (
    DEFAULT_VARIANT,
    BaselineProfile,
    ProfileError,
    deep_merge,
    deep_set,
    effective_config,
    list_variants,
    load_profile,
    read_variant,
    render_templates,
    run_targets,
    solved_network_path,
    verify_pairs,
)

KNOWLEDGE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"
MODEL = "pypsa-eur"


def test_baseline_module_imports_without_the_runs_dispatch_cycle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cold import of baseline.py must not need services.runs.dispatch.

    dispatch reaches tasks -> tasks.flows -> services.agent.turns ->
    services.agent.monitors -> services.agent.bundle, which imports the pure
    profile helpers (DEFAULT_VARIANT, BaselineProfile, ...) back out of this
    module. An eager top-level import of dispatch here would close that cycle
    and break any import of baseline.py that happens before something else
    has already warmed the chain (this suite's own conftest does, which is
    why a regression here would pass every other test and only bite a fresh
    interpreter). Simulates that by dropping the whole cycle's modules from
    sys.modules and reimporting baseline fresh, with the rest of the already
    warmed app left in place.
    """
    cycle_modules = [
        "pypsa_app.backend.services.agent.baseline",
        "pypsa_app.backend.services.agent.bundle",
        "pypsa_app.backend.services.agent.monitors",
        "pypsa_app.backend.services.agent.turns",
        "pypsa_app.backend.tasks",
        "pypsa_app.backend.tasks.flows",
        "pypsa_app.backend.tasks.dispatch",
        "pypsa_app.backend.tasks.run_flow",
        "pypsa_app.backend.services.runs.dispatch",
    ]
    for name in cycle_modules:
        monkeypatch.delitem(sys.modules, name, raising=False)

    import importlib

    fresh = importlib.import_module("pypsa_app.backend.services.agent.baseline")

    assert fresh.DEFAULT_VARIANT == "config.yaml"
    assert fresh.BaselineProfile is not None


def test_load_profile_reads_manifest() -> None:
    profile = load_profile(KNOWLEDGE_ROOT, MODEL)

    assert profile.model == MODEL
    assert len(profile.targets) == 2
    assert profile.verify["prepared"].startswith("resources/")
    assert profile.verify["solved"].startswith("results/")


def test_load_profile_missing_manifest_raises() -> None:
    with pytest.raises(ProfileError, match="pypsa-earth"):
        load_profile(KNOWLEDGE_ROOT, "pypsa-earth")


def test_load_profile_missing_knowledge_root_raises(tmp_path: Path) -> None:
    with pytest.raises(ProfileError, match=MODEL):
        load_profile(tmp_path, MODEL)


def test_list_variants_default_first_and_de_present() -> None:
    variants = list_variants(KNOWLEDGE_ROOT, MODEL)

    assert variants[0] == DEFAULT_VARIANT
    assert "config.de.yaml" in variants
    assert variants[1:] == sorted(variants[1:])


def test_read_variant_unknown_name_raises() -> None:
    with pytest.raises(ProfileError):
        read_variant(KNOWLEDGE_ROOT, MODEL, "config.zz.yaml")


def test_read_variant_rejects_path_traversal() -> None:
    with pytest.raises(ProfileError):
        read_variant(KNOWLEDGE_ROOT, MODEL, "../x.yaml")


def test_read_variant_reads_default() -> None:
    text = read_variant(KNOWLEDGE_ROOT, MODEL, DEFAULT_VARIANT)

    assert "run:" in text


def test_deep_merge_overlays_nested_dicts_and_replaces_lists() -> None:
    base = {"a": {"b": 1, "c": 2}, "lst": [1, 2, 3]}
    overlay = {"a": {"b": 10}, "lst": [9]}

    merged = deep_merge(base, overlay)

    assert merged == {"a": {"b": 10, "c": 2}, "lst": [9]}


def test_effective_config_layers_default_installed_and_overlay(tmp_path: Path) -> None:
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.default.yaml").write_text(
        yaml.safe_dump({"run": {"name": "default"}, "scenario": {"opts": [""]}})
    )
    (tmp_path / "config" / "config.yaml").write_text(
        yaml.safe_dump({"run": {"name": "installed"}, "countries": ["GB"]})
    )
    overlay_text = yaml.safe_dump({"run": {"name": "overlay"}})

    cfg = effective_config(tmp_path, overlay_text)

    assert cfg["run"]["name"] == "overlay"
    assert cfg["countries"] == ["GB"]
    assert cfg["scenario"]["opts"] == [""]


def test_render_templates_collapses_single_element_list() -> None:
    cfg = {"scenario": {"clusters": [5]}}

    rendered = render_templates(["base_s_{scenario.clusters}.nc"], cfg)

    assert rendered == ["base_s_5.nc"]


def test_render_templates_fans_out_multi_element_list() -> None:
    cfg = {"scenario": {"planning_horizons": [2030, 2050]}}

    rendered = render_templates(["networks/base_{scenario.planning_horizons}.nc"], cfg)

    assert rendered == [
        "networks/base_2030.nc",
        "networks/base_2050.nc",
    ]


def test_render_templates_missing_key_raises() -> None:
    with pytest.raises(ProfileError, match=r"scenario\.missing"):
        render_templates(["base_{scenario.missing}.nc"], {"scenario": {}})


def test_solved_network_path_for_fixture_config(tmp_path: Path) -> None:
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.default.yaml").write_text(
        yaml.safe_dump({"scenario": {"opts": [""]}})
    )
    overlay_text = read_variant(KNOWLEDGE_ROOT, MODEL, DEFAULT_VARIANT)
    cfg = effective_config(tmp_path, overlay_text)
    profile = load_profile(KNOWLEDGE_ROOT, MODEL)

    path = solved_network_path(profile, cfg)

    assert path == "results/baseline/networks/base_s_5__168H_2050.nc"


# --- deep_set ----------------------------------------------------------------


def test_deep_set_creates_nested_keys() -> None:
    cfg: dict = {}

    deep_set(cfg, "scenario.clusters", 5)

    assert cfg == {"scenario": {"clusters": 5}}


def test_deep_set_overwrites_a_scalar_intermediate() -> None:
    cfg = {"scenario": "flat"}

    deep_set(cfg, "scenario.clusters", 5)

    assert cfg == {"scenario": {"clusters": 5}}


def test_deep_set_replaces_an_existing_leaf() -> None:
    cfg = {"scenario": {"clusters": 3, "opts": [""]}}

    deep_set(cfg, "scenario.clusters", 5)

    assert cfg == {"scenario": {"clusters": 5, "opts": [""]}}


# --- run_targets / verify_pairs ----------------------------------------------


def _profile(**overrides: object) -> BaselineProfile:
    defaults: dict = {
        "model": MODEL,
        "targets": ["all"],
        "verify": {"prepared": "resources/base.nc", "solved": "results/base.nc"},
    }
    defaults.update(overrides)
    return BaselineProfile(**defaults)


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


def test_verify_pairs_appends_verify_networks() -> None:
    profile = _profile()
    invocation = Invocation(
        verify_networks=[VerifyNetwork(stage="collected", path="results/extra.nc")]
    )

    assert verify_pairs(profile, invocation) == [
        ("prepared", "resources/base.nc"),
        ("solved", "results/base.nc"),
        ("collected", "results/extra.nc"),
    ]


def test_verify_pairs_replaces_wholesale_then_appends() -> None:
    profile = _profile()
    invocation = Invocation(
        replace_verify_networks=[VerifyNetwork(stage="solved", path="results/only.nc")],
        verify_networks=[VerifyNetwork(stage="collected", path="results/extra.nc")],
    )

    assert verify_pairs(profile, invocation) == [
        ("solved", "results/only.nc"),
        ("collected", "results/extra.nc"),
    ]

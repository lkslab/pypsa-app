"""run_spec: the template/merge helpers and the bundle run spec."""

from pathlib import Path

import pytest
import yaml

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.study import (
    Invocation,
    VerifyNetwork,
)
from pypsa_app.backend.services.study.run_spec import (
    build_run_spec,
    effective_config,
    render_templates,
    run_targets,
    verify_pairs,
)
from pypsa_app.backend.workflows.profile import (
    GENERIC_CONFIG,
    RunTemplates,
    WorkflowProfile,
    get_profile,
)
from tests.support.study import make_bundle, make_change

MODEL = "pypsa-eur"


def _eur() -> WorkflowProfile:
    profile = get_profile(MODEL)
    assert profile is not None
    return profile


def test_profile_renders_against_the_workdir_config(tmp_path: Path) -> None:
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.default.yaml").write_text(
        yaml.safe_dump({"run": {"name": "r"}, "planning_horizons": [2030, 2050]})
    )
    profile = _eur()

    cfg = effective_config(
        tmp_path, yaml.safe_dump(profile.run.base_config), profile.config
    )

    assert cfg["solving"]["solver"]["name"] == "highs"
    assert render_templates(profile.run.targets, cfg, profile.run.run_dir) == [
        "resources/r/networks/composed_2030.nc",
        "resources/r/networks/composed_2050.nc",
        "results/r/networks/solved_2030.nc",
        "results/r/networks/solved_2050.nc",
        "cell_capacity_factors",
        "availability_rasters",
    ]


def test_effective_config_layers_default_installed_and_overlay(tmp_path: Path) -> None:
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.default.yaml").write_text(
        yaml.safe_dump({"run": {"name": "default"}, "scenario": {"opts": [""]}})
    )
    (tmp_path / "config" / "config.yaml").write_text(
        yaml.safe_dump({"run": {"name": "installed"}, "countries": ["GB"]})
    )
    overlay_text = yaml.safe_dump({"run": {"name": "overlay"}})

    cfg = effective_config(tmp_path, overlay_text, GENERIC_CONFIG)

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
    with pytest.raises(UnprocessableError, match=r"scenario\.missing"):
        render_templates(["base_{scenario.missing}.nc"], {"scenario": {}})


# --- run_targets / verify_pairs ----------------------------------------------


def _profile() -> WorkflowProfile:
    return WorkflowProfile(
        id=MODEL,
        display_name="X",
        repo_url="https://example.org/x",
        pinned_ref="abc",
        run=RunTemplates(
            targets=("all",),
            verify={"prepared": "resources/base.nc", "solved": "results/base.nc"},
        ),
        specs={"keys": ()},
    )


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


@pytest.mark.parametrize(
    ("run", "expected"),
    [
        ({"name": "r"}, "results/r/networks/solved_2030.nc"),
        ({"name": ""}, "results/networks/solved_2030.nc"),
        ({"name": "r", "prefix": "p"}, "results/p/r/networks/solved_2030.nc"),
        ({"name": "", "prefix": "p"}, "results/p/networks/solved_2030.nc"),
    ],
)
def test_profile_renders_the_run_dir_like_pypsa_eur(
    run: dict[str, str], expected: str
) -> None:
    cfg = {"run": run, "planning_horizons": [2030]}

    profile = _eur()

    assert expected in render_templates(profile.run.targets, cfg, profile.run.run_dir)


def test_pypsa_eur_profile_derives_composed_and_solved_targets() -> None:
    profile = _eur()

    assert profile.run.base_config == {
        "solving": {"solver": {"name": "highs", "options": "highs-default"}}
    }
    assert render_templates(
        profile.run.targets,
        {"run": {"name": "r"}, "planning_horizons": [2030]},
        profile.run.run_dir,
    ) == [
        "resources/r/networks/composed_2030.nc",
        "results/r/networks/solved_2030.nc",
        "cell_capacity_factors",
        "availability_rasters",
    ]


def test_run_dir_is_not_derived_without_run_dir_keys() -> None:
    with pytest.raises(UnprocessableError, match="run_dir"):
        render_templates(["x/{run_dir}y"], {"run": {"name": "r"}})


def test_no_profile_leaves_only_the_invocations_entries() -> None:
    invocation = Invocation(
        extra_targets=["t.nc"],
        verify_networks=[VerifyNetwork(stage="solved", path="results/n.nc")],
    )

    assert run_targets(None, None) == []
    assert verify_pairs(None, None) == []
    assert run_targets(None, invocation) == ["t.nc"]
    assert verify_pairs(None, invocation) == [("solved", "results/n.nc")]


# --- build_run_spec ------------------------------------------------------------


def _workdir(tmp_path: Path) -> Path:
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.default.yaml").write_text(
        yaml.safe_dump({"run": {"name": "r"}, "planning_horizons": [2030]})
    )
    return tmp_path


def test_build_run_spec_folds_a_change_onto_the_base_config(tmp_path: Path) -> None:
    profile = _eur()
    bundle = make_bundle(
        make_change(
            "planning_horizons", [2040], rung="L0", book="specs", card="countries"
        )
    )

    spec = build_run_spec(_workdir(tmp_path), profile, bundle)

    config = yaml.safe_load(spec.config_text)
    assert config["planning_horizons"] == [2040]
    assert config["solving"] == profile.run.base_config["solving"]


def test_build_run_spec_leaves_the_profiles_base_config_untouched(
    tmp_path: Path,
) -> None:
    profile = _eur()
    before = yaml.safe_dump(profile.run.base_config)

    build_run_spec(
        _workdir(tmp_path),
        profile,
        make_bundle(
            make_change(
                "solving.solver.name",
                "gurobi",
                rung="L0",
                book="specs",
                card="countries",
            )
        ),
    )

    assert yaml.safe_dump(profile.run.base_config) == before


def test_build_run_spec_renders_targets_and_verify_against_the_folded_config(
    tmp_path: Path,
) -> None:
    profile = _eur()
    bundle = make_bundle(
        make_change(
            "planning_horizons", [2040], rung="L0", book="specs", card="countries"
        )
    )

    spec = build_run_spec(_workdir(tmp_path), profile, bundle)

    assert spec.targets == [
        "resources/r/networks/composed_2040.nc",
        "results/r/networks/solved_2040.nc",
        "cell_capacity_factors",
        "availability_rasters",
    ]
    assert spec.verify == [
        VerifyNetwork(stage="prepared", path="resources/r/networks/composed_2040.nc"),
        VerifyNetwork(stage="solved", path="results/r/networks/solved_2040.nc"),
    ]


def test_build_run_spec_without_a_profile_uses_the_invocation_only(
    tmp_path: Path,
) -> None:
    invocation = Invocation(
        extra_targets=["out/{run.name}.nc"],
        verify_networks=[VerifyNetwork(stage="solved", path="out/{run.name}.nc")],
    )

    spec = build_run_spec(
        _workdir(tmp_path),
        None,
        make_bundle(
            make_change("run.name", "z", rung="L0", book="specs", card="countries"),
            invocation=invocation,
        ),
    )

    assert yaml.safe_load(spec.config_text) == {"run": {"name": "z"}}
    assert spec.targets == ["out/z.nc"]
    assert spec.verify == [VerifyNetwork(stage="solved", path="out/z.nc")]

"""Unit tests for deep_merge and compute_deviations.

The merge follows snakemake's update_config (non-dict values, lists included,
replaced wholesale). compute_deviations emits only the leaves where the merged
tree deviates from the stock default, as dotted paths.
"""

from __future__ import annotations

import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.services.projects.config_deviations import (
    compute_deviations,
    deep_merge,
)


def _by_path(deviations: list) -> dict:
    return {d.path: d for d in deviations}


# --- deep_merge ----------------------------------------------------------


def test_deep_merge_recurses_into_nested_dicts() -> None:
    base = {"a": {"x": 1, "y": 2}}
    override = {"a": {"y": 3}}
    assert deep_merge(base, override) == {"a": {"x": 1, "y": 3}}


def test_deep_merge_replaces_lists_wholesale() -> None:
    base = {"a": [1, 2, 3]}
    override = {"a": [9]}
    assert deep_merge(base, override) == {"a": [9]}


def test_deep_merge_does_not_mutate_inputs() -> None:
    base = {"a": {"x": 1}}
    override = {"a": {"y": 2}}
    deep_merge(base, override)
    assert base == {"a": {"x": 1}}
    assert override == {"a": {"y": 2}}


def test_deep_merge_dict_replaces_scalar() -> None:
    base = {"a": 1}
    override = {"a": {"nested": 2}}
    assert deep_merge(base, override) == {"a": {"nested": 2}}


# --- compute_deviations --------------------------------------------------


def test_nested_override_is_one_dotted_deviation() -> None:
    default = "solving:\n  solver:\n    name: gurobi\n    threads: 4\n"
    user = "solving:\n  solver:\n    name: glpk\n"
    deviations = compute_deviations(default, user)

    assert len(deviations) == 1
    dev = deviations[0]
    assert dev.path == "solving.solver.name"
    assert dev.default == "gurobi"
    assert dev.current == "glpk"


def test_list_is_replaced_as_single_deviation() -> None:
    default = "countries: [DE, FR]\n"
    user = "countries: [DE, FR, BE]\n"
    deviations = compute_deviations(default, user)

    assert len(deviations) == 1
    assert deviations[0].path == "countries"
    assert deviations[0].default == ["DE", "FR"]
    assert deviations[0].current == ["DE", "FR", "BE"]


def test_key_absent_from_defaults_has_none_default() -> None:
    default = "a: 1\n"
    user = "a: 1\nb: 2\n"
    deviations = compute_deviations(default, user)

    assert len(deviations) == 1
    assert deviations[0].path == "b"
    assert deviations[0].default is None
    assert deviations[0].current == 2


def test_identical_configs_have_no_deviations() -> None:
    config = "solving:\n  solver:\n    name: gurobi\ncountries: [DE]\n"
    assert compute_deviations(config, config) == []


def test_snakemake_style_partial_nesting_merges() -> None:
    default = (
        "solving:\n  solver:\n    name: gurobi\n    options: default\n  mem_mb: 1000\n"
    )
    # User touches only the solver name. Siblings keep their defaults.
    user = "solving:\n  solver:\n    name: glpk\n"
    deviations = compute_deviations(default, user)

    paths = _by_path(deviations)
    assert set(paths) == {"solving.solver.name"}
    assert paths["solving.solver.name"].current == "glpk"


def test_new_nested_subtree_emits_leaf_with_none_default() -> None:
    default = "a: 1\n"
    user = "a: 1\nextra:\n  deep:\n    value: 7\n"
    deviations = compute_deviations(default, user)

    assert len(deviations) == 1
    assert deviations[0].path == "extra.deep.value"
    assert deviations[0].default is None
    assert deviations[0].current == 7


def test_empty_yaml_is_treated_as_empty_mapping() -> None:
    assert compute_deviations("", "") == []
    deviations = compute_deviations("", "a: 1\n")
    assert len(deviations) == 1
    assert deviations[0].path == "a"
    assert deviations[0].default is None
    assert deviations[0].current == 1


def test_unparseable_yaml_raises_config_parse_error() -> None:
    with pytest.raises(UnprocessableError):
        compute_deviations("a: [1, 2", "a: 1\n")


def test_non_mapping_top_level_raises_config_parse_error() -> None:
    with pytest.raises(UnprocessableError, match="config must be a YAML mapping"):
        compute_deviations("- just\n- a\n- list\n", "a: 1\n")

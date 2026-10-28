"""The shared config dict helpers in `backend/workflows/config.py`."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pypsa_app.backend.workflows.config import (
    MISSING,
    deep_get,
    deep_merge,
    deep_set,
    first_present,
)

if TYPE_CHECKING:
    from pathlib import Path


def test_merge_recurses_and_replaces_lists() -> None:
    base = {"a": {"x": 1, "y": [1, 2]}, "b": 1}
    merged = deep_merge(base, {"a": {"y": [3]}, "c": 2})
    assert merged == {"a": {"x": 1, "y": [3]}, "b": 1, "c": 2}


def test_merge_mutates_neither_input() -> None:
    base = {"a": {"x": 1}, "l": [1]}
    overlay = {"a": {"z": [2]}}
    merged = deep_merge(base, overlay)
    merged["a"]["x"] = 9
    merged["a"]["z"].append(3)
    merged["l"].append(2)
    assert base == {"a": {"x": 1}, "l": [1]}
    assert overlay == {"a": {"z": [2]}}


def test_merge_replaces_scalar_with_dict_and_dict_with_scalar() -> None:
    assert deep_merge({"a": 1}, {"a": {"b": 2}}) == {"a": {"b": 2}}
    assert deep_merge({"a": {"b": 2}}, {"a": 1}) == {"a": 1}


def test_get_returns_missing_for_absent_leaf_and_scalar_intermediate() -> None:
    cfg = {"a": {"b": 1}}
    assert deep_get(cfg, "a.c") is MISSING
    assert deep_get(cfg, "x") is MISSING
    assert deep_get(cfg, "a.b.c") is MISSING


def test_get_returns_none_for_null_value() -> None:
    assert deep_get({"a": {"b": None}}, "a.b") is None


def test_get_resolves_int_keys() -> None:
    cfg = {"co2_budget": {2030: 0.5}}
    assert deep_get(cfg, "co2_budget.2030") == 0.5
    assert deep_get(cfg, "co2_budget.2040") is MISSING


def test_get_prefers_string_key_when_both_exist() -> None:
    cfg = {"co2_budget": {"2030": "str", 2030: "int"}}
    assert deep_get(cfg, "co2_budget.2030") == "str"


def test_set_creates_nested_dicts() -> None:
    cfg: dict[str, Any] = {}
    deep_set(cfg, "a.b.c", 1)
    assert cfg == {"a": {"b": {"c": 1}}}


def test_set_overwrites_scalar_intermediate_and_leaf() -> None:
    cfg: dict[str, Any] = {"a": 1, "x": {"y": 1}}
    deep_set(cfg, "a.b", 2)
    deep_set(cfg, "x.y", 3)
    assert cfg == {"a": {"b": 2}, "x": {"y": 3}}


def test_first_present_picks_first_existing_candidate(tmp_path: Path) -> None:
    (tmp_path / "b.yaml").write_text("")
    (tmp_path / "c.yaml").write_text("")
    assert first_present(tmp_path, ["a.yaml", "b.yaml", "c.yaml"]) == "b.yaml"


def test_first_present_returns_none_when_absent(tmp_path: Path) -> None:
    (tmp_path / "dir.yaml").mkdir()
    assert first_present(tmp_path, ["a.yaml", "dir.yaml"]) is None

"""Dict helpers for workflow configs: merge, dotted get/set, first-present file.

A leaf module: standard library only.
"""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

# An absent path, distinct from a key that legitimately holds null.
MISSING: object = object()


def deep_merge(base: Mapping[str, Any], overlay: Mapping[str, Any]) -> dict[str, Any]:
    """Merge `overlay` over `base` the way snakemake's `update_config` does.

    Dicts merge recursively, anything else is replaced by a deep copy of the overlay value.
    """
    out = copy.deepcopy(dict(base))
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _dict_key(node: dict[Any, Any], part: str) -> Any:
    """Resolve a path segment to the int key YAML parsed, when the node holds one."""
    if part in node:
        return part
    if part.lstrip("-").isdigit() and int(part) in node:
        return int(part)
    return part


def deep_get(cfg: Any, dotted: str) -> Any:
    """Walk a dotted path, `MISSING` for an absent key or a non-dict intermediate."""
    node = cfg
    for part in dotted.split("."):
        if not isinstance(node, dict):
            return MISSING
        key = _dict_key(node, part)
        if key not in node:
            return MISSING
        node = node[key]
    return node


def deep_set(mapping: dict[str, Any], dotted: str, value: Any) -> None:
    """Set a dotted path, creating nested dicts and replacing non-dict intermediates."""
    parts = dotted.split(".")
    node = mapping
    for part in parts[:-1]:
        child = node.get(part)
        if not isinstance(child, dict):
            child = {}
            node[part] = child
        node = child
    node[parts[-1]] = value


def first_present(root: Path, candidates: Sequence[str]) -> str | None:
    """The first candidate (relative string) that is a file under `root`."""
    return next((c for c in candidates if (root / c).is_file()), None)

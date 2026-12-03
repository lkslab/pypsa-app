"""Fold `-Input`/`-Output` component pairs that recursive types split from one shape."""

import json
import re
from typing import Any

__all__ = ["fold_mode_pairs"]

_INPUT = "-Input"
_OUTPUT = "-Output"


def _pairs(schemas: dict[str, Any]) -> set[str]:
    return {
        name[: -len(_INPUT)]
        for name in schemas
        if name.endswith(_INPUT) and name[: -len(_INPUT)] + _OUTPUT in schemas
    }


def _fold_refs(text: str, bases: set[str]) -> str:
    def repl(match: re.Match[str]) -> str:
        base = match.group(1)
        return f'/schemas/{base}"' if base in bases else match.group(0)

    return re.sub(r'/schemas/([^"/]+?)(?:-Input|-Output)"', repl, text)


def fold_mode_pairs(spec: dict[str, Any]) -> dict[str, Any]:
    """Merge every pair whose two bodies agree."""
    schemas = spec.get("components", {}).get("schemas", {})
    foldable = _pairs(schemas)
    while True:
        keep = {
            base
            for base in foldable
            if _fold_refs(json.dumps(schemas[base + _INPUT], sort_keys=True), foldable)
            == _fold_refs(json.dumps(schemas[base + _OUTPUT], sort_keys=True), foldable)
        }
        if keep == foldable:
            break
        foldable = keep
    if not foldable:
        return spec
    for base in foldable:
        schemas[base] = schemas.pop(base + _INPUT)
        del schemas[base + _OUTPUT]
    folded: dict[str, Any] = json.loads(_fold_refs(json.dumps(spec), foldable))
    return folded

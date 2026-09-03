"""Shared paths and the card-rendering helper for the plot QA harness."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from tests.plots.cards import CardCase

_TESTS = Path(__file__).resolve().parent.parent
FIXTURES = _TESTS / "fixtures" / "plots"
NETWORK = FIXTURES / "results" / "baseline" / "networks" / "eur_mini.nc"
EXPECTED = FIXTURES / "expected"
BASEMAPS = _TESTS / "fixtures" / "knowledge" / "basemaps"

_SOURCE = {"kind": "network", "path": "eur_mini.nc"}


def render_card(case: CardCase, outdir: Path) -> subprocess.CompletedProcess[str]:
    """Render one CardCase's card into outdir as a subprocess, mirroring
    the real caller: `sys.executable -m pypsa_app.plots.cards.<card>`."""
    module = f"pypsa_app.plots.cards.{case.card}"
    cmd = [
        sys.executable,
        "-m",
        module,
        "--outdir",
        str(outdir),
        "--basemaps",
        str(BASEMAPS),
    ]
    if case.params:
        cmd += ["--params", json.dumps(case.params)]

    if case.mode == "single":
        cmd += [
            "--network",
            str(NETWORK),
            "--source",
            json.dumps(_SOURCE),
            "--reference",
            "none",
        ]
    elif case.mode == "ref":
        cmd += [
            "--network",
            str(NETWORK),
            "--source",
            json.dumps(_SOURCE),
            "--reference",
            str(NETWORK),
        ]
    elif case.mode == "multi":
        cmd += [
            "--networks",
            f"{NETWORK},{NETWORK}",
            "--sources",
            json.dumps([_SOURCE, _SOURCE]),
            "--labels",
            "a,b",
        ]
    elif case.mode == "compare_runs":
        cmd += [
            "--network",
            str(NETWORK),
            "--source",
            json.dumps(_SOURCE),
            "--network-b",
            str(NETWORK),
            "--source-b",
            json.dumps(_SOURCE),
        ]
    else:
        msg = f"unknown CardCase mode: {case.mode}"
        raise ValueError(msg)

    return subprocess.run(cmd, capture_output=True, text=True, timeout=120)


def numbers_match(
    pinned: Any, got: Any, path: str = "", rtol: float = 1e-6
) -> str | None:
    """Recursive compare, relative tolerance on floats. Key sets and list
    lengths must match. Returns the first mismatch found, or None."""
    if isinstance(pinned, dict) and isinstance(got, dict):
        for k in sorted(set(pinned) | set(got)):
            if k not in pinned or k not in got:
                where = "got" if k in got else "pin"
                return f"{path}.{k}: only in {where}"
            mismatch = numbers_match(pinned[k], got[k], f"{path}.{k}", rtol)
            if mismatch:
                return mismatch
        return None
    if isinstance(pinned, list) and isinstance(got, list):
        if len(pinned) != len(got):
            return f"{path}: length {len(pinned)} != {len(got)}"
        for i, (a, b) in enumerate(zip(pinned, got, strict=True)):
            mismatch = numbers_match(a, b, f"{path}[{i}]", rtol)
            if mismatch:
                return mismatch
        return None
    if (
        isinstance(pinned, int | float)
        and isinstance(got, int | float)
        and not isinstance(pinned, bool)
        and not isinstance(got, bool)
    ):
        tol = rtol * max(abs(pinned), abs(got), 1e-9)
        return None if abs(pinned - got) <= tol else f"{path}: {pinned} != {got}"
    return None if pinned == got else f"{path}: {pinned!r} != {got!r}"

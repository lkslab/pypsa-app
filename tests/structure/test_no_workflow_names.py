"""App code names no workflow; the end goal is that the app runs every
supported upstream PyPSA workflow. Per-workflow knowledge has three homes: the
app-side profile, the workflow's root `workdir-layout.yaml` and the knowledge tree
per model, so adding a workflow is a profile, a layout file and a knowledge
model, no Python.

The rule scans every `.py` file under `src/` for a workflow name (`pypsa-eur`,
`pypsa-earth`, `pypsa-usa` or an underscore spelling, any case), in code,
strings, docstrings and comments alike. The knowledge tree
(`src/pypsa_app/knowledge`) and the profiles directory are those homes and
are skipped; the files in `EXEMPT` must name a workflow, each for the reason
given.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from tests.structure.walker import SRC_ROOT, py_files

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

WORKFLOW_NAME = re.compile(r"pypsa[-_](?:eur|earth|usa)", re.IGNORECASE)

# Paths relative to `src/` holding workflow knowledge by design.
HOMES = ("pypsa_app/knowledge", "pypsa_app/backend/workflows/profiles")

# Path relative to `src/` -> why it must name a workflow.
EXEMPT: dict[str, str] = {
    "pypsa_app/backend/settings.py": (
        "`default_workflow`: the product default is a profile id, and stays "
        "configurable"
    ),
    "knowledge/cards.py": (
        "the `Model` vocabulary: the knowledge package names the models it has "
        "cards for"
    ),
}


def workflow_names(root: Path, exempt: Mapping[str, str] = EXEMPT) -> list[str]:
    """`path:line` of every workflow name outside `HOMES` and `exempt`."""
    found = []
    for path in py_files(root):
        relative = path.relative_to(root).as_posix()
        if relative in exempt or any(relative.startswith(f"{home}/") for home in HOMES):
            continue
        lines = path.read_text(encoding="utf-8").splitlines()
        found.extend(
            f"{relative}:{number} -> {match.group()}"
            for number, line in enumerate(lines, 1)
            for match in WORKFLOW_NAME.finditer(line)
        )
    return found


def test_app_code_names_no_workflow() -> None:
    assert workflow_names(SRC_ROOT) == []


def test_planted_workflow_name_is_reported(tmp_path: Path) -> None:
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "a.py").write_text(
        '"""Reads PyPSA-Eur."""\n\nX = "pypsa_usa"\n'
    )
    profiles = tmp_path / "pypsa_app" / "backend" / "workflows" / "profiles"
    profiles.mkdir(parents=True)
    (profiles / "b.py").write_text('X = "pypsa-eur"\n')
    knowledge = tmp_path / "pypsa_app" / "knowledge"
    knowledge.mkdir()
    (knowledge / "c.py").write_text('X = "pypsa-eur"\n')

    assert workflow_names(tmp_path) == [
        "pkg/a.py:1 -> PyPSA-Eur",
        "pkg/a.py:3 -> pypsa_usa",
    ]


def test_exempt_file_passes(tmp_path: Path) -> None:
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "a.py").write_text('X = "pypsa-earth"\n')

    assert workflow_names(tmp_path) == ["pkg/a.py:1 -> pypsa-earth"]
    assert workflow_names(tmp_path, {"pkg/a.py": "planted"}) == []


def test_exempt_keys_exist() -> None:
    assert [key for key in EXEMPT if not (SRC_ROOT / key).is_file()] == []

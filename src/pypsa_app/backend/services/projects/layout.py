"""The workflow's declared layout: a root ``pypsa-app.yaml`` with ``pull`` and ``keep``.

Pure text parsing, no path access. ``pull`` lists the rsync patterns a remote
run brings back to the hub, ``keep`` the ones its push never deletes from the
cluster mirror. Every failure is a 422 naming the file and the key, never a
filesystem path.
"""

from __future__ import annotations

import re

import yaml
from pydantic import BaseModel, ConfigDict

from pypsa_app.backend.errors import DomainError

LAYOUT_FILE = "pypsa-app.yaml"
_LIST_KEYS = ("pull", "keep")


class WorkflowLayoutError(DomainError):
    """The workflow's ``pypsa-app.yaml`` is malformed."""

    status_code = 422


class WorkflowLayout(BaseModel):
    """What the workflow declares: ``pull`` None means pull everything."""

    model_config = ConfigDict(extra="forbid")

    pull: list[str] | None = None
    keep: list[str] = []


def escape_pattern(path: str) -> str:
    """`path` as an rsync pattern matching only itself.

    rsync reads a backslash as an escape only in a pattern holding a wildcard.
    """
    if not any(char in path for char in "*?["):
        return path
    return re.sub(r"([\\*?\[])", r"\\\1", path)


def parse_layout(text: str) -> WorkflowLayout:
    """Parse the file's text. An empty file is a declared, empty layout."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        msg = f"{LAYOUT_FILE} is not valid YAML"
        raise WorkflowLayoutError(msg) from e
    if data is None:
        return WorkflowLayout()
    if not isinstance(data, dict):
        msg = f"{LAYOUT_FILE} must be a mapping"
        raise WorkflowLayoutError(msg)
    for key, value in data.items():
        if key not in _LIST_KEYS:
            msg = f"{LAYOUT_FILE}: unknown key {key!r}"
            raise WorkflowLayoutError(msg)
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            msg = f"{LAYOUT_FILE}: {key!r} must be a list of strings"
            raise WorkflowLayoutError(msg)
    return WorkflowLayout(**data)

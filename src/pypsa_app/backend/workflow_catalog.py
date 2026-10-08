"""The workflow catalog, which model ids map to a repo and a pinned ref.

Pure data plus lookup, no settings import, no I/O. This is the only place a
model id maps to a repo. Keyed by ``ModelName`` but deliberately not total
over it, ``pypsa-earth`` has no entry yet.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pypsa_app.backend.referee.bundle import ModelName


@dataclass(frozen=True)
class WorkflowEntry:
    """A known model workflow: its repo, pinned ref and retrieved-input roots."""

    model: ModelName
    display_name: str
    repo_url: str
    pinned_ref: str
    # Workdir-relative directories, trailing slash, that the workflow
    # retrieves into rather than versions. A remote compute backend leaves
    # them on the executing side.
    retrieved_inputs: tuple[str, ...] = ()


CATALOG: dict[ModelName, WorkflowEntry] = {
    "pypsa-eur": WorkflowEntry(
        model="pypsa-eur",
        display_name="PyPSA-Eur",
        repo_url="https://github.com/lkslab/pypsa-eur",
        pinned_ref="204f6244350a734503dbb0a82022fd52f53cf250",
        retrieved_inputs=("data/", "cutouts/"),
    ),
}


def get_entry(name: str) -> WorkflowEntry | None:
    """The catalog entry for ``name``, or ``None`` if it isn't a known model."""
    for model, entry in CATALOG.items():
        if model == name:
            return entry
    return None


def entry_for_url(url: str) -> WorkflowEntry | None:
    """The catalog entry whose model id is `url`'s repo basename.

    Matches any owner, so upstream and a fork resolve alike. Takes https and
    scp-like (`git@host:owner/repo.git`) forms, case-insensitively.
    """
    name = re.split(r"[/:]", url.strip().rstrip("/"))[-1]
    name = name.removesuffix(".git").lower()
    return get_entry(name) if name else None


def catalog_entries() -> list[WorkflowEntry]:
    """Every curated workflow entry."""
    return list(CATALOG.values())


def supported_ids() -> list[str]:
    """Every known model id, for a 422 "unsupported model" message."""
    return list(CATALOG.keys())


__all__ = [
    "CATALOG",
    "WorkflowEntry",
    "catalog_entries",
    "entry_for_url",
    "get_entry",
    "supported_ids",
]

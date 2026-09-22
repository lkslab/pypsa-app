"""The workflow catalog, which model ids map to a repo, ref and token setting.

Pure data plus lookup, no settings import, no I/O. This is the only place a
model id maps to a repo. Keyed by ``ModelName`` but deliberately not total
over it, ``pypsa-earth`` has no entry yet.
"""

from __future__ import annotations

import urllib.parse
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pypsa_app.backend.referee.bundle import ModelName


@dataclass(frozen=True)
class WorkflowEntry:
    """A known model workflow: its repo, pinned ref and access token setting.

    ``token_setting`` names a ``Settings`` attribute holding the read token
    for a private repo; ``None`` for a public one.
    """

    model: ModelName
    display_name: str
    repo_url: str
    pinned_ref: str
    token_setting: str | None

    @property
    def private(self) -> bool:
        """Whether cloning this workflow needs a read token."""
        return self.token_setting is not None


CATALOG: dict[ModelName, WorkflowEntry] = {
    "pypsa-eur": WorkflowEntry(
        model="pypsa-eur",
        display_name="PyPSA-Eur",
        repo_url="https://github.com/lkslab/pypsa-eur",
        pinned_ref="82b13507314c2fbc5dd8b6c3a3ea99198ad98488",
        token_setting="pypsa_eur_workflow_token",  # noqa: S106 a Settings attribute name, not a secret
    ),
}


def get_entry(name: str) -> WorkflowEntry | None:
    """The catalog entry for ``name``, or ``None`` if it isn't a known model."""
    for model, entry in CATALOG.items():
        if model == name:
            return entry
    return None


def catalog_entries() -> list[WorkflowEntry]:
    """Every curated workflow entry."""
    return list(CATALOG.values())


def _normalized(url: str) -> tuple[str, str, str]:
    parsed = urllib.parse.urlparse(url)
    return (parsed.scheme, parsed.netloc, parsed.path.removesuffix(".git"))


def entry_for_url(url: str) -> WorkflowEntry | None:
    """The catalog entry whose ``repo_url`` matches ``url`` exactly.

    Matches on scheme, netloc and path, a trailing ``.git`` ignored on both
    sides, never on host alone: two repos on the same host are different
    workflows.
    """
    target = _normalized(url)
    for entry in CATALOG.values():
        if _normalized(entry.repo_url) == target:
            return entry
    return None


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

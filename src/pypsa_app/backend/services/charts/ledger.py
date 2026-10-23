"""The chart ledger: every catalogue plot over every ready network of a
project, each row drawable or not with the catalogue's reason.

Rows are computed, never stored: the record profile is cached per record
state and the catalogue is pure over it, so a ledger is a cheap function of
the project's records. The agent names a row by its id,
`<network path>#<plot slug>`, when it asks for a plot; the ranker scores rows;
the Results board keeps the ones that were drawn (lkslab/pypsa-app#495).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.kernel.record import record_version
from pypsa_app.backend.kernel.workdir import NetworkNotFoundError
from pypsa_app.backend.schemas.boards import LedgerNetwork, LedgerPlot, LedgerRow
from pypsa_app.backend.services.charts.catalogue import PLOTS, Plot, catalogue
from pypsa_app.backend.services.charts.profile import record_profile
from pypsa_app.backend.services.networks.store import (
    require_network,
    scan_project_networks,
)

if TYPE_CHECKING:
    from pathlib import Path

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.network import NetworkEntry

__all__ = [
    "LedgerRowNotFoundError",
    "ledger_for_path",
    "network_ledger",
    "plot_by_slug",
    "project_ledger",
    "record_rows",
    "resolve_row",
    "row_id",
    "split_row_id",
]

_SEPARATOR = "#"


class LedgerRowNotFoundError(NotFoundError):
    """No ledger row has the given id in this project."""

    def __init__(self, row_id: str) -> None:
        super().__init__(f"No plot {row_id!r} in this project's ledger")


def row_id(path: str, slug: str) -> str:
    """The ledger id of plot `slug` over the network at `path`."""
    return f"{path}{_SEPARATOR}{slug}"


def split_row_id(value: str) -> tuple[str, str]:
    """The network path and plot slug of a row id. Slugs carry no `#`, so the
    split is on the last one, whatever the path holds."""
    path, sep, slug = value.rpartition(_SEPARATOR)
    if not sep or not path or not slug:
        raise LedgerRowNotFoundError(value)
    return path, slug


def plot_by_slug(slug: str) -> Plot | None:
    """The catalogue plot with `slug`, or None."""
    return next((p for p in PLOTS if p.slug == slug), None)


def network_ledger(project: Project, entry: NetworkEntry) -> list[LedgerRow]:
    """Every catalogue plot over the ready network `entry`, in catalogue order."""
    record_dir = require_network(project, entry.path)
    profile = record_profile(record_dir)
    version = record_version(record_dir)
    network = LedgerNetwork(
        path=entry.path,
        name=entry.name,
        run_id=entry.run_id,
        origin=entry.origin,
        solved=profile.solved,
        horizon=profile.horizon,
    )
    rows: list[LedgerRow] = []
    for item in catalogue(profile, entry.path):
        plot = item.plot
        rows.append(
            LedgerRow(
                row_id=row_id(entry.path, plot.slug),
                network=network,
                plot=LedgerPlot(
                    slug=plot.slug, number=plot.number, name=plot.name, role=plot.role
                ),
                available=item.definition is not None,
                reason=item.skipped,
                definition=item.definition,
                record_version=version,
            )
        )
    return rows


def record_rows(record_dir: Path, path: str, name: str) -> list[LedgerRow]:
    """The ledger rows of a record directory alone, outside any project: what
    the replay harness and the corpus sweep read."""
    profile = record_profile(record_dir)
    version = record_version(record_dir)
    network = LedgerNetwork(
        path=path,
        name=name,
        run_id=None,
        origin="upload",
        solved=profile.solved,
        horizon=profile.horizon,
    )
    return [
        LedgerRow(
            row_id=row_id(path, item.plot.slug),
            network=network,
            plot=LedgerPlot(
                slug=item.plot.slug,
                number=item.plot.number,
                name=item.plot.name,
                role=item.plot.role,
            ),
            available=item.definition is not None,
            reason=item.skipped,
            definition=item.definition,
            record_version=version,
        )
        for item in catalogue(profile, path)
    ]


def _ready_entries(project: Project) -> list[NetworkEntry]:
    listing = scan_project_networks(project, live=False)
    return [e for e in listing.entries if e.state == "ready"]


def project_ledger(project: Project) -> list[LedgerRow]:
    """The ledger of every ready network in `project`, networks in listing
    order, plots in catalogue order."""
    rows: list[LedgerRow] = []
    for entry in _ready_entries(project):
        rows.extend(network_ledger(project, entry))
    return rows


def ledger_for_path(project: Project, path: str) -> list[LedgerRow]:
    """The ledger of the ready network at `path`, or `NetworkNotFoundError`."""
    entry = next((e for e in _ready_entries(project) if e.path == path), None)
    if entry is None:
        raise NetworkNotFoundError
    return network_ledger(project, entry)


def resolve_row(project: Project, value: str) -> LedgerRow:
    """The ledger row with id `value`, or `LedgerRowNotFoundError`."""
    path, slug = split_row_id(value)
    if plot_by_slug(slug) is None:
        raise LedgerRowNotFoundError(value)
    entry = next((e for e in _ready_entries(project) if e.path == path), None)
    if entry is None:
        raise LedgerRowNotFoundError(value)
    for row in network_ledger(project, entry):
        if row.plot.slug == slug:
            return row
    raise LedgerRowNotFoundError(value)  # pragma: no cover - every slug has a row

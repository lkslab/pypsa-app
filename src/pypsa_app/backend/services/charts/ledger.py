"""The chart ledger: every plot a scope can show, each row drawable or not
with the reason.

A network's rows are the results catalogue over its record
(lkslab/pypsa-app#495): computed, never stored, since the record profile is
cached per record state and the catalogue is pure over it. A run's or a
planned run's rows are the input catalogue (#496), drawable when the app's
dataset store holds the dataset at the version the pinned workflow asks for.
A run's comparison rows are the comparison catalogue over its scenario
networks, side by side. The agent names a row by its id when it asks for a
plot (`<network path>#<plot slug>`, `inputs/<run|planned>/<id>#<plot slug>`,
`compare/<run id>#<plot slug>`); the ranker scores rows; the boards keep the
ones that were drawn.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.kernel.record import record_version
from pypsa_app.backend.kernel.workdir import NetworkNotFoundError
from pypsa_app.backend.schemas.boards import (
    LedgerNetwork,
    LedgerPlot,
    LedgerRow,
    LedgerScope,
)
from pypsa_app.backend.services.charts.catalogue import PLOTS, Plot, catalogue
from pypsa_app.backend.services.charts.comparisons import comparisons
from pypsa_app.backend.services.charts.inputs.catalogue import (
    INPUT_PLOTS,
    input_definition,
)
from pypsa_app.backend.services.charts.profile import record_profile
from pypsa_app.backend.services.datasets.errors import DatasetError
from pypsa_app.backend.services.datasets.registry import dataset_spec
from pypsa_app.backend.services.datasets.store import dataset_state
from pypsa_app.backend.services.datasets.versions import (
    PinnedDefaults,
    pinned_defaults,
    resolve_version,
)
from pypsa_app.backend.services.networks.store import (
    require_network,
    scan_project_networks,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence
    from pathlib import Path

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.network import NetworkEntry

__all__ = [
    "COMPARE_ROW_PREFIX",
    "INPUT_ROW_PREFIX",
    "LedgerRowNotFoundError",
    "compare_ledger",
    "compare_scope",
    "compare_version",
    "input_ledger",
    "input_row_prefix",
    "is_compare_row",
    "is_input_row",
    "ledger_for_path",
    "network_ledger",
    "network_scope",
    "plot_by_slug",
    "project_ledger",
    "record_rows",
    "resolve_row",
    "row_id",
    "split_row_id",
]

_SEPARATOR = "#"
INPUT_ROW_PREFIX = "inputs/"
COMPARE_ROW_PREFIX = "compare/"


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


def input_row_prefix(scope: LedgerScope) -> str:
    """The row id head of a run's or planned run's input plots."""
    return f"{INPUT_ROW_PREFIX}{scope.kind}/{scope.id}"


def is_input_row(value: str) -> bool:
    """Whether a row id names an input plot."""
    return value.startswith(INPUT_ROW_PREFIX)


def is_compare_row(value: str) -> bool:
    """Whether a row id names a comparison of a run's scenarios."""
    return value.startswith(COMPARE_ROW_PREFIX)


def compare_scope(run_id: str, name: str) -> LedgerScope:
    """The scope of a run's Compare board."""
    return LedgerScope(kind="compare", id=run_id, name=name)


def compare_version(members: Sequence[NetworkEntry], records: Sequence[Path]) -> str:
    """A digest of a comparison's members and their record versions: what a
    comparison draws from, so a re-converted or another scenario redraws."""
    versions = ",".join(
        f"{e.path}={record_version(r)}" for e, r in zip(members, records, strict=True)
    )
    return f"compare:{hashlib.sha256(versions.encode()).hexdigest()[:16]}"


def compare_ledger(
    project: Project, scope: LedgerScope, members: Sequence[NetworkEntry]
) -> list[LedgerRow]:
    """Every comparison over `members`, in the order given (the reference
    first), in catalogue order. Its version is a digest of the members' record
    versions, so a re-converted scenario redraws."""
    records = [require_network(project, e.path) for e in members]
    profiles = [record_profile(r) for r in records]
    version = compare_version(members, records)
    prefix = f"{COMPARE_ROW_PREFIX}{scope.id}"
    return [
        LedgerRow(
            row_id=f"{prefix}{_SEPARATOR}{item.plot.slug}",
            scope=scope,
            plot=LedgerPlot(
                slug=item.plot.slug,
                number=item.plot.number,
                name=item.plot.name,
                role=item.plot.role,
                family="compare",
            ),
            available=item.definition is not None,
            reason=item.skipped,
            definition=item.definition,
            version=version,
        )
        for item in comparisons(profiles, [e.path for e in members])
    ]


def network_scope(path: str, name: str) -> LedgerScope:
    """The scope of a network's Results board."""
    return LedgerScope(kind="network", id=path, name=name)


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
    scope = network_scope(entry.path, entry.name)
    rows: list[LedgerRow] = []
    for item in catalogue(profile, entry.path):
        plot = item.plot
        rows.append(
            LedgerRow(
                row_id=row_id(entry.path, plot.slug),
                scope=scope,
                network=network,
                plot=LedgerPlot(
                    slug=plot.slug, number=plot.number, name=plot.name, role=plot.role
                ),
                available=item.definition is not None,
                reason=item.skipped,
                definition=item.definition,
                version=version,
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
            scope=network_scope(path, name),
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
            version=version,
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


def _pinned() -> tuple[PinnedDefaults | None, str | None]:
    try:
        return pinned_defaults(), None
    except DatasetError as exc:
        return None, exc.detail


def input_ledger(
    scope: LedgerScope, *, fetching: Collection[tuple[str, str]] = ()
) -> list[LedgerRow]:
    """Every input plot for a run's or planned run's `scope`, in catalogue
    order: drawable when the store holds its dataset at the pinned version
    (the scope's cutout for a weather-cell plot), else with the reason.
    `fetching` names the (dataset, version) pairs a fetch holds."""
    defaults, unreadable = _pinned()
    prefix = input_row_prefix(scope)
    rows: list[LedgerRow] = []
    for plot in INPUT_PLOTS:
        spec = dataset_spec(plot.dataset)
        assert spec is not None  # noqa: S101 - every input plot names a kept dataset
        version: str | None = None
        reason = unreadable
        if defaults is not None:
            try:
                version = resolve_version(
                    spec, scope.cutout if spec.synthetic else None, defaults
                )
            except DatasetError as exc:
                reason = exc.detail
        available = False
        if version is not None:
            state = dataset_state(
                plot.dataset, version, fetching=(plot.dataset, version) in fetching
            )
            available, reason = state.present, state.reason
        rows.append(
            LedgerRow(
                row_id=f"{prefix}{_SEPARATOR}{plot.slug}",
                scope=scope,
                plot=LedgerPlot(
                    slug=plot.slug,
                    number=plot.number,
                    name=plot.name,
                    role=plot.role,
                    family="inputs",
                ),
                available=available,
                reason=None if available else reason,
                definition=(
                    input_definition(plot, scope.countries, scope.cutout)
                    if available
                    else None
                ),
                version=f"{plot.dataset}:{version or 'unknown'}",
            )
        )
    return rows

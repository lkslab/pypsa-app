"""The scopes of the Inputs board: a study session's planned run and the run
it becomes (lkslab/pypsa-app#496).

A study session has a planned run from its first turn until its first bundle
run is dispatched; its input maps frame the countries the specs have
settled. Dispatching moves the planned board under the run
(`services/agent/bundle.py dispatch_staged`), whose maps then frame the
run's own countries. A session is a study while the `study` skill is in
effect, however it was loaded (the model on the user's yes), and stays one
once closed; the landing tile it was opened from plays no part. The skill
lands in `AgentSession.skills` when the loading turn persists
(`turn_sink` → `skills.record_loads`), so the planned run and its input
plots appear from the turn after the load.
"""

from __future__ import annotations

import logging
import re
import uuid
from typing import TYPE_CHECKING, Any, Final

import yaml
from sqlalchemy import select

from pypsa_app.backend.kernel.workdir import bundle_run_key, run_label
from pypsa_app.backend.models import AgentSession, Run
from pypsa_app.backend.referee.specs import settled_entries
from pypsa_app.backend.schemas.agent import STUDY_SKILL
from pypsa_app.backend.schemas.boards import BoardScope, LedgerScope, PlannedRun
from pypsa_app.backend.schemas.turn import RunComparisons, StudyInputs
from pypsa_app.backend.services.agent.artifacts import SPECS, peek_session_artifact
from pypsa_app.backend.services.agent.bundle import (
    scenario_network_names,
    session_bundle_runs,
)
from pypsa_app.backend.services.agent.stage import study_stage
from pypsa_app.backend.services.charts.board import list_board, rescope
from pypsa_app.backend.services.charts.comparisons import order_networks
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.inputs.catalogue import INPUT_SOURCES
from pypsa_app.backend.services.charts.ledger import (
    COMPARE_ROW_PREFIX,
    INPUT_ROW_PREFIX,
    LedgerRowNotFoundError,
    compare_ledger,
    compare_scope,
    input_ledger,
    input_row_prefix,
    is_compare_row,
    is_input_row,
    ledger_for_path,
    resolve_row,
    split_row_id,
)
from pypsa_app.backend.services.charts.profile import record_profile
from pypsa_app.backend.services.datasets.errors import DatasetError
from pypsa_app.backend.services.datasets.queue import (
    fetching_versions,
    queue_missing,
)
from pypsa_app.backend.services.datasets.store import dataset_state
from pypsa_app.backend.services.networks.store import (
    optional_network,
    require_network,
    run_networks,
    scan_project_networks,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.boards import LedgerRow
    from pypsa_app.backend.schemas.charts import ChartDefinition
    from pypsa_app.backend.schemas.network import NetworkEntry

__all__ = [
    "PLANNED_NAME",
    "carry_over",
    "planned_run",
    "planned_scope",
    "queue_missing_inputs",
    "resolve_any_row",
    "run_countries",
    "run_scope",
    "scope_ledger",
    "session_scope",
    "study_inputs",
]

logger = logging.getLogger(__name__)

PLANNED_NAME: Final = "Planned run"


def _codes(value: Any) -> list[str] | None:
    """A countries value as ISO codes; None for `all`, unset or malformed."""
    if isinstance(value, list) and value and all(isinstance(c, str) for c in value):
        return [c.upper() for c in value]
    return None


def specs_countries(specs_text: str | None) -> list[str] | None:
    """The countries the specs have settled, None while unsettled or `all`."""
    if not specs_text:
        return None
    return _codes(settled_entries(specs_text).get("countries"))


def _is_study(session: AgentSession) -> bool:
    """The study skill in effect, or a study that ran and closed."""
    return STUDY_SKILL in (session.skills or []) or session.study_closed_at is not None


def planned_scope(project: Project, session: AgentSession) -> LedgerScope:
    """The planned run's scope, framed on the countries the specs settled."""
    specs = peek_session_artifact(project, session.id, SPECS)
    return LedgerScope(
        kind="planned",
        id=str(session.id),
        name=PLANNED_NAME,
        countries=specs_countries(specs),
    )


def _run_config(run: Run) -> dict[str, Any]:
    if not run.config_snapshot:
        return {}
    try:
        loaded = yaml.safe_load(run.config_snapshot)
    except yaml.YAMLError:
        return {}
    return loaded if isinstance(loaded, dict) else {}


def run_countries(run: Run) -> list[str] | None:
    """The countries a run's config names, None for its workflow's default."""
    return _codes(_run_config(run).get("countries"))


def run_scope(run: Run) -> LedgerScope:
    """A run's scope, framed on its config's countries and cutout."""
    config = _run_config(run)
    atlite = config.get("atlite")
    cutout = atlite.get("default_cutout") if isinstance(atlite, dict) else None
    key = bundle_run_key(run.configfile or "")
    name = f"Run {key.submission}" if key is not None else run_label(run)
    return LedgerScope(
        kind="run",
        id=str(run.id),
        name=name,
        countries=_codes(config.get("countries")),
        cutout=cutout if isinstance(cutout, str) and cutout else None,
    )


def session_scope(
    db: Session, project: Project, session_id: uuid.UUID
) -> LedgerScope | None:
    """The Inputs scope a study session's turns put plots on: its planned run
    until a bundle run exists, then its newest run; None for a session that
    is not a study."""
    session = db.get(AgentSession, session_id)
    if session is None or session.project_id != project.id or not _is_study(session):
        return None
    runs = session_bundle_runs(db, session_id)
    if runs:
        return run_scope(runs[-1])
    return planned_scope(project, session)


def planned_run(db: Session, project: Project) -> PlannedRun | None:
    """The project's planned run for the Runs list: its newest open study
    session with no bundle run yet, or None."""
    # `skills` is JSON, so the study filter runs in Python.
    sessions = db.scalars(
        select(AgentSession)
        .where(
            AgentSession.project_id == project.id,
            AgentSession.study_closed_at.is_(None),
        )
        .order_by(AgentSession.created_at.desc())
    )
    for session in sessions:
        if not _is_study(session) or session_bundle_runs(db, session.id):
            continue
        scope = planned_scope(project, session)
        return PlannedRun(
            session_id=session.id,
            name=PLANNED_NAME,
            stage=study_stage(db, project, session.id),
            countries=scope.countries,
            created_at=session.created_at,
        )
    return None


def _uuid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


def _scope_for(db: Session, project: Project, scope: BoardScope) -> LedgerScope | None:
    ident = _uuid(scope.id)
    if ident is None:
        return None
    if scope.kind == "run":
        run = db.get(Run, ident)
        if run is None or run.project_id != project.id:
            return None
        return run_scope(run)
    session = db.get(AgentSession, ident)
    if session is None or session.project_id != project.id or not _is_study(session):
        return None
    return planned_scope(project, session)


def compare_members(db: Session, project: Project, run: Run) -> list[NetworkEntry]:
    """The networks a run's comparisons set side by side, in order: its
    solved scenario networks when it names two or more (a study's variants),
    else every solved network it wrote (a pathway's horizons). Ordered as the
    run's manifest lists its scenarios, else by planning horizon (the
    profile's, else a year in the record's path), else by name."""
    solved = [e for e in run_networks(project, run.id) if _solved(project, e)]
    named = [e for e in solved if e.role == "scenario"]
    members = named if len(named) >= 2 else solved  # noqa: PLR2004 a pair
    manifest = list(dict.fromkeys(scenario_network_names(db, run).values()))
    if members and all(e.name in manifest for e in members):
        return sorted(members, key=lambda e: manifest.index(e.name))
    members = sorted(members, key=lambda e: (_path_year(e.path), e.name, e.path))
    profiles = [record_profile(require_network(project, e.path)) for e in members]
    return [members[i] for i in order_networks(profiles, [e.path for e in members])]


_YEAR: Final = re.compile(r"(?<!\d)(20\d\d)(?!\d)")


def _path_year(path: str) -> int:
    """The year a record's path names (`solved_2040.record`), else a year past
    any, so a set without years keeps its name order."""
    found = _YEAR.findall(path)
    return int(found[-1]) if found else 9999


def _solved(project: Project, entry: NetworkEntry) -> bool:
    record = optional_network(project, entry.path)
    if record is None:
        return False
    try:
        return record_profile(record).solved
    except Exception:  # noqa: BLE001 - an unreadable record compares nothing
        logger.debug("record at %s not readable for a comparison", entry.path)
        return False


def run_compare_scope(run: Run) -> LedgerScope:
    """A run's Compare scope, named as its Inputs scope is."""
    return compare_scope(str(run.id), run_scope(run).name)


def scope_ledger(db: Session, project: Project, scope: BoardScope) -> list[LedgerRow]:
    """The ledger of a scope: a network's results plots, a run's or planned
    run's input plots, or a run's comparisons. An unknown run or session has
    no rows."""
    if scope.kind == "network":
        return ledger_for_path(project, scope.id)
    if scope.kind == "compare":
        ident = _uuid(scope.id)
        run = db.get(Run, ident) if ident is not None else None
        if run is None or run.project_id != project.id:
            return []
        return compare_ledger(
            project, run_compare_scope(run), compare_members(db, project, run)
        )
    named = _scope_for(db, project, scope)
    if named is None:
        return []
    return input_ledger(named, fetching=fetching_versions(db))


def resolve_any_row(db: Session, project: Project, value: str) -> LedgerRow:
    """The ledger row with id `value`, results or input, or
    `LedgerRowNotFoundError`."""
    if is_compare_row(value):
        head, slug = split_row_id(value)
        ident = head.removeprefix(COMPARE_ROW_PREFIX)
        scope = BoardScope(kind="compare", id=ident)
        for row in scope_ledger(db, project, scope):
            # the landing lists comparisons by number: `c04` names c04-...
            if slug in (row.plot.slug, row.plot.slug.partition("-")[0]):
                return row
        raise LedgerRowNotFoundError(value)
    if not is_input_row(value):
        return resolve_row(project, value)
    head, slug = split_row_id(value)
    kind, _, ident = head.removeprefix(INPUT_ROW_PREFIX).partition("/")
    if kind not in ("run", "planned") or not ident:
        raise LedgerRowNotFoundError(value)
    scope = BoardScope.model_validate({"kind": kind, "id": ident})
    for row in scope_ledger(db, project, scope):
        if row.plot.slug == slug:
            return row
    raise LedgerRowNotFoundError(value)


def queue_missing_inputs(db: Session, rows: Sequence[LedgerRow]) -> int:
    """Queue a fetch of every dataset an unavailable input row waits for
    (the store fills on first sight); returns how many were queued. Never
    raises: a ledger read must not fail on the store."""
    wanted: set[str] = set()
    for row in rows:
        if row.plot.family != "inputs" or row.available:
            continue
        name, _, version = row.version.partition(":")
        if version and not dataset_state(name, version).present:
            wanted.add(name)
    if not wanted:
        return 0
    try:
        return len(queue_missing(db, sorted(wanted)))
    except (DatasetError, OSError):
        logger.warning("queueing dataset fetches failed", exc_info=True)
        return 0


def project_comparisons(db: Session, project: Project) -> list[RunComparisons]:
    """Every run of the project with two or more solved scenario networks,
    with what its comparisons can draw and what its Compare board holds."""
    run_ids = {
        e.run_id
        for e in scan_project_networks(project, live=False).entries
        if e.state == "ready" and e.run_id is not None
    }
    out: list[RunComparisons] = []
    for run_id in sorted(run_ids, key=str):
        run = db.get(Run, run_id)
        if run is None or run.project_id != project.id:
            continue
        members = compare_members(db, project, run)
        if len(members) < 2:  # noqa: PLR2004 a comparison is of two or more
            continue
        scope = run_compare_scope(run)
        rows = compare_ledger(project, scope, members)
        board = sorted(
            {e.slug for e in list_board(db, project, scope) if e.slug is not None}
        )
        out.append(
            RunComparisons(
                run_id=str(run.id),
                row_head=f"{COMPARE_ROW_PREFIX}{run.id}",
                name=scope.name,
                networks=[f"{e.name} ({e.path})" for e in members],
                plots=[row.plot.slug for row in rows if row.available],
                board=board,
            )
        )
    return out


def study_inputs(
    db: Session, project: Project, session_id: uuid.UUID
) -> StudyInputs | None:
    """A study session's input plots as Bob reads them, None outside a study."""
    scope = session_scope(db, project, session_id)
    if scope is None or scope.kind == "network":
        return None
    rows = input_ledger(scope, fetching=fetching_versions(db))
    board = sorted(
        {
            entry.slug
            for entry in list_board(db, project, scope)
            if entry.slug is not None
        }
    )
    return StudyInputs(
        scope_kind=scope.kind,
        row_head=input_row_prefix(scope),
        name=scope.name,
        countries=scope.countries,
        plots=[row.plot.slug for row in rows if row.available],
        board=board,
        waiting=[f"{row.plot.slug}: {row.reason}" for row in rows if not row.available],
    )


def _reframe(
    definition: ChartDefinition, countries: list[str] | None, cutout: str | None
) -> ChartDefinition:
    """An input map re-framed on a run's countries (and, for a weather-cell
    map, its cutout); a map the user framed on a box or region is kept, and
    so is the planned run's country frame when the run names no countries."""
    if definition.source not in INPUT_SOURCES:
        return definition
    window = definition.query.get("window")
    if window is not None and not (isinstance(window, dict) and "countries" in window):
        return definition
    query = {k: v for k, v in definition.query.items() if k != "window"}
    if countries:
        query["window"] = {"countries": countries}
    elif window is not None:
        query["window"] = window
    if cutout and query.get("layer") == "cell_capacity_factor":
        query["cutout"] = cutout
    return parse_definition(
        definition.source,
        definition.form,
        query,
        definition.networks,
        definition.facet,
    )


def carry_over(db: Session, project: Project, session_id: uuid.UUID, run: Run) -> int:
    """Move a session's planned board under the run its study dispatched,
    the maps re-framed on the run's countries and cutout and titled after the
    run; returns how many entries moved. Commits."""
    scope = run_scope(run)
    moved = rescope(
        db,
        project,
        BoardScope(kind="planned", id=str(session_id)),
        BoardScope(kind="run", id=str(run.id)),
        lambda definition: _reframe(definition, scope.countries, scope.cutout),
        lambda title: title.replace(f"— {PLANNED_NAME}", f"— {scope.name}"),
    )
    db.commit()
    return len(moved)

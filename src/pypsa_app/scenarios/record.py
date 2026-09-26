"""Recording: one provisioned project's closure, written as a scenario.

Reads the rows and copies the files of the project as they are, normalising
only what would not survive a restore elsewhere: the owner is dropped (the
restoring instance's own user takes the project), record paths become
scenario-relative, a turn still `streaming` is written as `interrupted` (what
`services.agent.resume` would do at the next boot), an `armed` monitor is
left out (its flow run will not exist in the new process), and the workflow
checkout is recorded as url, ref and sha rather than copied. Row ids another
scenario already holds (one built by restoring that scenario and driving it
on) are written as new ones, since a restore replaces the project of the same
id and the rest would collide, so the two could never be served side by side.
Registered
projects (`Project.path` set) are refused: their directory is the user's, not
the app's, and a scenario is a provisioned project by construction.
"""

from __future__ import annotations

import shutil
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from pypsa_app.backend.models import AgentSession, MonitorState, Network, Report
from pypsa_app.backend.services.projects.workdir import app_dir
from pypsa_app.backend.settings import settings
from pypsa_app.scenarios.manifest import (
    APP_DIR_NAME,
    APP_DIR_PREFIX,
    LOCAL_DIR_NAME,
    NETWORKS_DIR_NAME,
    ROWS_FILE,
    UPLOAD_PREFIX,
    VERIFY_FILE,
    RecordedFrom,
    ScenarioError,
    ScenarioMeta,
    ScenarioRows,
    SessionRows,
    dump_row,
    list_scenarios,
    read_rows,
    scenarios_root,
    tree_size,
    write_meta,
    write_rows,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project

# Columns that describe where a project sits on this machine or who owns it,
# both decided again at restore.
PROJECT_EXCLUDED = frozenset(
    {"path", "workflow_sha", "workspace_error", "is_personal", "instance_visible"}
)
PROJECT_NAME_PREFIX = "Scenario: "
NETWORK_EXCLUDED = frozenset({"source_run_id"})
SESSION_EXCLUDED = frozenset({"user_id"})

# Run control files snakedispatch wrote and the snakemake monitor's own db:
# process-bound state a restored instance rebuilds or never needs.
APP_DIR_SKIPPED = frozenset({"runs", "snkmt.db"})

STREAMING = "streaming"
INTERRUPTED = "interrupted"


@dataclass(frozen=True)
class RecordResult:
    """What a recording produced: the scenario dir, its meta and size."""

    path: Path
    meta: ScenarioMeta
    size: int
    networks: int
    sessions: int
    messages: int


def record_scenario(  # noqa: PLR0913 name, title, description and open are the scenario's own fields
    db: Session,
    project: Project,
    dest: Path,
    *,
    name: str,
    title: str | None = None,
    description: str | None = None,
    open_path: str | None = None,
    force: bool = False,
) -> RecordResult:
    """Write `project` as the scenario at `dest`.

    `dest` must not exist or be empty unless `force`, which replaces it.
    Raises `ScenarioError` for a registered project or a network whose
    record lives outside the app's own directories.
    """
    if project.path is not None:
        msg = (
            f"project {project.name!r} is a registered directory ({project.path}); "
            "a scenario records a provisioned project"
        )
        raise ScenarioError(msg)
    _prepare_dest(dest, force=force)

    networks = list(
        db.scalars(
            select(Network)
            .where(Network.project_id == project.id)
            .order_by(Network.created_at, Network.id)
        )
    )
    reports = list(
        db.scalars(
            select(Report)
            .where(Report.project_id == project.id)
            .order_by(Report.created_at, Report.id)
        )
    )
    sessions = list(
        db.scalars(
            select(AgentSession)
            .where(AgentSession.project_id == project.id)
            .order_by(AgentSession.created_at, AgentSession.id)
        )
    )

    source_app_dir = app_dir(project)
    if source_app_dir.is_dir():
        shutil.copytree(
            source_app_dir,
            dest / APP_DIR_NAME,
            ignore=_skip_top_level(source_app_dir),
        )

    rows = ScenarioRows(
        project=dump_row(project, exclude=PROJECT_EXCLUDED),
        networks=[_network_row(n, dest, source_app_dir) for n in networks],
        reports=[dump_row(r) for r in reports],
        sessions=[_session_rows(s) for s in sessions],
    )
    # What the restored project is called and says under its heading.
    if title:
        rows.project["name"] = f"{PROJECT_NAME_PREFIX}{title}"
    if description:
        rows.project["description"] = description
    write_rows(dest, rows)
    taken = _row_ids(rows) & _claimed_row_ids(dest)
    if taken:
        _renumber(dest, {old: str(uuid.uuid4()) for old in taken})

    meta = ScenarioMeta(
        name=name,
        title=title or project.name,
        description=description,
        open=open_path or "/projects/{project}",
        recorded_at=datetime.now(UTC).replace(microsecond=0),
        recorded_from=RecordedFrom(
            data_dir=str(settings.data_dir_path),
            user_id=str(_owner_id(sessions, project)),
            app_version=version("pypsa-app"),
            project_id=str(project.id),
        ),
        workflow_sha=project.workflow_sha,
    )
    write_meta(dest, meta)

    return RecordResult(
        path=dest,
        meta=meta,
        size=tree_size(dest),
        networks=len(networks),
        sessions=len(sessions),
        messages=sum(len(s.messages) for s in rows.sessions),
    )


def _prepare_dest(dest: Path, *, force: bool) -> None:
    """Make `dest` an empty scenario dir, keeping its hand-written
    `verify.yaml`, which may also predate the first recording."""
    recorded = (
        [p for p in dest.iterdir() if p.name != VERIFY_FILE] if dest.exists() else []
    )
    if recorded and not force:
        msg = f"{dest} exists and is not empty; pass --force to replace it"
        raise ScenarioError(msg)
    for path in recorded:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()
    dest.mkdir(parents=True, exist_ok=True)


def _row_ids(rows: ScenarioRows) -> set[str]:
    """Every row id a recording carries."""
    ids = {str(rows.project["id"])}
    ids |= {str(row["id"]) for row in [*rows.networks, *rows.reports]}
    for bundle in rows.sessions:
        ids.add(str(bundle.session["id"]))
        ids |= {str(row["id"]) for row in [*bundle.messages, *bundle.monitors]}
    return ids


def _claimed_row_ids(dest: Path) -> set[str]:
    """Row ids of the other scenarios beside `dest` and under the scenarios
    root (and its `local/`)."""
    roots = {dest.parent, scenarios_root(), scenarios_root() / LOCAL_DIR_NAME}
    others = {p.resolve() for root in roots for p in list_scenarios(root)}
    others.discard(dest.resolve())
    return {i for p in others for i in _row_ids(read_rows(p))}


def _renumber(dest: Path, new_ids: dict[str, str]) -> None:
    """Swap ids, dashed and bare hex, in the written rows, in every text file
    of the copied trees (`project.json`, paths in stored parts, a session's
    report id) and in the names of the directories and files keyed by one."""
    pairs = [*new_ids.items()]
    pairs += [(old.replace("-", ""), new.replace("-", "")) for old, new in pairs]
    trees = [dest / APP_DIR_NAME, dest / NETWORKS_DIR_NAME]
    paths = [p for tree in trees if tree.is_dir() for p in tree.rglob("*")]
    for path in [dest / ROWS_FILE, *(p for p in paths if p.is_file())]:
        try:
            text = path.read_text()
        except UnicodeDecodeError:
            continue
        swapped = text
        for old, new in pairs:
            swapped = swapped.replace(old, new)
        if swapped != text:
            path.write_text(swapped)
    # Deepest first, so a renamed directory never strands a child path.
    for path in sorted(paths, key=lambda p: len(p.parts), reverse=True):
        name = path.name
        for old, new in pairs:
            name = name.replace(old, new)
        if name != path.name:
            path.rename(path.with_name(name))


def _skip_top_level(root: Path) -> Callable[[str, list[str]], set[str]]:
    """A `copytree` ignore callable dropping `APP_DIR_SKIPPED` at the root only,
    so a session's own `runs/` submissions still travel."""

    def _ignore(directory: str, names: list[str]) -> set[str]:
        if Path(directory) == root:
            return set(APP_DIR_SKIPPED & set(names))
        return set()

    return _ignore


def _network_row(network: Network, dest: Path, source_app_dir: Path) -> dict[str, Any]:
    """The network's row with its record copied in and its path made relative.

    An uploaded record (under `networks_path`) is copied to
    `networks/<id>/`; a promoted one already travelled with the app dir and
    is referenced there.
    """
    row = dump_row(network, exclude=NETWORK_EXCLUDED)
    record = Path(network.record_path).resolve()
    if record.is_relative_to(settings.networks_path.resolve()):
        target = dest / NETWORKS_DIR_NAME / str(network.id)
        if record.is_dir():
            shutil.copytree(record, target)
        row["record_path"] = f"{UPLOAD_PREFIX}{network.id}"
    elif record.is_relative_to(source_app_dir.resolve()):
        rel = record.relative_to(source_app_dir.resolve()).as_posix()
        row["record_path"] = f"{APP_DIR_PREFIX}{rel}"
    else:
        msg = (
            f"network {network.filename!r} keeps its record at {record}, outside "
            "the app's own directories; a scenario cannot carry it"
        )
        raise ScenarioError(msg)
    source = row.get("source_path")
    if source is not None and Path(source).is_absolute():
        row["source_path"] = None
    return row


def _session_rows(session: AgentSession) -> SessionRows:
    messages = []
    for message in session.messages:
        row = dump_row(message)
        if row.get("status") == STREAMING:
            row["status"] = INTERRUPTED
        messages.append(row)
    monitors = [
        dump_row(monitor)
        for monitor in session.monitor_rows
        if monitor.state != MonitorState.ARMED
    ]
    return SessionRows(
        session=dump_row(session, exclude=SESSION_EXCLUDED),
        messages=messages,
        monitors=monitors,
    )


def _owner_id(sessions: list[AgentSession], project: Project) -> object:
    """The user the record paths were keyed by: a session's owner, else the
    project's first member."""
    for session in sessions:
        if session.user_id is not None:
            return session.user_id
    for member in project.members:
        return member.user_id
    return ""

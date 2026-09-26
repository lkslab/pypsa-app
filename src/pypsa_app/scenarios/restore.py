"""Restoring: a recorded scenario inserted into the current data dir.

The inverse of `record`, run after this build's migrations so the rows land
in the schema they are typed against. Ids and timestamps are kept verbatim
(files are keyed by them), the project is owned by the restoring user, a
network's record is copied to where this data dir keeps records and its
path re-based, and the recorded data dir's prefix is replaced in the stored
chat parts and model history so the model's memory names paths that exist.
A project with the scenario's id already present is deleted first through
the same cascade the delete route uses, so restoring is also resetting.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.models import (
    AgentMessage,
    AgentMonitor,
    AgentSession,
    Network,
    Project,
    ProjectMember,
    ProjectRole,
    Report,
)
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.projects.project import delete_project_cascade
from pypsa_app.backend.services.projects.workdir import app_dir, ensure_app_dir
from pypsa_app.backend.services.projects.workspace import clone_workspace
from pypsa_app.backend.services.record import record_size
from pypsa_app.backend.settings import settings
from pypsa_app.scenarios.manifest import (
    APP_DIR_NAME,
    APP_DIR_PREFIX,
    NETWORKS_DIR_NAME,
    UPLOAD_PREFIX,
    ScenarioError,
    ScenarioMeta,
    load_row,
    read_meta,
    read_rows,
)

if TYPE_CHECKING:
    import uuid
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import User
    from pypsa_app.backend.services.runs.backend_registry import BackendRegistry


@dataclass(frozen=True)
class RestoredScenario:
    """A restored scenario: its meta, the project, and the path to open."""

    meta: ScenarioMeta
    project_id: uuid.UUID
    open_path: str


def restore_scenario(
    db: Session,
    path: Path,
    owner: User,
    *,
    registry: BackendRegistry,
    provision: bool = False,
) -> RestoredScenario:
    """Insert the scenario at `path` as a project owned by `owner`.

    `registry` is what the delete cascade needs when a previous restore of
    the same scenario is replaced. With `provision`, the workflow is cloned
    at the recorded ref before returning. Raises `ScenarioError` on an
    unknown column or a record the scenario does not carry.
    """
    meta = read_meta(path)
    rows = read_rows(path)
    project_data = load_row(Project, rows.project)

    existing = db.get(Project, project_data["id"])
    if existing is not None:
        delete_project_cascade(existing, db, registry, allow_personal=True)

    project = Project(**project_data)
    project.path = None
    project.is_personal = False
    project.instance_visible = False
    project.workflow_sha = None
    project.workspace_error = None
    project.members.append(ProjectMember(user_id=owner.id, role=ProjectRole.OWNER))
    db.add(project)
    db.commit()
    db.refresh(project)

    target_app_dir = app_dir(project)
    source_app_dir = path / APP_DIR_NAME
    if source_app_dir.is_dir():
        shutil.copytree(source_app_dir, target_app_dir, dirs_exist_ok=True)
    ensure_app_dir(project)

    replacements = {
        meta.recorded_from.data_dir: str(settings.data_dir_path),
        f"{NETWORKS_DIR_NAME}/{meta.recorded_from.user_id}": (
            f"{NETWORKS_DIR_NAME}/{owner.id}"
        ),
    }

    networks = [
        Network(**_network_data(row, path, target_app_dir, owner))
        for row in rows.networks
    ]
    reports = [Report(**load_row(Report, row)) for row in rows.reports]
    sessions = []
    for bundle in rows.sessions:
        data = load_row(AgentSession, bundle.session)
        data["user_id"] = owner.id
        session = AgentSession(**data)
        for row in bundle.messages:
            message = load_row(AgentMessage, row)
            message["parts"] = _rewrite(message.get("parts"), replacements)
            message["model_messages"] = _rewrite(
                message.get("model_messages"), replacements
            )
            session.messages.append(AgentMessage(**message))
        session.monitor_rows.extend(
            AgentMonitor(**load_row(AgentMonitor, row)) for row in bundle.monitors
        )
        sessions.append(session)

    db.add_all(networks)
    db.add_all(reports)
    db.flush()
    db.add_all(sessions)
    db.commit()

    if provision and project.workflow_url is not None:
        clone_workspace(project.id, project.workflow_url, project.workflow_ref)
        db.refresh(project)

    return RestoredScenario(
        meta=meta,
        project_id=project.id,
        open_path=_open_path(meta, project, networks, reports, sessions),
    )


def _network_data(
    row: dict[str, Any], path: Path, target_app_dir: Path, owner: User
) -> dict[str, Any]:
    data = load_row(Network, row)
    ref = str(data.get("record_path") or "")
    if ref.startswith(UPLOAD_PREFIX):
        rel = ref.removeprefix(UPLOAD_PREFIX)
        source = path / NETWORKS_DIR_NAME / rel
        target = settings.networks_path / str(owner.id) / rel
        if not source.is_dir():
            msg = f"scenario {path.name!r} carries no record for network {rel}"
            raise ScenarioError(msg)
        shutil.copytree(source, target, dirs_exist_ok=True)
    elif ref.startswith(APP_DIR_PREFIX):
        target = target_app_dir / ref.removeprefix(APP_DIR_PREFIX)
    else:
        msg = (
            f"network record path {ref!r} is not scenario-relative; expected a "
            f"{UPLOAD_PREFIX!r} or {APP_DIR_PREFIX!r} prefix"
        )
        raise ScenarioError(msg)
    data["record_path"] = str(target)
    data["record_size"] = record_size(target) if target.is_dir() else None
    data["source_run_id"] = None
    return data


def _rewrite(value: Any, replacements: dict[str, str]) -> Any:
    """`value` (a JSON column) with every old prefix replaced, best effort."""
    if value is None:
        return None
    text = json.dumps(value)
    for old, new in replacements.items():
        if old and old != new:
            text = text.replace(old, new)
    return json.loads(text)


class _Ids(dict[str, str]):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def _open_path(
    meta: ScenarioMeta,
    project: Project,
    networks: list[Network],
    reports: list[Report],
    sessions: list[AgentSession],
) -> str:
    ids = _Ids(project=str(project.id))
    if networks:
        ids["network"] = str(networks[0].id)
    if reports:
        ids["report"] = str(max(reports, key=lambda r: r.updated_at).id)
    if sessions:
        ids["session"] = str(max(sessions, key=lambda s: s.updated_at).id)
    return meta.open.format_map(ids)


LLM_SETTING_KEYS = (
    runtime_settings.KEY_MODELS,
    runtime_settings.KEY_API_KEY,
    runtime_settings.KEY_BASE_URL,
)
DB_FILENAME = "pypsa-app.db"


def carry_llm_settings(db: Session, owner: User, source_data_dir: Path) -> bool:
    """Copy the assistant's model, key and base URL overrides from another
    data dir's database into this one, so a fresh scenario dir chats with
    the model the developer already configured in the app's Settings.

    Reads the other SQLite file directly and read-only (it may be served by
    a running instance); the global rows come across as they are, the
    source's `system` user's rows land on `owner`. True when anything was
    copied. A missing or identical source is a no-op.
    """
    source = source_data_dir / DB_FILENAME
    target = settings.data_dir_path / DB_FILENAME
    if not source.is_file() or source.resolve() == target.resolve():
        return False
    con = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    try:
        global_rows = [
            (key, value)
            for key, value in con.execute("SELECT key, value FROM runtime_settings")
            if key in LLM_SETTING_KEYS
        ]
        user_rows = [
            (key, value)
            for key, value in con.execute(
                "SELECT s.key, s.value FROM user_settings s "
                "JOIN users u ON u.id = s.user_id WHERE u.username = 'system'"
            )
            if key in LLM_SETTING_KEYS
        ]
    except sqlite3.Error:
        return False
    finally:
        con.close()
    for key, value in global_rows:
        runtime_settings.set_value(db, key, value)
    for key, value in user_rows:
        runtime_settings.set_value(db, key, value, owner.id)
    return bool(global_rows or user_rows)


def restore_into_current_data_dir(
    specs: list[str],
    *,
    provision: bool = False,
    llm_settings_from: Path | None = None,
) -> list[RestoredScenario]:
    """Restore the named scenarios into the data dir the settings resolve to.

    The pre-boot sequence `cli._register` runs (migrate, verify the schema,
    make sure the system user exists), then one restore per scenario in the
    order given. Local mode only: the system user is the owner, and the
    workflow checkout is left to `provision`. `llm_settings_from` names the
    data dir whose assistant settings to carry over (`carry_llm_settings`).
    """
    # Local, like `cli._register`'s: the auth and registry chains are heavy
    # and a caller that only records or lists never needs them.
    from pypsa_app.backend.auth.authenticate import ensure_system_user  # noqa: PLC0415
    from pypsa_app.backend.database import get_engine, new_session  # noqa: PLC0415
    from pypsa_app.backend.migrations import (  # noqa: PLC0415
        run_migrations,
        verify_schema,
    )
    from pypsa_app.backend.services.runs.backend_registry import (  # noqa: PLC0415
        BackendRegistry,
    )
    from pypsa_app.scenarios.manifest import resolve_scenarios  # noqa: PLC0415

    if settings.auth_enabled:
        msg = "scenarios are a local-mode tool; the server owns its projects"
        raise ScenarioError(msg)
    paths = resolve_scenarios(specs)
    settings.networks_path.mkdir(parents=True, exist_ok=True)
    run_migrations()
    verify_schema(get_engine())
    restored: list[RestoredScenario] = []
    with new_session() as db:
        owner = ensure_system_user(db)
        if llm_settings_from is not None:
            carry_llm_settings(db, owner, llm_settings_from)
        restored.extend(
            restore_scenario(
                db, path, owner, registry=BackendRegistry(), provision=provision
            )
            for path in paths
        )
    return restored

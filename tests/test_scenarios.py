"""Recording a project as a scenario and restoring it elsewhere.

What is worth pinning: ids and timestamps survive verbatim (every file is
keyed by one), a network's record and a report's body
read back through the app's own accessors from the new data dir, the rows
that would not survive a new process are normalised (a streaming turn,
an armed monitor), the owner is the restoring user, a second restore
replaces the first, the recorded data dir is rewritten in the stored parts
and model history, and the two refusals (a registered project, a column the
build no longer has) name their cause.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.database import _session_factory, get_engine, new_session
from pypsa_app.backend.kernel.record import write_network_record
from pypsa_app.backend.kernel.workdir import (
    create_session_dir,
    project_dir,
    read_report_file,
    scan_networks,
)
from pypsa_app.backend.migrations import run_migrations
from pypsa_app.backend.models import (
    AgentMessage,
    AgentModel,
    AgentMonitor,
    AgentSession,
    MonitorKind,
    MonitorState,
    Project,
    Report,
    RuntimeSetting,
    User,
    UserRole,
    UserStatus,
)
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.networks.store import require_network
from pypsa_app.backend.services.projects.project import create_project
from pypsa_app.backend.services.reports.report import create_report
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from pypsa_app.scenarios.manifest import (
    ROWS_FILE,
    VERIFY_FILE,
    ScenarioError,
    UnknownColumnError,
    read_meta,
    read_rows,
    resolve_scenarios,
)
from pypsa_app.scenarios.record import record_scenario
from pypsa_app.scenarios.restore import carry_llm_settings, restore_scenario

if TYPE_CHECKING:
    import pypsa


def _point_at(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the settings and the (cached) engine resolve to `data_dir`."""
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(settings_module.settings, "data_dir", str(data_dir))
    monkeypatch.setattr(
        settings_module.settings, "database_url", f"sqlite:///{data_dir}/pypsa-app.db"
    )
    get_engine.cache_clear()
    _session_factory.cache_clear()
    run_migrations()


def _system_user() -> User:
    with new_session() as db:
        user = User(username="system", role=UserRole.ADMIN, status=UserStatus.ACTIVE)
        db.add(user)
        db.commit()
        db.refresh(user)
        db.expunge(user)
        return user


@pytest.fixture
def source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sample_network: pypsa.Network
):
    """A data dir holding one project driven to a mid-conversation state.

    Returns the ids the assertions compare against.
    """
    data_dir = tmp_path / "source"
    _point_at(data_dir, monkeypatch)
    user = _system_user()
    ids: dict[str, object] = {"data_dir": data_dir, "user_id": user.id}

    with new_session() as db:
        owner = db.get(User, user.id)
        assert owner is not None
        project = create_project(
            db, owner=owner, name="Bob and a network", description="mid-way"
        )
        ids["project_id"] = project.id

        network_path = "networks/eur_mini.record"
        write_network_record(sample_network, project_dir(project) / network_path)
        ids["network_path"] = network_path

        directive = (
            '::chart{source="statistics" form="line" '
            f'networks=\'["{network_path}"]\' query=\'{{"metric":"prices"}}\'}}'
        )
        ids["directive"] = directive

        report = create_report(db, project, "Notes", f"## Price\n\n{directive}\n")
        ids["report_id"] = report.id

        session = AgentSession(
            user_id=owner.id,
            project_id=project.id,
            name="chat",
            report_id=report.id,
        )
        db.add(session)
        db.flush()
        create_session_dir(project, session.id)
        ids["session_id"] = session.id
        workdir = str(data_dir / "projects" / str(project.id))
        db.add_all(
            [
                AgentMessage(
                    session_id=session.id,
                    role="user",
                    parts={"version": 1, "parts": [{"type": "text", "text": "hi"}]},
                ),
                AgentMessage(
                    session_id=session.id,
                    role="assistant",
                    parts={
                        "version": 1,
                        "parts": [
                            {
                                "type": "chart",
                                "project_id": str(project.id),
                                "definition": {
                                    "source": "statistics",
                                    "form": "line",
                                    "query": {"metric": "prices"},
                                    "networks": [network_path],
                                },
                                "title": "Hourly price",
                                "directive": directive,
                            },
                            {"type": "report-ref", "report_id": str(report.id)},
                        ],
                    },
                    model_messages=[{"kind": "response", "workdir": workdir}],
                    status="complete",
                ),
                AgentMessage(
                    session_id=session.id,
                    role="assistant",
                    parts={"version": 1, "parts": []},
                    status="streaming",
                ),
                AgentMonitor(
                    session_id=session.id,
                    subject_id=uuid.uuid4(),
                    kind=MonitorKind.TASK,
                    name="import",
                    message="watch the import",
                    state=MonitorState.FIRED,
                ),
                AgentMonitor(
                    session_id=session.id,
                    subject_id=uuid.uuid4(),
                    kind=MonitorKind.RUN,
                    name="run",
                    message="watch the run",
                    state=MonitorState.ARMED,
                ),
            ]
        )
        db.commit()
    return ids


def _record(ids: dict[str, object], dest: Path) -> Path:
    with new_session() as db:
        project = db.get(Project, ids["project_id"])
        assert project is not None
        record_scenario(
            db,
            project,
            dest,
            name=dest.name,
            title="Bob mid-way",
            description="figures made, report not yet",
            open_path="/projects/{project}/reports/{report}",
        )
    return dest


def _restore(path: Path) -> uuid.UUID:
    with new_session() as db:
        owner = db.scalars(select(User).where(User.username == "system")).one()
        return restore_scenario(db, path, owner, registry=BackendRegistry()).project_id


def test_the_recording_is_portable_data(
    source: dict[str, object], tmp_path: Path
) -> None:
    dest = _record(source, tmp_path / "scenarios" / "bob-mid-way")

    meta = read_meta(dest)
    assert meta.title == "Bob mid-way"
    assert read_rows(dest).project["name"] == "Scenario: Bob mid-way"
    assert read_rows(dest).project["description"] == "figures made, report not yet"
    assert meta.recorded_from.data_dir == str(source["data_dir"])
    rows = read_rows(dest)
    assert rows.project["id"] == str(source["project_id"])
    assert "path" not in rows.project
    assert "user_id" not in rows.sessions[0].session
    # A network is a record dir, mirrored under records/ at its own
    # workdir-relative path -- no row of its own.
    assert (dest / "records" / source["network_path"]).is_dir()
    assert (dest / "app_dir" / "reports" / f"{source['report_id']}.md").is_file()
    # Normalised for a new process.
    statuses = [m["status"] for m in rows.sessions[0].messages]
    assert statuses == ["complete", "complete", "interrupted"]
    assert [m["state"] for m in rows.sessions[0].monitors] == ["fired"]


def test_a_restore_into_another_data_dir_reads_back_through_the_app(
    source: dict[str, object], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest = _record(source, tmp_path / "scenarios" / "bob-mid-way")

    target = tmp_path / "target"
    _point_at(target, monkeypatch)
    local_user = _system_user()
    project_id = _restore(dest)

    assert project_id == source["project_id"]
    with new_session() as db:
        project = db.get(Project, project_id)
        assert project is not None
        assert project.path is None
        assert project.name == "Scenario: Bob mid-way"
        assert [m.user_id for m in project.members] == [local_user.id]

        record_dir = require_network(project, str(source["network_path"]))
        assert record_dir == project_dir(project) / source["network_path"]
        assert record_dir.is_dir()
        assert any(record_dir.iterdir())

        report = db.get(Report, source["report_id"])
        assert report is not None
        assert read_report_file(project, report.id).startswith("## Price")

        session = db.get(AgentSession, source["session_id"])
        assert session is not None
        assert session.user_id == local_user.id
        assert session.report_id == report.id
        assert [m.status for m in session.messages] == [
            "complete",
            "complete",
            "interrupted",
        ]
        assert [m.state for m in session.monitor_rows] == [MonitorState.FIRED]
        # The recorded data dir is rewritten in the model's memory.
        history = session.messages[1].model_messages
        assert history[0]["workdir"] == str(target / "projects" / str(project_id))
        assert session.messages[1].parts["parts"][0]["directive"] == source["directive"]


def test_restoring_again_replaces_the_earlier_restore(
    source: dict[str, object], tmp_path: Path
) -> None:
    dest = _record(source, tmp_path / "scenarios" / "bob-mid-way")
    # Into the same data dir: the project already exists there.
    with new_session() as db:
        session = db.get(AgentSession, source["session_id"])
        assert session is not None
        db.add(AgentMessage(session_id=session.id, role="user", parts={}))
        db.commit()

    project_id = _restore(dest)

    with new_session() as db:
        project = db.scalars(select(Project)).all()[0]
        assert project.id == project_id
        sessions = db.scalars(select(AgentSession)).all()
        assert len(sessions) == 1
        assert len(sessions[0].messages) == 3
        assert len(scan_networks(project).records) == 1
        assert len(db.scalars(select(Report)).all()) == 1


def test_a_registered_project_is_refused(
    source: dict[str, object], tmp_path: Path
) -> None:
    with new_session() as db:
        project = db.get(Project, source["project_id"])
        assert project is not None
        project.path = str(tmp_path / "mine")
        db.commit()
        with pytest.raises(ScenarioError, match="registered directory"):
            record_scenario(db, project, tmp_path / "s", name="s")


def test_an_unknown_column_fails_the_restore_by_name(
    source: dict[str, object], tmp_path: Path
) -> None:
    dest = _record(source, tmp_path / "scenarios" / "bob-mid-way")
    rows = json.loads((dest / ROWS_FILE).read_text())
    rows["sessions"][0]["session"]["mood"] = "cheerful"
    (dest / ROWS_FILE).write_text(json.dumps(rows))

    with pytest.raises(UnknownColumnError, match=r"agent_sessions.*mood"):
        _restore(dest)


def test_resolve_scenarios_by_name_path_and_all(
    tmp_path: Path, source: dict[str, object]
) -> None:
    root = tmp_path / "scenarios"
    _record(source, root / "one")
    _record(source, root / "two")
    (root / "not-a-scenario").mkdir()

    assert [p.name for p in resolve_scenarios(["all"], root)] == ["one", "two"]
    assert resolve_scenarios(["two"], root) == [root / "two"]
    assert resolve_scenarios([str(root / "one")], root) == [root / "one"]
    with pytest.raises(ScenarioError, match="no scenario 'three'"):
        resolve_scenarios(["three"], root)


def test_the_assistant_settings_are_carried_from_the_previous_data_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    previous = tmp_path / "previous"
    _point_at(previous, monkeypatch)
    with new_session() as db:
        db.add(RuntimeSetting(key=runtime_settings.KEY_BASE_URL, value="http://llm/v1"))
        db.add(RuntimeSetting(key=runtime_settings.KEY_API_KEY, value="k"))
        db.add(RuntimeSetting(key=runtime_settings.KEY_DECISION_API_KEY, value="dk"))
        db.add(
            RuntimeSetting(
                key=runtime_settings.KEY_DECISION_BASE_URL, value="http://jev/v1"
            )
        )
        db.add(RuntimeSetting(key=runtime_settings.KEY_DECISION_MODEL, value="jev-1"))
        db.add(
            RuntimeSetting(
                key=runtime_settings.KEY_PASSWORD_LOGIN_OVERRIDE, value="true"
            )
        )
        db.add_all([AgentModel(id="m1"), AgentModel(id="m2", is_default=True)])
        db.commit()

    fresh = tmp_path / "fresh"
    _point_at(fresh, monkeypatch)
    with new_session() as db:
        assert carry_llm_settings(db, previous) is True
        assert (
            runtime_settings.get_value(db, runtime_settings.KEY_BASE_URL)
            == "http://llm/v1"
        )
        assert runtime_settings.get_value(db, runtime_settings.KEY_API_KEY) == "k"
        # The decision role's connection and model travel with it.
        assert (
            runtime_settings.get_value(db, runtime_settings.KEY_DECISION_API_KEY)
            == "dk"
        )
        assert (
            runtime_settings.get_value(db, runtime_settings.KEY_DECISION_BASE_URL)
            == "http://jev/v1"
        )
        assert (
            runtime_settings.get_value(db, runtime_settings.KEY_DECISION_MODEL)
            == "jev-1"
        )
        models = {m.id: m.is_default for m in db.scalars(select(AgentModel))}
        assert models == {"m1": False, "m2": True}
        # Only the assistant's settings travel, and never from the dir itself.
        assert (
            runtime_settings.get_value(db, runtime_settings.KEY_PASSWORD_LOGIN_OVERRIDE)
            is None
        )
        assert carry_llm_settings(db, fresh) is False
        assert carry_llm_settings(db, tmp_path / "nowhere") is False


def test_a_data_dir_from_before_the_model_table_carries_its_models(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The per-user comma list of an older schema becomes model rows, the
    first one the default, next to its per-user connection."""
    previous = tmp_path / "previous"
    previous.mkdir()
    con = sqlite3.connect(previous / "pypsa-app.db")
    con.executescript(
        """
        CREATE TABLE users (id TEXT, username TEXT);
        CREATE TABLE user_settings (user_id TEXT, key TEXT, value TEXT);
        CREATE TABLE runtime_settings (key TEXT, value TEXT);
        INSERT INTO users VALUES ('u1', 'system');
        INSERT INTO user_settings VALUES ('u1', 'agent_llm_models', 'm1, m2');
        INSERT INTO user_settings VALUES ('u1', 'agent_llm_api_key', 'k');
        """
    )
    con.commit()
    con.close()

    _point_at(tmp_path / "fresh", monkeypatch)
    with new_session() as db:
        assert carry_llm_settings(db, previous) is True
        assert runtime_settings.get_value(db, runtime_settings.KEY_API_KEY) == "k"
        models = {m.id: m.is_default for m in db.scalars(select(AgentModel))}
        assert models == {"m1": True, "m2": False}


def test_a_re_record_keeps_the_hand_written_verify_check(
    source: dict[str, object], tmp_path: Path
) -> None:
    dest = tmp_path / "scenarios" / "bob-mid-way"
    dest.mkdir(parents=True)
    # Written before the first recording, which still goes ahead.
    (dest / VERIFY_FILE).write_text("send: hello\n")
    _record(source, dest)
    (dest / "stale.txt").write_text("from an older recording")

    with new_session() as db:
        project = db.get(Project, source["project_id"])
        assert project is not None
        with pytest.raises(ScenarioError, match="--force"):
            record_scenario(db, project, dest, name=dest.name, title="again")
        record_scenario(db, project, dest, name=dest.name, title="again", force=True)

    assert (dest / VERIFY_FILE).read_text() == "send: hello\n"
    assert not (dest / "stale.txt").exists()
    assert read_meta(dest).title == "again"


def test_a_scenario_built_from_another_gets_its_own_ids(
    source: dict[str, object], tmp_path: Path
) -> None:
    root = tmp_path / "scenarios"
    first = _record(source, root / "bob-mid-way")
    # The same project recorded again, as one driven on from a restore of
    # the first would be: a restore replaces the project of the same id.
    second = _record(source, root / "bob-later")

    first_id = read_rows(first).project["id"]
    second_id = read_rows(second).project["id"]
    assert first_id == str(source["project_id"])
    assert second_id != first_id
    assert first_id not in (second / ROWS_FILE).read_text()
    project_json = json.loads((second / "app_dir" / "project.json").read_text())
    assert project_json["project_id"] == second_id
    # A network is a record dir, not a row, so it carries no id of its own
    # to renumber; it travels at the same workdir-relative path either way.
    assert (second / "records" / source["network_path"]).is_dir()

    ids = {_restore(first), _restore(second)}
    assert {str(i) for i in ids} == {first_id, second_id}


@pytest.mark.parametrize(
    ("name", "skills"),
    [("playground-menu", ["playground"]), ("consultant-deep", ["study"])],
)
def test_a_shipped_scenario_restores_with_its_skills(
    name: str, skills: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The session column is the whole skill set, so a recording carries the
    skills its state was in."""
    _point_at(tmp_path / "target", monkeypatch)
    _system_user()
    project_id = _restore(Path(__file__).parents[1] / "scenarios" / name)

    with new_session() as db:
        session = db.scalars(
            select(AgentSession).where(AgentSession.project_id == project_id)
        ).one()
        assert session.skills == skills

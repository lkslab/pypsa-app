"""Alembic schema checks and the boot guard against drift.

The built-in pytest-alembic checks are re-exported so pytest collects them. The
rest exercises `pypsa_app.backend.migrations`: `verify_schema` against a live
database and the startup refusal `create_app` wires into its lifespan.
"""

import uuid
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from pytest_alembic.tests import (  # noqa: F401
    test_model_definitions_match_ddl,
    test_single_head_revision,
    test_upgrade,
)
from sqlalchemy import Engine, inspect, select, text

from pypsa_app.backend.database import get_engine, new_session
from pypsa_app.backend.main import create_app
from pypsa_app.backend.migrations import (
    SchemaDriftError,
    _config,
    prepare_database,
    run_migrations,
    verify_schema,
)
from pypsa_app.backend.models import Project, ProjectMember, ProjectRole, User
from tests.support.settings import settings_override
from tests.support.worker import IdleWorker

_ALEMBIC_DIR = Path(__file__).parent.parent.parent / "src/pypsa_app/backend/alembic"


def _current_head() -> str:
    """The revision id this build's script directory is squashed to."""
    cfg = Config()
    cfg.set_main_option("script_location", str(_ALEMBIC_DIR))
    head = ScriptDirectory.from_config(cfg).get_current_head()
    assert head is not None
    return head


def test_verify_schema_passes_on_a_freshly_migrated_database(
    db_engine: Engine,
) -> None:
    run_migrations()

    verify_schema(db_engine)  # no raise


def test_the_revision_reproduces_the_study_tables_and_the_dropped_columns(
    db_engine: Engine,
) -> None:
    run_migrations()
    inspector = inspect(db_engine)

    def columns(table: str) -> set[str]:
        return {column["name"] for column in inspector.get_columns(table)}

    assert columns("studies") == {
        "id",
        "project_id",
        "session_id",
        "specs",
        "bundle",
        "created_at",
        "updated_at",
        "closed_at",
        "result_run_id",
        "review",
        "review_bundle_hash",
    }
    assert columns("study_runs") == {
        "run_id",
        "study_id",
        "bundle",
        "verify",
        "trigger",
        "submitted_at",
        "verdict",
        "findings",
        "cause",
        "settled_at",
        "review",
    }
    assert "study_id" in columns("runs")
    assert "kind" not in columns("runs")
    assert "study_closed_at" not in columns("agent_sessions")
    assert "bundle_run_verdicts" not in inspector.get_table_names()
    study_run_fks = {
        fk["referred_table"]: fk["options"].get("ondelete")
        for fk in inspector.get_foreign_keys("study_runs")
    }
    assert study_run_fks == {"runs": "CASCADE", "studies": "CASCADE"}
    run_fks = {
        fk["referred_table"]: fk["options"].get("ondelete")
        for fk in inspector.get_foreign_keys("runs")
    }
    assert run_fks["studies"] == "SET NULL"


def test_the_revision_reproduces_the_store_pointer_table_and_token_column(
    db_engine: Engine,
) -> None:
    run_migrations()
    inspector = inspect(db_engine)

    assert {c["name"] for c in inspector.get_columns("store_pointers")} == {
        "id",
        "tier",
        "key",
        "hash",
        "size",
        "producer_run_id",
        "created_at",
    }
    assert "store_token_hash" in {c["name"] for c in inspector.get_columns("runs")}
    unique = {
        tuple(u["column_names"])
        for u in inspector.get_unique_constraints("store_pointers")
    }
    assert ("tier", "key") in unique
    assert {
        fk["referred_table"]: fk["options"].get("ondelete")
        for fk in inspector.get_foreign_keys("store_pointers")
    } == {"runs": "SET NULL"}


def test_a_fresh_upgrade_has_no_report_cell_or_report_run_table(
    db_engine: Engine,
) -> None:
    run_migrations()

    tables = set(inspect(db_engine).get_table_names())
    assert {"report_cells", "report_runs"}.isdisjoint(tables)
    assert "reports" in tables
    verify_schema(db_engine)  # no raise


def test_upgrading_a_database_stamped_0077_drops_the_cells_and_keeps_the_markdown(
    db_engine: Engine,
) -> None:
    command.upgrade(_config(), "0077")
    project_id, report_id = uuid.uuid4().hex, uuid.uuid4().hex
    markdown = "# Title\n\n```{python}\nprint(1)\n```\n"
    with db_engine.begin() as conn:
        conn.execute(
            text("INSERT INTO projects (id, name) VALUES (:id, 'p')"),
            {"id": project_id},
        )
        conn.execute(
            text(
                "INSERT INTO reports (id, project_id, name, slug, markdown) "
                "VALUES (:id, :project_id, 'r', 'r', :markdown)"
            ),
            {"id": report_id, "project_id": project_id, "markdown": markdown},
        )
        conn.execute(
            text(
                "INSERT INTO report_cells (report_id, position, hash, code, "
                "outputs, stale) VALUES (:id, 0, 'h', 'print(1)', '[]', :stale)"
            ),
            {"id": report_id, "stale": False},
        )
        for kind in ("cell_run", "turn"):
            conn.execute(
                text("INSERT INTO jobs (id, kind, ref_id) VALUES (:id, :kind, :ref)"),
                {"id": uuid.uuid4().hex, "kind": kind, "ref": uuid.uuid4().hex},
            )

    run_migrations()

    tables = set(inspect(db_engine).get_table_names())
    assert {"report_cells", "report_runs"}.isdisjoint(tables)
    with db_engine.connect() as conn:
        stored = conn.execute(
            text("SELECT markdown FROM reports WHERE id = :id"), {"id": report_id}
        ).scalar_one()
        kinds = conn.execute(text("SELECT kind FROM jobs")).scalars().all()
    assert stored == markdown
    assert kinds == ["turn"]
    verify_schema(db_engine)  # no raise


def test_verify_schema_flags_a_stray_column(db_engine: Engine) -> None:
    run_migrations()
    with db_engine.begin() as conn:
        conn.execute(text("ALTER TABLE users ADD COLUMN stray INTEGER"))

    with pytest.raises(SchemaDriftError) as excinfo:
        verify_schema(db_engine)

    message = str(excinfo.value)
    assert "remove_column: users.stray" in message
    assert "recreate the database" in message or "delete the database file" in message


def test_verify_schema_flags_a_dropped_index(db_engine: Engine) -> None:
    run_migrations()
    with db_engine.begin() as conn:
        conn.execute(text("DROP INDEX ix_users_status"))

    with pytest.raises(SchemaDriftError) as excinfo:
        verify_schema(db_engine)

    assert "ix_users_status" in str(excinfo.value)


def test_run_migrations_refuses_an_unknown_stamped_revision(
    db_engine: Engine,
) -> None:
    run_migrations()
    with db_engine.begin() as conn:
        conn.execute(text("UPDATE alembic_version SET version_num = 'deadbeef'"))

    with pytest.raises(SchemaDriftError) as excinfo:
        run_migrations()

    message = str(excinfo.value)
    assert "deadbeef" in message
    assert _current_head() in message


def test_run_migrations_resets_on_unknown_revision_when_enabled(
    db_engine: Engine,
) -> None:
    run_migrations()
    with db_engine.begin() as conn:
        conn.execute(text("ALTER TABLE users ADD COLUMN stray INTEGER"))
        conn.execute(text("UPDATE alembic_version SET version_num = 'deadbeef'"))
    settings_override(mode="server", db_reset_on_drift=True)

    run_migrations()  # no raise: drops and rebuilds from scratch

    verify_schema(db_engine)  # clean schema, stray column gone


def test_prepare_database_creates_a_missing_dir_and_migrates_to_head(
    tmp_path,
) -> None:
    data_dir = tmp_path / "x" / "data"
    settings_override(mode="local", data_dir=str(data_dir))

    prepare_database()

    assert data_dir.is_dir()
    assert "users" in inspect(get_engine()).get_table_names()
    verify_schema(get_engine())


def _point_settings_at(tmp_path) -> None:
    """Local mode on a fresh sqlite under tmp_path, as the lifespan tests do."""
    settings_override(mode="local", data_dir=str(tmp_path))


def test_startup_refuses_a_drifted_database(
    tmp_path,
) -> None:
    """Entering the lifespan over a drifted sqlite raises before serving."""
    _point_settings_at(tmp_path)

    run_migrations()

    with get_engine().begin() as conn:
        conn.execute(text("ALTER TABLE users ADD COLUMN stray INTEGER"))

    with pytest.raises(SchemaDriftError):
        with TestClient(create_app(worker_factory=IdleWorker)):
            pass


def test_startup_creates_a_missing_data_dir(tmp_path) -> None:
    data_dir = tmp_path / "missing" / "data"
    _point_settings_at(data_dir)

    with TestClient(create_app(worker_factory=IdleWorker)) as client:
        body = client.get("/health").json()
        assert body["checks"]["database"]["status"] == "healthy"

    assert data_dir.is_dir()


def test_startup_boots_over_a_clean_database(
    tmp_path,
) -> None:
    _point_settings_at(tmp_path)

    with TestClient(create_app(worker_factory=IdleWorker)) as client:
        # IdleWorker runs no serve loops, so overall status never reads healthy here.
        body = client.get("/health").json()
        assert body["checks"]["database"]["status"] == "healthy"

    # ensure_system_user runs in this same boot, and leaves it with zero projects.
    with new_session() as db:
        system = db.scalar(select(User).where(User.username == "system"))
        assert system is not None
        owned = db.scalar(
            select(Project)
            .join(ProjectMember, ProjectMember.project_id == Project.id)
            .where(
                ProjectMember.user_id == system.id,
                ProjectMember.role == ProjectRole.OWNER,
            )
        )
        assert owned is None

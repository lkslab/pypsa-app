"""Alembic migration tests.

Built-in pytest-alembic schema checks are re-exported below.
See https://pytest-alembic.readthedocs.io/en/latest/running.html

Data tests follow, one per revision.
"""

import json
import uuid
from typing import Any

import pytest
import sqlalchemy as sa
from pytest_alembic.tests import (  # noqa: F401
    test_model_definitions_match_ddl,
    test_single_head_revision,
    test_up_down_consistency,
    test_upgrade,
)


def _decode_json(value: Any) -> Any:
    # SQLite returns JSON columns as TEXT; postgres returns parsed objects.
    return json.loads(value) if isinstance(value, str) else value


@pytest.fixture
def user_id() -> uuid.UUID:
    return uuid.uuid4()


@pytest.fixture
def network_id() -> uuid.UUID:
    return uuid.uuid4()


@pytest.fixture
def run_id() -> uuid.UUID:
    return uuid.uuid4()


def _insert_user(conn: sa.Connection, uid: uuid.UUID, username: str) -> None:
    conn.execute(
        sa.text(
            "INSERT INTO users (id, username, role) VALUES (:id, :u, 'user')"
        ).bindparams(sa.bindparam("id", type_=sa.Uuid())),
        {"id": uid, "u": username},
    )


# ---------------------------------------------------------------------------
# 0001 — initial schema
# ---------------------------------------------------------------------------


def test_0001_creates_expected_tables(alembic_runner, alembic_engine) -> None:
    alembic_runner.migrate_up_to("0001")

    inspector = sa.inspect(alembic_engine)
    expected = {
        "snakedispatch_backends",
        "users",
        "user_oauth_providers",
        "api_keys",
        "user_backends",
        "runs",
        "networks",
    }
    assert expected.issubset(set(inspector.get_table_names()))


# ---------------------------------------------------------------------------
# 0002 — runs.visibility column with server_default
# ---------------------------------------------------------------------------


def test_0002_backfills_visibility_on_existing_runs(
    alembic_runner,
    alembic_engine,
    user_id: uuid.UUID,
    run_id: uuid.UUID,
) -> None:
    alembic_runner.migrate_up_to("0001")

    with alembic_engine.begin() as conn:
        _insert_user(conn, user_id, "carol")
        conn.execute(
            sa.text(
                "INSERT INTO runs (job_id, user_id, workflow, status) "
                "VALUES (:jid, :uid, 'wf', 'PENDING')"
            ).bindparams(
                sa.bindparam("jid", type_=sa.Uuid()),
                sa.bindparam("uid", type_=sa.Uuid()),
            ),
            {"jid": run_id, "uid": user_id},
        )

    alembic_runner.migrate_up_one()  # 0001 -> 0002

    with alembic_engine.connect() as conn:
        visibility = conn.execute(
            sa.text("SELECT visibility FROM runs WHERE job_id = :id").bindparams(
                sa.bindparam("id", type_=sa.Uuid())
            ),
            {"id": run_id},
        ).scalar_one()

    assert visibility == "private"


def test_0002_downgrade_drops_visibility_column(alembic_runner, alembic_engine) -> None:
    alembic_runner.migrate_up_to("0002")
    alembic_runner.migrate_down_one()

    inspector = sa.inspect(alembic_engine)
    columns = {c["name"] for c in inspector.get_columns("runs")}
    assert "visibility" not in columns


# ---------------------------------------------------------------------------
# 0003 — dimensions expansion, history normalization, reports column
# ---------------------------------------------------------------------------


def test_0003_upgrade_backfills_dimensions_and_history(
    alembic_runner,
    alembic_engine,
    user_id: uuid.UUID,
    network_id: uuid.UUID,
) -> None:
    alembic_runner.migrate_up_to("0002")

    with alembic_engine.begin() as conn:
        _insert_user(conn, user_id, "alice")
        conn.execute(
            sa.text(
                "INSERT INTO networks "
                "(id, user_id, visibility, filename, file_path, "
                " dimensions_count, update_history) "
                "VALUES (:id, :uid, 'private', 'foo.nc', '/p/foo.nc', "
                ":dims, :hist)"
            ).bindparams(
                sa.bindparam("id", type_=sa.Uuid()),
                sa.bindparam("uid", type_=sa.Uuid()),
                sa.bindparam("dims", type_=sa.JSON()),
                sa.bindparam("hist", type_=sa.JSON()),
            ),
            {
                "id": network_id,
                "uid": user_id,
                "dims": {"timesteps": 8760, "periods": 1, "scenarios": 3},
                "hist": [
                    "2026-01-01T00:00:00+00:00",
                    "2026-02-01T00:00:00+00:00",
                ],
            },
        )

    alembic_runner.migrate_up_one()

    with alembic_engine.connect() as conn:
        row = conn.execute(
            sa.text(
                "SELECT dimensions, update_history, reports "
                "FROM networks WHERE id = :id"
            ).bindparams(sa.bindparam("id", type_=sa.Uuid())),
            {"id": network_id},
        ).one()

    dims = _decode_json(row[0])
    hist = _decode_json(row[1])
    reports = _decode_json(row[2])

    assert dims["timesteps"]["count"] == 8760
    assert dims["periods"]["count"] == 1
    assert dims["scenarios"]["count"] == 3
    # Structured payload shape — keys present even when empty.
    assert dims["timesteps"]["start"] is None
    assert dims["periods"]["values"] == []
    assert dims["scenarios"]["truncated"] is False

    assert hist == ["2026-01-01T00:00:00", "2026-02-01T00:00:00"]
    assert reports is None


def test_0003_downgrade_collapses_dimensions(
    alembic_runner,
    alembic_engine,
    user_id: uuid.UUID,
    network_id: uuid.UUID,
) -> None:
    alembic_runner.migrate_up_to("0003")

    expanded = {
        "timesteps": {"count": 100, "start": None, "end": None, "freq": None},
        "periods": {"count": 2, "values": [], "truncated": False},
        "scenarios": {"count": 5, "names": [], "truncated": False},
    }
    with alembic_engine.begin() as conn:
        _insert_user(conn, user_id, "bob")
        conn.execute(
            sa.text(
                "INSERT INTO networks "
                "(id, user_id, visibility, filename, file_path, dimensions) "
                "VALUES (:id, :uid, 'private', 'foo.nc', '/p/foo.nc', :dims)"
            ).bindparams(
                sa.bindparam("id", type_=sa.Uuid()),
                sa.bindparam("uid", type_=sa.Uuid()),
                sa.bindparam("dims", type_=sa.JSON()),
            ),
            {"id": network_id, "uid": user_id, "dims": expanded},
        )

    alembic_runner.migrate_down_one()

    with alembic_engine.connect() as conn:
        row = conn.execute(
            sa.text("SELECT dimensions_count FROM networks WHERE id = :id").bindparams(
                sa.bindparam("id", type_=sa.Uuid())
            ),
            {"id": network_id},
        ).one()

    assert _decode_json(row[0]) == {"timesteps": 100, "periods": 2, "scenarios": 5}


# ---------------------------------------------------------------------------
# 0004 — is_external column on networks
# ---------------------------------------------------------------------------


def test_0004_backfills_is_external_on_existing_networks(
    alembic_runner,
    alembic_engine,
    user_id: uuid.UUID,
    network_id: uuid.UUID,
) -> None:
    alembic_runner.migrate_up_to("0003")

    with alembic_engine.begin() as conn:
        _insert_user(conn, user_id, "dave")
        conn.execute(
            sa.text(
                "INSERT INTO networks "
                "(id, user_id, visibility, filename, file_path) "
                "VALUES (:id, :uid, 'private', 'foo.nc', '/p/foo.nc')"
            ).bindparams(
                sa.bindparam("id", type_=sa.Uuid()),
                sa.bindparam("uid", type_=sa.Uuid()),
            ),
            {"id": network_id, "uid": user_id},
        )

    alembic_runner.migrate_up_one()  # 0003 -> 0004

    with alembic_engine.connect() as conn:
        is_external = conn.execute(
            sa.text("SELECT is_external FROM networks WHERE id = :id").bindparams(
                sa.bindparam("id", type_=sa.Uuid())
            ),
            {"id": network_id},
        ).scalar_one()

    assert bool(is_external) is False


def test_0004_downgrade_drops_is_external_column(
    alembic_runner, alembic_engine
) -> None:
    alembic_runner.migrate_up_to("0004")
    alembic_runner.migrate_down_one()

    inspector = sa.inspect(alembic_engine)
    columns = {c["name"] for c in inspector.get_columns("networks")}
    assert "is_external" not in columns


# ---------------------------------------------------------------------------
# 0005 — app_info single-row table
# ---------------------------------------------------------------------------


def test_0005_creates_app_info_table(alembic_runner, alembic_engine) -> None:
    alembic_runner.migrate_up_to("0005")

    inspector = sa.inspect(alembic_engine)
    assert "app_info" in inspector.get_table_names()
    columns = {c["name"] for c in inspector.get_columns("app_info")}
    assert {"id", "last_app_version", "last_migrated_at"}.issubset(columns)


def test_0005_downgrade_drops_app_info_table(alembic_runner, alembic_engine) -> None:
    alembic_runner.migrate_up_to("0005")
    alembic_runner.migrate_down_one()

    inspector = sa.inspect(alembic_engine)
    assert "app_info" not in inspector.get_table_names()


# ---------------------------------------------------------------------------
# 0013, projects table and project_id on the four owned resources
# ---------------------------------------------------------------------------

_PROJECT_TABLES = ("networks", "runs", "agent_sessions", "reports")


def _seed_owned_rows(
    conn: sa.Connection,
    user_id: uuid.UUID,
    network_id: uuid.UUID,
    run_id: uuid.UUID,
    report_id: uuid.UUID,
    session_id: uuid.UUID,
) -> None:
    """One row in each table that gains project_id."""
    _insert_user(conn, user_id, "erin")
    uid = sa.bindparam("uid", type_=sa.Uuid())
    conn.execute(
        sa.text(
            "INSERT INTO networks (id, user_id, visibility, filename, file_path) "
            "VALUES (:id, :uid, 'private', 'foo.nc', '/p/foo.nc')"
        ).bindparams(sa.bindparam("id", type_=sa.Uuid()), uid),
        {"id": network_id, "uid": user_id},
    )
    conn.execute(
        sa.text(
            "INSERT INTO runs (job_id, user_id, workflow, status, visibility) "
            "VALUES (:jid, :uid, 'wf', 'PENDING', 'private')"
        ).bindparams(sa.bindparam("jid", type_=sa.Uuid()), uid),
        {"jid": run_id, "uid": user_id},
    )
    conn.execute(
        sa.text(
            "INSERT INTO reports (id, user_id, name, content) "
            "VALUES (:id, :uid, 'r', :content)"
        ).bindparams(
            sa.bindparam("id", type_=sa.Uuid()),
            uid,
            sa.bindparam("content", type_=sa.JSON()),
        ),
        {"id": report_id, "uid": user_id, "content": {}},
    )
    conn.execute(
        sa.text(
            "INSERT INTO agent_sessions (id, user_id, name) VALUES (:id, :uid, 's')"
        ).bindparams(sa.bindparam("id", type_=sa.Uuid()), uid),
        {"id": session_id, "uid": user_id},
    )


def test_0013_creates_projects_table_and_columns(
    alembic_runner, alembic_engine
) -> None:
    alembic_runner.migrate_up_to("0012")
    alembic_runner.migrate_up_one()  # 0012 -> 0013

    inspector = sa.inspect(alembic_engine)
    assert "projects" in inspector.get_table_names()

    columns = {c["name"] for c in inspector.get_columns("projects")}
    assert {
        "id",
        "user_id",
        "name",
        "description",
        "visibility",
        "created_at",
        "updated_at",
    }.issubset(columns)

    for table in _PROJECT_TABLES:
        assert "project_id" in {c["name"] for c in inspector.get_columns(table)}
        index_names = {i["name"] for i in inspector.get_indexes(table)}
        assert f"ix_{table}_project_id" in index_names


def test_0013_existing_rows_get_null_project_id(
    alembic_runner,
    alembic_engine,
    user_id: uuid.UUID,
    network_id: uuid.UUID,
    run_id: uuid.UUID,
) -> None:
    report_id = uuid.uuid4()
    session_id = uuid.uuid4()

    alembic_runner.migrate_up_to("0012")
    with alembic_engine.begin() as conn:
        _seed_owned_rows(conn, user_id, network_id, run_id, report_id, session_id)

    alembic_runner.migrate_up_one()  # 0012 -> 0013

    lookups = [
        ("networks", "id", network_id),
        ("runs", "job_id", run_id),
        ("reports", "id", report_id),
        ("agent_sessions", "id", session_id),
    ]
    with alembic_engine.connect() as conn:
        for table, pk, value in lookups:
            project_id = conn.execute(
                sa.text(
                    f"SELECT project_id FROM {table} WHERE {pk} = :id"  # noqa: S608
                ).bindparams(sa.bindparam("id", type_=sa.Uuid())),
                {"id": value},
            ).scalar_one()
            assert project_id is None, table


def test_0013_downgrade_drops_projects(alembic_runner, alembic_engine) -> None:
    alembic_runner.migrate_up_to("0013")
    alembic_runner.migrate_down_one()

    inspector = sa.inspect(alembic_engine)
    assert "projects" not in inspector.get_table_names()
    for table in _PROJECT_TABLES:
        assert "project_id" not in {c["name"] for c in inspector.get_columns(table)}


# ---------------------------------------------------------------------------
# 0014, delete reports left without a project
# ---------------------------------------------------------------------------


def _insert_report(
    conn: sa.Connection,
    report_id: uuid.UUID,
    user_id: uuid.UUID,
    network_id: uuid.UUID,
    project_id: uuid.UUID | None,
) -> None:
    conn.execute(
        sa.text(
            "INSERT INTO reports (id, user_id, project_id, name, content) "
            "VALUES (:id, :uid, :pid, 'r', :content)"
        ).bindparams(
            sa.bindparam("id", type_=sa.Uuid()),
            sa.bindparam("uid", type_=sa.Uuid()),
            sa.bindparam("pid", type_=sa.Uuid()),
            sa.bindparam("content", type_=sa.JSON()),
        ),
        {
            "id": report_id,
            "uid": user_id,
            "pid": project_id,
            "content": {},
        },
    )
    conn.execute(
        sa.text(
            "INSERT INTO report_networks (report_id, network_id, position) "
            "VALUES (:rid, :nid, 0)"
        ).bindparams(
            sa.bindparam("rid", type_=sa.Uuid()), sa.bindparam("nid", type_=sa.Uuid())
        ),
        {"rid": report_id, "nid": network_id},
    )


def test_0014_deletes_orphan_reports_and_keeps_attached(
    alembic_runner,
    alembic_engine,
    user_id: uuid.UUID,
    network_id: uuid.UUID,
) -> None:
    project_id = uuid.uuid4()
    attached_report_id = uuid.uuid4()
    orphan_report_id = uuid.uuid4()

    alembic_runner.migrate_up_to("0013")
    with alembic_engine.begin() as conn:
        _insert_user(conn, user_id, "frank")
        conn.execute(
            sa.text(
                "INSERT INTO networks (id, user_id, visibility, filename, file_path) "
                "VALUES (:id, :uid, 'private', 'foo.nc', '/p/foo.nc')"
            ).bindparams(
                sa.bindparam("id", type_=sa.Uuid()),
                sa.bindparam("uid", type_=sa.Uuid()),
            ),
            {"id": network_id, "uid": user_id},
        )
        conn.execute(
            sa.text(
                "INSERT INTO projects (id, user_id, name, visibility) "
                "VALUES (:id, :uid, 'p', 'private')"
            ).bindparams(
                sa.bindparam("id", type_=sa.Uuid()),
                sa.bindparam("uid", type_=sa.Uuid()),
            ),
            {"id": project_id, "uid": user_id},
        )
        _insert_report(conn, attached_report_id, user_id, network_id, project_id)
        _insert_report(conn, orphan_report_id, user_id, network_id, None)

    alembic_runner.migrate_up_one()  # 0013 -> 0014

    with alembic_engine.connect() as conn:
        report_ids = set(
            conn.execute(
                sa.text("SELECT id FROM reports").columns(id=sa.Uuid())
            ).scalars()
        )
        assoc_ids = set(
            conn.execute(
                sa.text("SELECT report_id FROM report_networks").columns(
                    report_id=sa.Uuid()
                )
            ).scalars()
        )

    assert report_ids == {attached_report_id}
    assert assoc_ids == {attached_report_id}


# ---------------------------------------------------------------------------
# 0015, agent_session_id + agent_resumed on runs
# ---------------------------------------------------------------------------


def _fk_to(inspector: sa.Inspector, table: str, referred: str) -> dict[str, Any]:
    """The single foreign key on `table` pointing at `referred`."""
    fks = [
        fk
        for fk in inspector.get_foreign_keys(table)
        if fk["referred_table"] == referred
    ]
    assert len(fks) == 1, fks
    return fks[0]


def test_0015_adds_agent_columns_to_runs(alembic_runner, alembic_engine) -> None:
    alembic_runner.migrate_up_to("0014")
    alembic_runner.migrate_up_one()  # 0014 -> 0015

    inspector = sa.inspect(alembic_engine)
    columns = {c["name"]: c for c in inspector.get_columns("runs")}
    assert columns["agent_session_id"]["nullable"] is True
    assert "agent_resumed" in columns
    assert columns["agent_resumed"]["nullable"] is False

    index_names = {i["name"] for i in inspector.get_indexes("runs")}
    assert "ix_runs_agent_session_id" in index_names

    fk = _fk_to(inspector, "runs", "agent_sessions")
    assert fk["constrained_columns"] == ["agent_session_id"]
    assert fk["options"].get("ondelete") == "SET NULL"


def test_0015_backfills_agent_resumed_false(
    alembic_runner,
    alembic_engine,
    user_id: uuid.UUID,
    run_id: uuid.UUID,
) -> None:
    alembic_runner.migrate_up_to("0014")
    with alembic_engine.begin() as conn:
        _insert_user(conn, user_id, "grace")
        conn.execute(
            sa.text(
                "INSERT INTO runs (job_id, user_id, workflow, status, visibility) "
                "VALUES (:jid, :uid, 'wf', 'PENDING', 'private')"
            ).bindparams(
                sa.bindparam("jid", type_=sa.Uuid()),
                sa.bindparam("uid", type_=sa.Uuid()),
            ),
            {"jid": run_id, "uid": user_id},
        )

    alembic_runner.migrate_up_one()  # 0014 -> 0015

    with alembic_engine.connect() as conn:
        row = conn.execute(
            sa.text(
                "SELECT agent_session_id, agent_resumed FROM runs WHERE job_id = :id"
            ).bindparams(sa.bindparam("id", type_=sa.Uuid())),
            {"id": run_id},
        ).one()

    assert row[0] is None
    assert bool(row[1]) is False


def test_0015_downgrade_drops_agent_columns(alembic_runner, alembic_engine) -> None:
    alembic_runner.migrate_up_to("0015")
    alembic_runner.migrate_down_one()

    inspector = sa.inspect(alembic_engine)
    columns = {c["name"] for c in inspector.get_columns("runs")}
    assert "agent_session_id" not in columns
    assert "agent_resumed" not in columns


def test_0015_deleting_session_nulls_agent_session_id(
    alembic_runner,
    alembic_engine,
    user_id: uuid.UUID,
    run_id: uuid.UUID,
) -> None:
    session_id = uuid.uuid4()
    alembic_runner.migrate_up_to("0015")

    with alembic_engine.connect() as conn:
        # SQLite ignores FK actions unless enforcement is enabled per connection.
        # The pragma persists on the physical connection past the rollback.
        if conn.dialect.name == "sqlite":
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            conn.rollback()

        with conn.begin():
            _insert_user(conn, user_id, "heidi")
            conn.execute(
                sa.text(
                    "INSERT INTO agent_sessions (id, user_id, name) "
                    "VALUES (:id, :uid, 's')"
                ).bindparams(
                    sa.bindparam("id", type_=sa.Uuid()),
                    sa.bindparam("uid", type_=sa.Uuid()),
                ),
                {"id": session_id, "uid": user_id},
            )
            conn.execute(
                sa.text(
                    "INSERT INTO runs "
                    "(job_id, user_id, workflow, status, visibility, agent_session_id) "
                    "VALUES (:jid, :uid, 'wf', 'PENDING', 'private', :sid)"
                ).bindparams(
                    sa.bindparam("jid", type_=sa.Uuid()),
                    sa.bindparam("uid", type_=sa.Uuid()),
                    sa.bindparam("sid", type_=sa.Uuid()),
                ),
                {"jid": run_id, "uid": user_id, "sid": session_id},
            )

        with conn.begin():
            conn.execute(
                sa.text("DELETE FROM agent_sessions WHERE id = :id").bindparams(
                    sa.bindparam("id", type_=sa.Uuid())
                ),
                {"id": session_id},
            )

        agent_session_id = conn.execute(
            sa.text("SELECT agent_session_id FROM runs WHERE job_id = :id").bindparams(
                sa.bindparam("id", type_=sa.Uuid())
            ),
            {"id": run_id},
        ).scalar_one()

    assert agent_session_id is None


# ---------------------------------------------------------------------------
# 0016, drop user_oauth_providers and prune OAuth-only users
# ---------------------------------------------------------------------------


def test_0016_drops_user_oauth_providers_table(alembic_runner, alembic_engine) -> None:
    alembic_runner.migrate_up_to("0015")
    alembic_runner.migrate_up_one()  # 0015 -> 0016

    inspector = sa.inspect(alembic_engine)
    assert "user_oauth_providers" not in inspector.get_table_names()


def test_0016_deletes_oauth_only_users_and_keeps_the_rest(
    alembic_runner, alembic_engine
) -> None:
    admin_id = uuid.uuid4()
    system_id = uuid.uuid4()
    demo_id = uuid.uuid4()
    bot_id = uuid.uuid4()
    bot_key_id = uuid.uuid4()
    oauth_user_id = uuid.uuid4()
    pending_user_id = uuid.uuid4()

    alembic_runner.migrate_up_to("0015")
    with alembic_engine.begin() as conn:
        for uid, username, role in (
            (admin_id, "alice", "admin"),
            (system_id, "system", "user"),
            (demo_id, "demo", "user"),
            (bot_id, "ci-bot", "bot"),
            (oauth_user_id, "octocat", "user"),
            (pending_user_id, "waiter", "pending"),
        ):
            conn.execute(
                sa.text(
                    "INSERT INTO users (id, username, role) VALUES (:id, :u, :r)"
                ).bindparams(sa.bindparam("id", type_=sa.Uuid())),
                {"id": uid, "u": username, "r": role},
            )
        # A bot's api key must survive with it, not cascade away.
        conn.execute(
            sa.text(
                "INSERT INTO api_keys (id, user_id, name, key_hash, key_prefix) "
                "VALUES (:id, :uid, 'ci', 'hash', 'prefix12')"
            ).bindparams(
                sa.bindparam("id", type_=sa.Uuid()),
                sa.bindparam("uid", type_=sa.Uuid()),
            ),
            {"id": bot_key_id, "uid": bot_id},
        )

    alembic_runner.migrate_up_one()  # 0015 -> 0016

    with alembic_engine.connect() as conn:
        remaining = set(conn.execute(sa.text("SELECT username FROM users")).scalars())
        surviving_keys = set(
            conn.execute(
                sa.text("SELECT id FROM api_keys").columns(id=sa.Uuid())
            ).scalars()
        )

    # OAuth-only users (user/pending) pruned; admin, bot, system, demo kept.
    assert remaining == {"alice", "system", "demo", "ci-bot"}
    assert bot_key_id in surviving_keys


# ---------------------------------------------------------------------------
# 0017, password_hash column and a unique index on users.email
# ---------------------------------------------------------------------------


def test_0017_adds_password_hash_and_unique_email_index(
    alembic_runner, alembic_engine
) -> None:
    alembic_runner.migrate_up_to("0016")
    alembic_runner.migrate_up_one()  # 0016 -> 0017

    inspector = sa.inspect(alembic_engine)
    columns = {c["name"]: c for c in inspector.get_columns("users")}
    assert "password_hash" in columns
    assert columns["password_hash"]["nullable"] is True

    email_indexes = [
        i for i in inspector.get_indexes("users") if i["column_names"] == ["email"]
    ]
    assert len(email_indexes) == 1, email_indexes
    assert bool(email_indexes[0]["unique"]) is True


def test_0017_downgrade_drops_password_hash_and_email_index(
    alembic_runner, alembic_engine
) -> None:
    alembic_runner.migrate_up_to("0017")
    alembic_runner.migrate_down_one()

    inspector = sa.inspect(alembic_engine)
    columns = {c["name"] for c in inspector.get_columns("users")}
    assert "password_hash" not in columns
    assert not any(
        i["column_names"] == ["email"] for i in inspector.get_indexes("users")
    )


# ---------------------------------------------------------------------------
# 0018, runtime_settings key-value store
# ---------------------------------------------------------------------------


def test_0018_creates_runtime_settings_table(alembic_runner, alembic_engine) -> None:
    alembic_runner.migrate_up_to("0017")
    alembic_runner.migrate_up_one()  # 0017 -> 0018

    inspector = sa.inspect(alembic_engine)
    assert "runtime_settings" in inspector.get_table_names()
    columns = {c["name"] for c in inspector.get_columns("runtime_settings")}
    assert {"key", "value", "updated_at"}.issubset(columns)


def test_0018_downgrade_drops_runtime_settings_table(
    alembic_runner, alembic_engine
) -> None:
    alembic_runner.migrate_up_to("0018")
    alembic_runner.migrate_down_one()

    inspector = sa.inspect(alembic_engine)
    assert "runtime_settings" not in inspector.get_table_names()


# ---------------------------------------------------------------------------
# 0022, drop the run import machinery
# ---------------------------------------------------------------------------

_IMPORT_COLUMNS = {"import_networks", "import_claimed_at", "import_attempts", "cache"}


def test_0022_settles_uploading_runs_as_error(
    alembic_runner,
    alembic_engine,
    user_id: uuid.UUID,
    run_id: uuid.UUID,
) -> None:
    completed_id = uuid.uuid4()

    alembic_runner.migrate_up_to("0021")
    with alembic_engine.begin() as conn:
        _insert_user(conn, user_id, "ivan")
        for jid, status in ((run_id, "UPLOADING"), (completed_id, "COMPLETED")):
            conn.execute(
                sa.text(
                    "INSERT INTO runs (job_id, user_id, workflow, status, visibility) "
                    "VALUES (:jid, :uid, 'wf', :status, 'private')"
                ).bindparams(
                    sa.bindparam("jid", type_=sa.Uuid()),
                    sa.bindparam("uid", type_=sa.Uuid()),
                ),
                {"jid": jid, "uid": user_id, "status": status},
            )

    alembic_runner.migrate_up_one()  # 0021 -> 0022

    with alembic_engine.connect() as conn:
        statuses = dict(
            conn.execute(
                sa.text("SELECT job_id, status FROM runs").columns(job_id=sa.Uuid())
            ).all()
        )

    assert statuses[run_id] == "ERROR"
    assert statuses[completed_id] == "COMPLETED"


def test_0022_drops_the_import_columns(alembic_runner, alembic_engine) -> None:
    alembic_runner.migrate_up_to("0022")

    inspector = sa.inspect(alembic_engine)
    columns = {c["name"] for c in inspector.get_columns("runs")}
    assert not columns & _IMPORT_COLUMNS


def test_0022_downgrade_restores_the_import_columns(
    alembic_runner, alembic_engine
) -> None:
    alembic_runner.migrate_up_to("0022")
    alembic_runner.migrate_down_one()

    inspector = sa.inspect(alembic_engine)
    columns = {c["name"] for c in inspector.get_columns("runs")}
    assert _IMPORT_COLUMNS.issubset(columns)


# ---------------------------------------------------------------------------
# 0024, drop the agent workdirs table and the session link to it
# ---------------------------------------------------------------------------


def test_0024_drops_agent_workdirs_and_session_link(
    alembic_runner, alembic_engine
) -> None:
    alembic_runner.migrate_up_to("0024")

    inspector = sa.inspect(alembic_engine)
    assert "agent_workdirs" not in inspector.get_table_names()
    columns = {c["name"] for c in inspector.get_columns("agent_sessions")}
    assert "workdir_id" not in columns


def test_0024_downgrade_restores_agent_workdirs(alembic_runner, alembic_engine) -> None:
    alembic_runner.migrate_up_to("0024")
    alembic_runner.migrate_down_one()

    inspector = sa.inspect(alembic_engine)
    assert "agent_workdirs" in inspector.get_table_names()
    columns = {c["name"] for c in inspector.get_columns("agent_sessions")}
    assert "workdir_id" in columns


# ---------------------------------------------------------------------------
# 0025, ground-truth pin columns backfilled from the earliest run's git_sha
# ---------------------------------------------------------------------------


def test_0025_backfills_pin_from_earliest_run_git_sha(
    alembic_runner,
    alembic_engine,
    user_id: uuid.UUID,
) -> None:
    project_id = uuid.uuid4()
    early_run = uuid.uuid4()
    late_run = uuid.uuid4()

    alembic_runner.migrate_up_to("0024")
    with alembic_engine.begin() as conn:
        _insert_user(conn, user_id, "judy")
        conn.execute(
            sa.text(
                "INSERT INTO projects (id, user_id, name, visibility) "
                "VALUES (:id, :uid, 'p', 'private')"
            ).bindparams(
                sa.bindparam("id", type_=sa.Uuid()),
                sa.bindparam("uid", type_=sa.Uuid()),
            ),
            {"id": project_id, "uid": user_id},
        )
        for jid, sha, created in (
            (late_run, "late-sha", "2026-02-01T00:00:00"),
            (early_run, "early-sha", "2026-01-01T00:00:00"),
        ):
            conn.execute(
                sa.text(
                    "INSERT INTO runs "
                    "(job_id, user_id, project_id, workflow, status, visibility, "
                    " git_sha, created_at) "
                    "VALUES (:jid, :uid, :pid, 'wf', 'COMPLETED', 'private', "
                    " :sha, :created)"
                ).bindparams(
                    sa.bindparam("jid", type_=sa.Uuid()),
                    sa.bindparam("uid", type_=sa.Uuid()),
                    sa.bindparam("pid", type_=sa.Uuid()),
                ),
                {
                    "jid": jid,
                    "uid": user_id,
                    "pid": project_id,
                    "sha": sha,
                    "created": created,
                },
            )

    alembic_runner.migrate_up_one()  # 0024 -> 0025

    with alembic_engine.connect() as conn:
        workflow_sha = conn.execute(
            sa.text(
                "SELECT workflow_sha FROM projects WHERE id = :id"
            ).bindparams(sa.bindparam("id", type_=sa.Uuid())),
            {"id": project_id},
        ).scalar_one()

    assert workflow_sha == "early-sha"


def test_0025_downgrade_drops_pin_columns(alembic_runner, alembic_engine) -> None:
    alembic_runner.migrate_up_to("0025")
    alembic_runner.migrate_down_one()

    inspector = sa.inspect(alembic_engine)
    project_columns = {c["name"] for c in inspector.get_columns("projects")}
    assert "workflow_sha" not in project_columns
    assert "workflow_ref" not in project_columns
    message_columns = {c["name"] for c in inspector.get_columns("agent_messages")}
    assert "tree_sha" not in message_columns

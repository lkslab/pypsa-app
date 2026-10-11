"""The agent's read-only ad hoc SQL over a record: the guard and the back channel."""

import uuid
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.kernel.record import write_network_record
from pypsa_app.backend.models import Network, Project, ProjectMember, ProjectRole, User
from pypsa_app.backend.services.networks.sql import QueryError, check_readonly
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.helpers.agent import mint_turn
from tests.helpers.networks import sited_network

pytestmark = pytest.mark.prefect

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"


# --- check_readonly, as a pure function -----------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM static_Generator",
        "select * from static_Generator",
        "WITH x AS (SELECT 1) SELECT * FROM x",
        "DESCRIBE static_Bus",
        "SHOW TABLES",
        "  SELECT 1  ",
        "SELECT 1;",
    ],
)
def test_check_readonly_allows(sql: str) -> None:
    check_readonly(sql)


def test_check_readonly_strips_trailing_semicolon() -> None:
    assert check_readonly("SELECT 1;") == "SELECT 1"


def test_check_readonly_rejects_empty() -> None:
    with pytest.raises(QueryError):
        check_readonly("   -- just a comment\n")


@pytest.mark.parametrize(
    ("sql", "word"),
    [
        ("INSERT INTO static_Bus VALUES (1)", "insert"),
        ("COPY static_Bus TO 'x.csv'", "copy"),
        ("ATTACH 'x.db' AS x", "attach"),
        ("SELECT * FROM read_parquet('x.parquet')", "read_parquet"),
        ("SELECT getenv('HOME')", "getenv"),
    ],
)
def test_check_readonly_rejects_denied_word(sql: str, word: str) -> None:
    with pytest.raises(QueryError) as exc_info:
        check_readonly(sql)
    assert word in str(exc_info.value).lower()


def test_check_readonly_rejects_two_statements() -> None:
    with pytest.raises(QueryError):
        check_readonly("SELECT 1; SELECT 2")


def test_check_readonly_allows_denied_word_inside_string_literal() -> None:
    check_readonly("SELECT 'please copy this text' AS note")


def test_check_readonly_allows_reserved_words_as_aliases() -> None:
    """`load`/`import`/`export`/`set` are ordinary PyPSA column names."""
    check_readonly("SELECT 1 AS load, 2 AS import, 3 AS export, 4 AS set")


def test_check_readonly_double_quoted_identifier_does_not_desync_the_scan() -> None:
    """A `'` inside a `"..."` identifier must not mask the rest of the query.

    Before double-quoted identifiers were tracked as their own quoted run,
    the stray `'` here flipped the scanner into "inside a string" for the
    remainder of the statement, hiding `read_csv` from the denied-word scan.
    """
    with pytest.raises(QueryError) as exc_info:
        check_readonly("SELECT 1 AS \"it's\", * FROM read_csv('/etc/passwd')")
    assert "read_csv" in str(exc_info.value).lower()


def test_check_readonly_double_quoted_identifier_hides_dashdash() -> None:
    """A `--` inside a `"..."` identifier is ordinary text, not a comment
    marker, so the query passes through unchanged."""
    sql = 'SELECT 1 AS "a--b"'
    assert check_readonly(sql) == sql


def test_check_readonly_strips_comment_after_escaped_double_quote() -> None:
    """The identifier's doubled `""` escape must not desync the comment scan:
    the trailing `-- comment` past it is still stripped."""
    sql = 'SELECT \'x\' AS "y""z" -- trailing'
    assert check_readonly(sql) == 'SELECT \'x\' AS "y""z"'


# --- HTTP back channel -------------------------------------------------


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory(
        (agent_router, AGENT_PREFIX),
        mode="server",
        agent_service_url="http://agent:8000",
        agent_service_secret="test-secret",
        agent_llm_api_key="sk-test",
    )


@pytest.fixture
def agent_client(app: FastAPI) -> TestClient:
    return TestClient(app)


def _add_project(db: Session, owner: User) -> Project:
    project = Project(name="p")
    project.members.append(ProjectMember(user_id=owner.id, role=ProjectRole.OWNER))
    db.add(project)
    db.commit()
    db.refresh(project)
    return project


def _add_user(db: Session) -> User:
    from pypsa_app.backend.models import UserRole, UserStatus

    user = User(
        username=f"u-{uuid.uuid4().hex[:8]}",
        role=UserRole.MEMBER,
        status=UserStatus.ACTIVE,
    )
    db.add(user)
    db.commit()
    return user


def _add_network_with_record(
    db: Session, project: Project, tmp_path: Path, *, name: str = "net"
) -> Network:
    """A `Network` row in `project` backed by a real record on disk."""
    record_path = tmp_path / "records" / uuid.uuid4().hex
    write_network_record(sited_network(), record_path)
    network = Network(
        project_id=project.id,
        name=name,
        filename=f"{name}.nc",
        record_path=str(record_path),
    )
    db.add(network)
    db.commit()
    db.refresh(network)
    return network


def _query(agent_client: TestClient, token: str, network_id: uuid.UUID, sql: str):
    return agent_client.post(
        f"{AGENT_PREFIX}/networks/{network_id}/query",
        json={"sql": sql},
        headers={"Authorization": f"Bearer {token}"},
    )


def test_query_select_over_static_generator(
    agent_client: TestClient, db: Session, tmp_path: Path
) -> None:
    user = _add_user(db)
    project = _add_project(db, user)
    network = _add_network_with_record(db, project, tmp_path)
    token, _session = mint_turn(db, user, project)

    r = _query(agent_client, token, network.id, "SELECT * FROM static_Generator")

    assert r.status_code == 200, r.text
    body = r.json()
    assert "name" in body["columns"]
    assert body["row_count"] == len(body["rows"])
    assert body["truncated"] is False
    assert "static_Generator" in body["views"]
    names = {row[body["columns"].index("name")] for row in body["rows"]}
    assert names == {"wind1", "solarX"}


def test_query_with_statement(
    agent_client: TestClient, db: Session, tmp_path: Path
) -> None:
    user = _add_user(db)
    project = _add_project(db, user)
    network = _add_network_with_record(db, project, tmp_path)
    token, _session = mint_turn(db, user, project)

    sql = "WITH g AS (SELECT * FROM static_Generator) SELECT * FROM g"
    r = _query(agent_client, token, network.id, sql)

    assert r.status_code == 200, r.text
    assert len(r.json()["rows"]) == 2


def test_query_describe(agent_client: TestClient, db: Session, tmp_path: Path) -> None:
    user = _add_user(db)
    project = _add_project(db, user)
    network = _add_network_with_record(db, project, tmp_path)
    token, _session = mint_turn(db, user, project)

    r = _query(agent_client, token, network.id, "DESCRIBE static_Bus")

    assert r.status_code == 200, r.text
    assert "column_name" in r.json()["columns"]


def test_query_show_tables(
    agent_client: TestClient, db: Session, tmp_path: Path
) -> None:
    user = _add_user(db)
    project = _add_project(db, user)
    network = _add_network_with_record(db, project, tmp_path)
    token, _session = mint_turn(db, user, project)

    r = _query(agent_client, token, network.id, "SHOW TABLES")

    assert r.status_code == 200, r.text
    names = {row[0] for row in r.json()["rows"]}
    assert "static_Generator" in names


def test_query_truncates_at_cap(
    agent_client: TestClient, db: Session, tmp_path: Path
) -> None:
    user = _add_user(db)
    project = _add_project(db, user)
    network = _add_network_with_record(db, project, tmp_path)
    token, _session = mint_turn(db, user, project)

    r = _query(agent_client, token, network.id, "SELECT * FROM range(201)")

    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["rows"]) == 200
    assert body["row_count"] == 200
    assert body["truncated"] is True


def test_query_denied_query_is_422(
    agent_client: TestClient, db: Session, tmp_path: Path
) -> None:
    user = _add_user(db)
    project = _add_project(db, user)
    network = _add_network_with_record(db, project, tmp_path)
    token, _session = mint_turn(db, user, project)

    r = _query(agent_client, token, network.id, "INSERT INTO static_Bus VALUES (1)")

    assert r.status_code == 422
    assert "insert" in r.json()["detail"].lower()


def test_query_replacement_scan_outside_record_is_422(
    agent_client: TestClient, db: Session, tmp_path: Path
) -> None:
    """A bare `FROM '<path>'` replacement scan passes `check_readonly` (no
    denied keyword involved), so it is the connection-level lockdown in
    `query_record`, not the guard, that must refuse it.
    """
    user = _add_user(db)
    project = _add_project(db, user)
    network = _add_network_with_record(db, project, tmp_path)
    token, _session = mint_turn(db, user, project)
    secret = tmp_path / "secret.txt"
    secret.write_text("top secret")

    r = _query(agent_client, token, network.id, f"SELECT * FROM '{secret}'")

    assert r.status_code == 422


def test_query_alias_named_load_succeeds(
    agent_client: TestClient, db: Session, tmp_path: Path
) -> None:
    """`load` is a denied-statement keyword only as the first word, not as
    an ordinary column alias over a PyPSA record."""
    user = _add_user(db)
    project = _add_project(db, user)
    network = _add_network_with_record(db, project, tmp_path)
    token, _session = mint_turn(db, user, project)

    r = _query(agent_client, token, network.id, "SELECT 1 AS load")

    assert r.status_code == 200, r.text
    assert r.json()["columns"] == ["load"]


def test_query_unknown_view_is_422_with_duckdb_message(
    agent_client: TestClient, db: Session, tmp_path: Path
) -> None:
    user = _add_user(db)
    project = _add_project(db, user)
    network = _add_network_with_record(db, project, tmp_path)
    token, _session = mint_turn(db, user, project)

    r = _query(agent_client, token, network.id, "SELECT * FROM static_Nonesuch")

    assert r.status_code == 422
    assert "static_Nonesuch" in r.json()["detail"]
    assert "Component views: " in r.json()["detail"]
    assert "static_Bus" in r.json()["detail"].split("Component views: ")[1]


def test_query_network_outside_project_is_404(
    agent_client: TestClient, db: Session, tmp_path: Path
) -> None:
    user = _add_user(db)
    project = _add_project(db, user)
    other_project = _add_project(db, user)
    network = _add_network_with_record(db, other_project, tmp_path)
    token, _session = mint_turn(db, user, project)

    r = _query(agent_client, token, network.id, "SELECT 1")

    assert r.status_code == 404
    assert r.json()["detail"] == "Network not found"


def test_query_missing_record_is_404(
    agent_client: TestClient, db: Session, tmp_path: Path
) -> None:
    user = _add_user(db)
    project = _add_project(db, user)
    network = Network(
        project_id=project.id,
        name="gone",
        filename="gone.nc",
        record_path=str(tmp_path / "does-not-exist"),
    )
    db.add(network)
    db.commit()
    db.refresh(network)
    token, _session = mint_turn(db, user, project)

    r = _query(agent_client, token, network.id, "SELECT 1")

    assert r.status_code == 404
    assert r.json()["detail"] == "Network not found"


def test_list_networks_carries_record_path_and_flags_missing(
    agent_client: TestClient, db: Session, tmp_path: Path
) -> None:
    user = _add_user(db)
    project = _add_project(db, user)
    present = _add_network_with_record(db, project, tmp_path, name="present")
    missing = Network(
        project_id=project.id,
        name="missing",
        filename="missing.nc",
        record_path=str(tmp_path / "does-not-exist"),
    )
    db.add(missing)
    db.commit()
    token, _session = mint_turn(db, user, project)

    r = agent_client.get(
        f"{AGENT_PREFIX}/networks", headers={"Authorization": f"Bearer {token}"}
    )

    assert r.status_code == 200, r.text
    items = r.json()
    by_name = {item["name"]: item for item in items}
    assert set(by_name) == {"present", "missing"}
    assert by_name["present"]["record_path"] == str(present.record_path)
    assert by_name["present"]["record_missing"] is False
    # A network whose record has gone from disk stays listed, flagged, with
    # no path a script could try to mount.
    assert by_name["missing"]["record_missing"] is True
    assert by_name["missing"]["record_path"] is None
    assert by_name["present"]["ref"] == f':network{{id="{present.id}"}}'


def test_query_lists_the_weighting_and_meta_views(
    agent_client: TestClient, db: Session, tmp_path: Path
) -> None:
    user = _add_user(db)
    project = _add_project(db, user)
    network = _add_network_with_record(db, project, tmp_path)
    token, _session = mint_turn(db, user, project)

    r = _query(agent_client, token, network.id, "SELECT * FROM network_meta")

    assert r.status_code == 200, r.text
    body = r.json()
    assert {
        "snapshot_weightings",
        "period_weightings",
        "scenario_weightings",
        "network_meta",
        "network_metadata",
    } <= set(body["views"])
    assert body["row_count"] == 1
    assert "solved" in body["columns"]


def test_query_network_metadata_filtered_by_key(
    agent_client: TestClient, db: Session, tmp_path: Path
) -> None:
    user = _add_user(db)
    project = _add_project(db, user)
    n = sited_network()
    n.meta = {"run": {"clustering": {"n_clusters": 37}}, "version": "1.2"}
    record_path = tmp_path / "records" / uuid.uuid4().hex
    write_network_record(n, record_path)
    network = Network(
        project_id=project.id,
        name="meta-net",
        filename="meta-net.nc",
        record_path=str(record_path),
    )
    db.add(network)
    db.commit()
    db.refresh(network)
    token, _session = mint_turn(db, user, project)

    sql = (
        "SELECT CAST(json_extract(value, '$.clustering.n_clusters') AS INTEGER) "
        "AS n FROM network_metadata WHERE key = 'run'"
    )
    r = _query(agent_client, token, network.id, sql)

    assert r.status_code == 200, r.text
    body = r.json()
    assert "network_metadata" in body["views"]
    assert body["rows"] == [[37]]

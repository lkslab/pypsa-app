"""The agent's read-only ad hoc SQL over a record: the guard and the service the
`query_network` tool calls."""

import uuid
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import Project, ProjectMember, ProjectRole, User
from pypsa_app.backend.policy import Access
from pypsa_app.backend.services.agent import workdir_actions
from pypsa_app.backend.services.networks.sql import QueryError, check_readonly
from tests.helpers.networks import add_network, add_record_network, sited_network
from tests.helpers.users import editor_access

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


# --- the turn's query service ---------------------------------------------


@pytest.fixture(autouse=True)
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings_module.settings, "data_dir", str(tmp_path))


class _Answer:
    """A service call's outcome in the shape the old route answered: a status
    and the body, the refusal's detail for a `DomainError`."""

    def __init__(self, status_code: int, body: dict) -> None:
        self.status_code = status_code
        self._body = body
        self.text = str(body)

    def json(self) -> dict:
        return self._body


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
) -> str:
    """A record of the sited network in `project`'s workdir; returns its path."""
    del db, tmp_path
    return add_record_network(project, f"{name}.record", sited_network())


def _access(user: User, project: Project) -> Access:
    """The turn's read access: a viewer is enough to query."""
    return editor_access(project, user, ProjectRole.VIEWER)


def _query(access: Access, path: str, sql: str) -> _Answer:
    try:
        answer = workdir_actions.query_network(access, path, sql)
    except DomainError as e:
        return _Answer(e.status_code, {"detail": e.detail})
    return _Answer(200, answer.model_dump(mode="json"))


def test_query_select_over_static_generator(engine_db: Session, tmp_path: Path) -> None:
    user = _add_user(engine_db)
    project = _add_project(engine_db, user)
    network = _add_network_with_record(engine_db, project, tmp_path)
    access = _access(user, project)

    r = _query(access, network, "SELECT * FROM static_Generator")

    assert r.status_code == 200, r.text
    body = r.json()
    assert "name" in body["columns"]
    assert body["row_count"] == len(body["rows"])
    assert body["truncated"] is False
    assert "static_Generator" in body["views"]
    names = {row[body["columns"].index("name")] for row in body["rows"]}
    assert names == {"wind1", "solarX"}


def test_query_with_statement(engine_db: Session, tmp_path: Path) -> None:
    user = _add_user(engine_db)
    project = _add_project(engine_db, user)
    network = _add_network_with_record(engine_db, project, tmp_path)
    access = _access(user, project)

    sql = "WITH g AS (SELECT * FROM static_Generator) SELECT * FROM g"
    r = _query(access, network, sql)

    assert r.status_code == 200, r.text
    assert len(r.json()["rows"]) == 2


def test_query_describe(engine_db: Session, tmp_path: Path) -> None:
    user = _add_user(engine_db)
    project = _add_project(engine_db, user)
    network = _add_network_with_record(engine_db, project, tmp_path)
    access = _access(user, project)

    r = _query(access, network, "DESCRIBE static_Bus")

    assert r.status_code == 200, r.text
    assert "column_name" in r.json()["columns"]


def test_query_show_tables(engine_db: Session, tmp_path: Path) -> None:
    user = _add_user(engine_db)
    project = _add_project(engine_db, user)
    network = _add_network_with_record(engine_db, project, tmp_path)
    access = _access(user, project)

    r = _query(access, network, "SHOW TABLES")

    assert r.status_code == 200, r.text
    names = {row[0] for row in r.json()["rows"]}
    assert "static_Generator" in names


def test_query_truncates_at_cap(engine_db: Session, tmp_path: Path) -> None:
    user = _add_user(engine_db)
    project = _add_project(engine_db, user)
    network = _add_network_with_record(engine_db, project, tmp_path)
    access = _access(user, project)

    r = _query(access, network, "SELECT * FROM range(201)")

    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["rows"]) == 200
    assert body["row_count"] == 200
    assert body["truncated"] is True


def test_query_denied_query_is_422(engine_db: Session, tmp_path: Path) -> None:
    user = _add_user(engine_db)
    project = _add_project(engine_db, user)
    network = _add_network_with_record(engine_db, project, tmp_path)
    access = _access(user, project)

    r = _query(access, network, "INSERT INTO static_Bus VALUES (1)")

    assert r.status_code == 422
    assert "insert" in r.json()["detail"].lower()


def test_query_replacement_scan_outside_record_is_422(
    engine_db: Session, tmp_path: Path
) -> None:
    """A bare `FROM '<path>'` replacement scan passes `check_readonly` (no
    denied keyword involved), so it is the connection-level lockdown in
    `query_record`, not the guard, that must refuse it.
    """
    user = _add_user(engine_db)
    project = _add_project(engine_db, user)
    network = _add_network_with_record(engine_db, project, tmp_path)
    access = _access(user, project)
    secret = tmp_path / "secret.txt"
    secret.write_text("top secret")

    r = _query(access, network, f"SELECT * FROM '{secret}'")

    assert r.status_code == 422


def test_query_alias_named_load_succeeds(engine_db: Session, tmp_path: Path) -> None:
    """`load` is a denied-statement keyword only as the first word, not as
    an ordinary column alias over a PyPSA record."""
    user = _add_user(engine_db)
    project = _add_project(engine_db, user)
    network = _add_network_with_record(engine_db, project, tmp_path)
    access = _access(user, project)

    r = _query(access, network, "SELECT 1 AS load")

    assert r.status_code == 200, r.text
    assert r.json()["columns"] == ["load"]


def test_query_unknown_view_is_422_with_duckdb_message(
    engine_db: Session, tmp_path: Path
) -> None:
    user = _add_user(engine_db)
    project = _add_project(engine_db, user)
    network = _add_network_with_record(engine_db, project, tmp_path)
    access = _access(user, project)

    r = _query(access, network, "SELECT * FROM static_Nonesuch")

    assert r.status_code == 422
    assert "static_Nonesuch" in r.json()["detail"]
    assert "Component views: " in r.json()["detail"]
    assert "static_Bus" in r.json()["detail"].split("Component views: ")[1]


def test_query_network_outside_project_is_404(
    engine_db: Session, tmp_path: Path
) -> None:
    user = _add_user(engine_db)
    project = _add_project(engine_db, user)
    other_project = _add_project(engine_db, user)
    network = _add_network_with_record(engine_db, other_project, tmp_path)
    access = _access(user, project)

    r = _query(access, network, "SELECT 1")

    assert r.status_code == 404
    assert r.json()["detail"] == "Network not found"


@pytest.mark.parametrize(
    "path", ["gone.record", "../escape.record", ".pypsa-app/x.record", "net.record"]
)
def test_query_path_that_is_no_record_is_404(engine_db: Session, path: str) -> None:
    user = _add_user(engine_db)
    project = _add_project(engine_db, user)
    access = _access(user, project)

    r = _query(access, path, "SELECT 1")

    assert r.status_code == 404
    assert r.json()["detail"] == "Network not found"


def test_list_networks_lists_the_projects_ready_records(engine_db: Session) -> None:
    user = _add_user(engine_db)
    project = _add_project(engine_db, user)
    path = add_network(project, name="present")
    access = _access(user, project)

    items = [n.model_dump(mode="json") for n in workdir_actions.list_networks(access)]
    by_name = {item["name"]: item for item in items}
    assert set(by_name) == {"present"}
    assert by_name["present"]["path"] == path
    assert by_name["present"]["ref"] == f':network{{id="{path}"}}'


def test_query_lists_the_weighting_and_meta_views(
    engine_db: Session, tmp_path: Path
) -> None:
    user = _add_user(engine_db)
    project = _add_project(engine_db, user)
    network = _add_network_with_record(engine_db, project, tmp_path)
    access = _access(user, project)

    r = _query(access, network, "SELECT * FROM network_meta")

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
    engine_db: Session, tmp_path: Path
) -> None:
    user = _add_user(engine_db)
    project = _add_project(engine_db, user)
    n = sited_network()
    n.meta = {"run": {"clustering": {"n_clusters": 37}}, "version": "1.2"}
    network = add_record_network(project, "meta-net.record", n)
    access = _access(user, project)

    sql = (
        "SELECT CAST(json_extract(value, '$.clustering.n_clusters') AS INTEGER) "
        "AS n FROM network_metadata WHERE key = 'run'"
    )
    r = _query(access, network, sql)

    assert r.status_code == 200, r.text
    body = r.json()
    assert "network_metadata" in body["views"]
    assert body["rows"] == [[37]]

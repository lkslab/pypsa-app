"""The app world: a migrated database, the test app over it, data fixtures on top.

Registered by name import (`from tests.support.worlds import *`) in the
conftests of the roots that need the app. A module configures the world by
overriding two data fixtures: `routers` (the routers `app` mounts) and
`settings_overrides` (applied on both database legs).
"""

import os
import shutil
import threading
from collections.abc import Iterator
from http.server import ThreadingHTTPServer
from pathlib import Path

import boto3
import pandas as pd
import pypsa
import pytest
import sqlalchemy as sa
from fastapi import APIRouter, FastAPI
from moto import mock_aws
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend import bucket as bucket_module
from pypsa_app.backend import database
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.error_handlers import install_exception_handlers
from pypsa_app.backend.auth import session as session_module
from pypsa_app.backend.bucket import Bucket
from pypsa_app.backend.database import build_engine, new_session
from pypsa_app.backend.migrations import run_migrations
from pypsa_app.backend.models import Project, User, UserRole, UserStatus
from pypsa_app.backend.schemas.turn import ProjectDirInfo
from pypsa_app.backend.services.agent.session_log import MemorySessionLog
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.backend.workdir.record import write_network_record
from tests.support.agent import EXEC_CONFIG, deps_for, local_exec
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend
from tests.support.fakes.envs import FakeEnvs
from tests.support.fakes.fakellm import _Handler
from tests.support.fakes.fakellm_endpoint import FakeEndpoint
from tests.support.fakes.session_store import FakeSessionStore
from tests.support.git import mark_checkout
from tests.support.settings import BUCKET_SETTINGS, settings_override
from tests.support.study import add_backend
from tests.support.users import add_project, add_user, admin_user
from tests.support.workdir import materialize

__all__ = [
    "alembic_config",
    "alembic_engine",
    "app",
    "db",
    "db_engine",
    "deps",
    "door",
    "engine_db",
    "fake_session_store",
    "fakellm_endpoint",
    "fakellm_server",
    "make_record",
    "nc_file",
    "nc_workdir_env",
    "project",
    "project_row",
    "registered_env",
    "routers",
    "sample_network",
    "settings_overrides",
    "store_env",
]

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _engine_params() -> list:
    params = [pytest.param("sqlite", id="sqlite")]
    if os.environ.get("TEST_POSTGRES_URL"):
        # One shared database, so every postgres leg runs on a single xdist worker.
        params.append(
            pytest.param(
                "postgres", id="postgres", marks=pytest.mark.xdist_group("postgres")
            )
        )
    else:
        params.append(
            pytest.param(
                "postgres",
                id="postgres",
                marks=pytest.mark.skip(reason="TEST_POSTGRES_URL not set"),
            )
        )
    return params


def _seed_admin(session: Session) -> User:
    """The `system` admin, inserted unless a world fixture already did."""
    admin = session.scalar(sa.select(User).where(User.username == "system"))
    if admin is None:
        admin = User(username="system", role=UserRole.ADMIN, status=UserStatus.ACTIVE)
        session.add(admin)
        session.commit()
    return admin


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    """Settings fields the world installs on both legs; override per module."""
    return {}


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    """`(router, prefix)` pairs `app` mounts; override per module."""
    return ()


def install_engine(leg: str, tmp_path: Path, overrides: dict[str, object]) -> Engine:
    """Install the settings and a clean engine for one database leg.

    `leg` is `"sqlite"` or `"postgres"`; a `mode="local"` override skips the
    postgres leg.
    """
    overrides = dict(overrides)
    # alembic/env.py reads settings.database_url, so migrations need it too.
    if leg == "sqlite":
        # Local mode derives the database URL from data_dir and rejects an explicit one.
        if overrides.get("mode") == "server":
            overrides.setdefault("database_url", f"sqlite:///{tmp_path}/pypsa-app.db")
        settings_override(data_dir=str(tmp_path), **overrides)
        url = settings_module.current().database_url
    else:
        if overrides.get("mode") == "local":
            pytest.skip("local mode has no postgres leg")
        url = os.environ["TEST_POSTGRES_URL"]
        rest = {
            key: value
            for key, value in overrides.items()
            if key not in ("mode", "database_url")
        }
        rest.setdefault("data_dir", str(tmp_path))
        settings_override(mode="server", database_url=url, **rest)

    engine = build_engine(url)

    if leg == "postgres":
        with engine.begin() as conn:
            conn.execute(sa.text("DROP SCHEMA public CASCADE"))
            conn.execute(sa.text("CREATE SCHEMA public"))

    database.engine.install(engine)
    return engine


@pytest.fixture(params=_engine_params())
def db_engine(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    settings_overrides: dict[str, object],
) -> Iterator[Engine]:
    """Clean SQLAlchemy engine, installed as the process's, over sqlite + postgres.

    A module asking `mode="local"` has no postgres leg. The postgres leg runs in
    server mode, so a moto bucket stands in for the one it requires.
    """
    if request.param != "postgres":
        yield install_engine(request.param, tmp_path, settings_overrides)
        return
    with mock_aws():
        engine = install_engine(request.param, tmp_path, settings_overrides)
        name = BUCKET_SETTINGS["store_bucket_name"]
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=name)
        bucket_module.client.install(
            Bucket(
                endpoint=None,
                name=name,
                access_key_id="k",
                secret_access_key="s",
                region="us-east-1",
                presign_seconds=600,
            )
        )
        yield engine


@pytest.fixture
def engine_db(db_engine: Engine) -> Iterator[Session]:
    """A session on a freshly migrated database, seeded with the `system` admin.

    Rides `db_engine`, so a test using it parametrises as `[sqlite]`/`[postgres]`
    and the postgres leg skips without `TEST_POSTGRES_URL`. `new_session()`
    resolves the same URL, so a second session opened in the test is a real
    concurrent writer.
    """
    run_migrations()
    with new_session() as session:
        _seed_admin(session)
        yield session


@pytest.fixture
def db(engine_db: Session) -> Session:
    """The `engine_db` session, under the name route and service tests use."""
    return engine_db


@pytest.fixture
def app(engine_db: Session, routers: tuple[tuple[APIRouter, str], ...]) -> FastAPI:
    """A FastAPI app over `engine_db`, mounting `routers`, as the seeded admin."""
    user_id = admin_user(engine_db).id

    app = FastAPI()
    install_exception_handlers(app)
    app.state.session_log = MemorySessionLog()
    for router, prefix in routers:
        app.include_router(router, prefix=prefix)

    async def _override_user() -> User | None:
        with new_session() as s:
            return s.get(User, user_id)

    app.dependency_overrides[get_current_user_optional] = _override_user
    return app


@pytest.fixture
def fake_session_store() -> FakeSessionStore:
    """Install a fresh fake as the process's session store."""
    store = FakeSessionStore()
    session_module.store.install(store)  # type: ignore[arg-type]
    return store


@pytest.fixture
def alembic_config() -> dict[str, str]:
    """Point pytest-alembic at the project alembic.ini."""
    return {"file": str(_REPO_ROOT / "alembic.ini")}


@pytest.fixture
def alembic_engine(db_engine: Engine) -> Engine:
    """Engine alias pytest-alembic looks up by name."""
    return db_engine


@pytest.fixture
def sample_network() -> pypsa.Network:
    """The tiny network every ingest fixture is built from.

    Real datetime snapshots rather than pypsa's ``"now"`` placeholder, so
    snapshots survive the record round-trip verbatim instead of being
    normalized to an epoch timestamp.
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=3, freq="h"))
    n.add("Carrier", ["AC", "wind"])
    n.add("Bus", "b0", carrier="AC")
    n.add("Generator", "g0", bus="b0", p_nom=5, carrier="wind")
    return n


@pytest.fixture
def nc_file(sample_network: pypsa.Network, tmp_path: Path) -> Path:
    """A minimal but valid PyPSA NetCDF file."""
    out = tmp_path / "sample.nc"
    sample_network.export_to_netcdf(out)
    return out


@pytest.fixture
def make_record(sample_network: pypsa.Network):
    """Factory writing the sample network as a record directory at a path."""

    def _make(path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        write_network_record(sample_network, path)
        return path

    return _make


@pytest.fixture
def fakellm_endpoint() -> Iterator[FakeEndpoint]:
    """A fakellm server on a free port and its scriptable endpoint."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    endpoint = FakeEndpoint(url=f"http://127.0.0.1:{server.server_port}/v1")
    server.endpoint = endpoint  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield endpoint
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.fixture
def fakellm_server(fakellm_endpoint: FakeEndpoint) -> str:
    """The base URL (`.../v1`) of a fakellm server, torn down after the test."""
    return fakellm_endpoint.url


@pytest.fixture
def store_env(engine_db: Session) -> tuple[Session, User, Project]:
    """The seeded admin and a project whose workspace is materialized."""
    user = engine_db.scalars(sa.select(User)).one()
    project = Project(name="p", workflow_sha="a" * 40)
    engine_db.add(project)
    engine_db.commit()
    engine_db.refresh(project)
    materialize(project)
    return engine_db, user, project


@pytest.fixture
def door(
    store_env: tuple[Session, User, Project],
) -> tuple[Session, Project, FakeComputeBackend]:
    """A project on a hub with a store, and a cluster backend named `slurm`."""
    db, _user, project = store_env
    add_backend(db, "slurm", local=False)
    fake = install_fake_backend(
        FakeComputeBackend(shares_storage=False, remote_files={})
    )
    return db, project, fake


@pytest.fixture
def registered_env(engine_db: Session, tmp_path: Path) -> tuple[Session, User, Project]:
    """A project registered on a directory the user owns, outside projects_path."""
    owned = tmp_path / "my-workflow"
    mark_checkout(owned)
    user = engine_db.scalars(sa.select(User)).one()
    project = Project(name="registered", path=str(owned))
    engine_db.add(project)
    engine_db.commit()
    engine_db.refresh(project)
    return engine_db, user, project


@pytest.fixture
def nc_workdir_env(
    store_env: tuple[Session, User, Project], nc_file: Path
) -> tuple[Session, User, Project, Path]:
    """A store with a run output .nc placed inside the workdir."""
    db, user, project = store_env
    source = project_dir(project) / "results" / "net.nc"
    source.parent.mkdir(parents=True)
    shutil.copy(nc_file, source)
    return db, user, project, source


@pytest.fixture
def project_row(engine_db: Session) -> Project:
    """A member-owned project with a materialized workspace."""
    row = add_project(engine_db, add_user(engine_db))
    row.workflow_sha = "a" * 40
    engine_db.commit()
    materialize(row)
    return row


@pytest.fixture
def project(project_row: Project) -> ProjectDirInfo:
    """`project_row` as the turn's project info."""
    return ProjectDirInfo(
        project_id=str(project_row.id), workdir=str(project_dir(project_row))
    )


@pytest.fixture
def deps(engine_db: Session, project: ProjectDirInfo, project_row: Project) -> TurnDeps:
    """Turn deps for `project_row`'s owner, on a local exec with fake envs."""
    user = engine_db.get(User, project_row.members[0].user_id)
    return deps_for(
        engine_db,
        user=user,
        project_row=project_row,
        exec=local_exec(EXEC_CONFIG.model_copy(), envs=FakeEnvs()),
        project=project,
    )

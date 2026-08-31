import contextvars
import os
import secrets
import tempfile
from collections.abc import Iterator
from pathlib import Path
from uuid import UUID

# Before anything imports prefect: keep its profile and result storage out of
# the developer's real ~/.prefect for the whole test process.
os.environ.setdefault(
    "PREFECT_HOME", tempfile.mkdtemp(prefix="pypsa-app-test-prefect-")
)

import pypsa
import pytest
import sqlalchemy as sa
from fastapi import APIRouter, FastAPI
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.alembic import run_migrations
from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.auth import session as session_module
from pypsa_app.backend.database import _session_factory, get_engine, new_session
from pypsa_app.backend.models import User, UserRole
from pypsa_app.backend.settings import settings


class FakeSessionStore:
    """In-memory stand-in for the Redis-backed SessionStore.

    Mirrors the public surface (create_session, get_user_id, touch,
    delete_session, delete_user_sessions, ping) and tracks a per-session
    remaining TTL so touch's half-life rule is observable without a Redis server.
    Reused by the auth tests across the overhaul.
    """

    def __init__(self, ttl: int | None = None) -> None:
        self.ttl = ttl if ttl is not None else settings.session_ttl
        # session_id -> (user_id, remaining_ttl_seconds)
        self._sessions: dict[str, tuple[UUID, int]] = {}
        self.expire_calls = 0

    def create_session(self, user_id: UUID) -> str:
        session_id = secrets.token_urlsafe(32)
        self._sessions[session_id] = (user_id, self.ttl)
        return session_id

    def get_user_id(self, session_id: str) -> UUID | None:
        entry = self._sessions.get(session_id)
        return entry[0] if entry else None

    def ttl_of(self, session_id: str) -> int:
        """Remaining TTL, or -2 for an unknown session (Redis's convention)."""
        entry = self._sessions.get(session_id)
        return entry[1] if entry else -2

    def set_ttl(self, session_id: str, remaining: int) -> None:
        """Test hook: force the remaining TTL to a known value."""
        user_id, _ = self._sessions[session_id]
        self._sessions[session_id] = (user_id, remaining)

    def touch(self, session_id: str) -> None:
        entry = self._sessions.get(session_id)
        if entry is None:
            return
        user_id, remaining = entry
        if remaining < 0:
            return
        if remaining < self.ttl // 2:
            self._sessions[session_id] = (user_id, self.ttl)
            self.expire_calls += 1

    def delete_session(self, session_id: str) -> bool:
        return self._sessions.pop(session_id, None) is not None

    def delete_user_sessions(
        self, user_id: UUID, *, except_session_id: str | None = None
    ) -> int:
        to_revoke = [
            sid
            for sid, (uid, _) in self._sessions.items()
            if uid == user_id and sid != except_session_id
        ]
        for sid in to_revoke:
            del self._sessions[sid]
        return len(to_revoke)

    def ping(self) -> bool:
        return True


@pytest.fixture
def fake_session_store(
    monkeypatch: pytest.MonkeyPatch,
) -> FakeSessionStore:
    """Patch get_session_store everywhere it is looked up to a fresh fake."""
    store = FakeSessionStore()
    monkeypatch.setattr(session_module, "get_session_store", lambda: store)
    import pypsa_app.backend.auth.authenticate as authenticate_module

    monkeypatch.setattr(authenticate_module, "get_session_store", lambda: store)
    return store


@pytest.fixture(autouse=True, scope="session")
def _no_developer_dotenv():
    """Settings() built inside tests must not read a developer .env.

    The env_file is disabled on the class, so every construction resolves from
    explicit kwargs and the env vars a test sets, nothing else.
    """
    previous = settings_module.Settings.model_config.get("env_file")
    settings_module.Settings.model_config["env_file"] = None
    yield
    settings_module.Settings.model_config["env_file"] = previous


def _engine_params() -> list:
    params = [pytest.param("sqlite", id="sqlite")]
    if os.environ.get("TEST_POSTGRES_URL"):
        params.append(pytest.param("postgres", id="postgres"))
    else:
        params.append(
            pytest.param(
                "postgres",
                id="postgres",
                marks=pytest.mark.skip(reason="TEST_POSTGRES_URL not set"),
            )
        )
    return params


@pytest.fixture(params=_engine_params())
def db_engine(
    request: pytest.FixtureRequest,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Clean SQLAlchemy engine, parametrized over sqlite + postgres."""
    if request.param == "sqlite":
        url = f"sqlite:///{tmp_path}/test.db"
    else:
        url = os.environ["TEST_POSTGRES_URL"]

    monkeypatch.setattr(settings_module.settings, "database_url", url)

    engine: Engine = create_engine(url)

    if request.param == "postgres":
        with engine.begin() as conn:
            conn.execute(sa.text("DROP SCHEMA public CASCADE"))
            conn.execute(sa.text("CREATE SCHEMA public"))

    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def alembic_config() -> dict[str, str]:
    """Point pytest-alembic at the project alembic.ini."""
    ini = Path(__file__).parent.parent / "alembic.ini"
    return {"file": str(ini)}


@pytest.fixture
def alembic_engine(db_engine: Engine) -> Engine:
    """Engine alias pytest-alembic looks up by name."""
    return db_engine


@pytest.fixture
def db(app: FastAPI) -> Session:
    """A session on the database the test app was just migrated onto.

    Shared so route tests stop each redefining the same one-liner. Depends on
    the file-local `app` fixture, which builds and migrates the database first.
    """
    with new_session() as session:
        yield session


@pytest.fixture
def nc_file(tmp_path: Path) -> Path:
    """A minimal but valid PyPSA NetCDF file."""
    n = pypsa.Network()
    n.add("Bus", "b0")
    out = tmp_path / "sample.nc"
    n.export_to_netcdf(out)
    return out


@pytest.fixture(autouse=True)
def fresh_engine():
    """Rebuild the engine per test, since each one points at its own database.

    get_engine and the session factory are cached for the life of a process,
    which is what production wants and what a test suite that reassigns
    settings.database_url every test does not.
    """
    get_engine.cache_clear()
    _session_factory.cache_clear()
    yield
    get_engine().dispose()
    get_engine.cache_clear()
    _session_factory.cache_clear()


@pytest.fixture(scope="session", autouse=True)
def _prefect_harness() -> Iterator[None]:
    """One throwaway Prefect API server for the whole test session.

    The harness applies its settings through an in-process context that other
    threads never see, so the API URL is also exported to the environment:
    that is what flow runs executed in worker threads and subprocesses resolve.
    Result storage gets the same treatment — pinned to one session directory in
    both the context and the environment — because Prefect's default resolves
    to ``~/.prefect/storage`` regardless of PREFECT_HOME, and reader and writer
    must agree on it.
    """
    import prefect.settings
    from prefect.testing.utilities import prefect_test_harness

    storage = Path(os.environ["PREFECT_HOME"]) / "storage"
    exported = {"PREFECT_LOCAL_STORAGE_PATH": str(storage)}
    with prefect_test_harness():
        exported["PREFECT_API_URL"] = prefect.settings.PREFECT_API_URL.value()
        previous = {key: os.environ.get(key) for key in exported}
        os.environ.update(exported)
        with prefect.settings.temporary_settings(
            updates={prefect.settings.PREFECT_LOCAL_STORAGE_PATH: str(storage)}
        ):
            try:
                yield
            finally:
                for key, value in previous.items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value


@pytest.fixture(autouse=True)
def _eager_flow_runs(request: pytest.FixtureRequest, fresh_engine, monkeypatch):
    """Execute submitted flows in-process instead of through a serve loop.

    A real serve loop runs flow runs as fresh subprocesses, which would see
    neither the per-test database nor any monkeypatched service. This seam
    replaces only the submission: a real flow run is created against the
    session's Prefect API and executed by the real flow engine in a worker
    thread, so ids, states, and persisted results stay authentic.

    Depending on fresh_engine and monkeypatch orders this teardown before
    theirs, so a still-running flow finishes against its own test's engine and
    settings instead of leaking into the next. Tests marked `prefect_serve`
    opt out and drive the real deployment path.
    """
    if request.node.get_closest_marker("prefect_serve"):
        yield
        return

    from concurrent.futures import ThreadPoolExecutor

    from prefect.client.orchestration import get_client
    from prefect.flow_engine import run_flow

    import pypsa_app.backend.main as main_module
    from pypsa_app.backend.tasks import dispatch, serving

    # A lifespan run in an unrelated test must not start the real serve loop:
    # the daemon thread and its environment edits are process-wide and would
    # outlive the test that spawned them.
    monkeypatch.setattr(main_module, "start_local_prefect", lambda: None)

    flows_by_path = {
        f"{fl.name}/{serving.DEPLOYMENT_NAME}": fl for fl in serving.SERVED_FLOWS
    }
    pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="test-flow")

    async def _submit_in_thread(name, parameters=None, **_):
        flow = flows_by_path[str(name)]
        async with get_client() as client:
            flow_run = await client.create_flow_run(flow, parameters=parameters)
        # copy_context: the flow engine must see the harness's settings
        # context, which plain threads do not inherit.
        ctx = contextvars.copy_context()
        pool.submit(ctx.run, run_flow, flow, flow_run=flow_run, parameters=parameters)
        return flow_run

    monkeypatch.setattr(dispatch, "arun_deployment", _submit_in_thread)
    yield
    pool.shutdown(wait=True)


@pytest.fixture
def app_factory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Factory: build a FastAPI test app with isolated sqlite DB and admin user."""

    def _make(
        *routers: tuple[APIRouter, str],
        **settings_overrides: object,
    ) -> FastAPI:
        url = f"sqlite:///{tmp_path}/test.db"
        monkeypatch.setattr(settings_module.settings, "database_url", url)
        monkeypatch.setattr(settings_module.settings, "data_dir", str(tmp_path))
        for name, value in settings_overrides.items():
            monkeypatch.setattr(settings_module.settings, name, value)
        run_migrations()

        # The real new_session, now that it resolves the URL on first use
        # rather than at import, so get_db needs no override.
        with new_session() as db:
            admin = User(username="system", role=UserRole.ADMIN)
            db.add(admin)
            db.commit()
            user_id = admin.id

        app = FastAPI()
        for router, prefix in routers:
            app.include_router(router, prefix=prefix)

        async def _override_user():
            with new_session() as s:
                return s.get(User, user_id)

        app.dependency_overrides[get_current_user_optional] = _override_user
        return app

    return _make

import os
import secrets
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pandas as pd
import pypsa
import pytest
import pytest_asyncio
import sqlalchemy as sa
from fastapi import APIRouter, FastAPI
from limits.aio.storage import memory as limits_memory
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

import pypsa_app.backend.settings as settings_module
from knowledge import Knowledge
from pypsa_app.backend import database, jobs_nudge, process_state
from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.error_handlers import install_exception_handlers
from pypsa_app.backend.auth import session as session_module
from pypsa_app.backend.database import build_engine, new_session
from pypsa_app.backend.jobs_nudge import MemoryJobNudge
from pypsa_app.backend.migrations import run_migrations
from pypsa_app.backend.models import User, UserRole, UserStatus
from pypsa_app.backend.services.agent.session_log import MemorySessionLog
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.record import write_network_record
from runner.exechost.settings import VmSettings
from runner.vm import MicroVMRuntime, VmCap, VmHost
from runner.vm.host import kvm_available
from tests.helpers.settings import settings_override

# Shared workdir-store fixtures (workdir tests).
pytest_plugins = [
    "tests.helpers.workdir",
    "tests.helpers.agent_services",
    "tests.helpers.fakellm_server",
]

# Repo root, used to resolve the default guest test image path below.
_REPO_ROOT = Path(__file__).parent.parent


def _default_guest_image() -> str:
    return os.environ.get("GUEST_TEST_IMAGE") or str(
        _REPO_ROOT / "data-exec" / "guest-image" / "guest.tar"
    )


def _is_path_like(image: str) -> bool:
    """True for a filesystem path (a tarball); false for a registry reference.

    A reference like ``ghcr.io/example/guest:latest`` never exists as a
    local file and needs none, unlike the tarball path `make guest-image`
    produces.
    """
    return image.endswith(".tar") or Path(image).is_absolute()


def _kvm_skip_reason() -> str | None:
    """Why a `kvm`-marked test can't run here, or None when it can."""
    if not kvm_available():
        return "KVM device /dev/kvm is missing or not accessible"
    image = _default_guest_image()
    if _is_path_like(image) and not Path(image).exists():
        return f"guest test image not found: {image}"
    return None


def pytest_runtest_setup(item: pytest.Item) -> None:
    """Gate `kvm`- and `knowledge`-marked tests on what they need to run.

    `kvm` needs a usable /dev/kvm and a guest image, `knowledge` the fetched
    zygon-knowledge submodule. Both skip by default (a macOS host or a
    checkout without the private submodule has neither), and the CI job that
    owns them sets REQUIRE_KVM_TESTS=1 or REQUIRE_KNOWLEDGE_TESTS=1 so a
    missing prerequisite fails loudly there instead of silently skipping.
    """
    if item.get_closest_marker("kvm") is not None:
        _skip_or_fail(_kvm_skip_reason(), "REQUIRE_KVM_TESTS")
    if item.get_closest_marker("knowledge") is not None:
        _skip_or_fail(_knowledge_skip_reason(), "REQUIRE_KNOWLEDGE_TESTS")


def _knowledge_skip_reason() -> str | None:
    """Why a `knowledge`-marked test can't run here, or None when it can."""
    if Knowledge.open(settings_module.KNOWLEDGE_ROOT, "pypsa-eur") is None:
        return "the knowledge submodule is not fetched (make knowledge)"
    return None


def _skip_or_fail(reason: str | None, require_env: str) -> None:
    if reason is None:
        return
    if os.environ.get(require_env) == "1":
        pytest.fail(reason)
    pytest.skip(reason)


class FakeFlowRedis:
    """In-memory stand-in for the generic key ops oidc.py's flow store uses.

    Covers setex, get, getdel and delete, the subset of the redis-py surface
    the OIDC state store touches. TTL is accepted but not clock-driven,
    tests that need an expired key call expire_now instead of sleeping.
    """

    def __init__(self) -> None:
        self._kv: dict[str, str] = {}

    def setex(self, key: str, ttl: int, value: str) -> None:
        del ttl  # matches redis-py's signature, TTL is not clock-enforced here
        self._kv[key] = value

    def get(self, key: str) -> str | None:
        return self._kv.get(key)

    def getdel(self, key: str) -> str | None:
        return self._kv.pop(key, None)

    def delete(self, key: str) -> int:
        return 1 if self._kv.pop(key, None) is not None else 0

    def expire_now(self, key: str) -> None:
        """Simulate the key's TTL having elapsed."""
        self._kv.pop(key, None)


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
        # Backs oidc.py's flow-state store, which reaches through
        # get_session_store().redis_client rather than a session-specific method.
        self.redis_client = FakeFlowRedis()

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


@pytest.fixture(autouse=True)
def _process_state() -> Iterator[None]:
    """Isolate every test from process state (settings, singletons and the nudge).

    Takes no fixtures and must be set up before `monkeypatch`.
    """
    instance = settings_module.current()
    yield
    settings_module.install(instance)
    process_state.reset()
    jobs_nudge.install(MemoryJobNudge())


@pytest.fixture
def fake_session_store() -> FakeSessionStore:
    """Install a fresh fake as the process's session store."""
    store = FakeSessionStore()
    session_module.store.install(store)  # type: ignore[arg-type]
    return store


@pytest.fixture(autouse=True)
def _frozen_ratelimit_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the clock `limits`' MemoryStorage counts windows by mid-minute,
    mid-hour and mid-day, so a test's burst of requests never straddles a
    window boundary, where the sliding counter's weighting of the previous
    window lets the N+1th request through."""
    monkeypatch.setattr(
        limits_memory, "time", SimpleNamespace(time=lambda: 1_800_000_030.0)
    )


@pytest.fixture(autouse=True)
def _no_otel_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    """A developer shell with an OTLP endpoint set must not turn assistant
    trace export on inside the suite. The tracing tests inject their own
    exporter through ``telemetry.configure(exporter=...)`` instead."""
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", raising=False)


@pytest.fixture(autouse=True, scope="session")
def _no_developer_dotenv():
    """Settings() built inside tests must not read a developer .env.

    The env_file is disabled on the class, so every construction resolves
    from explicit kwargs and the env vars a test sets, nothing else.
    """
    previous = settings_module.Settings.model_config.get("env_file")
    settings_module.Settings.model_config["env_file"] = None
    yield
    settings_module.Settings.model_config["env_file"] = previous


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


@pytest.fixture(params=_engine_params())
def db_engine(
    request: pytest.FixtureRequest,
    tmp_path,
):
    """Clean SQLAlchemy engine, installed as the process's, over sqlite + postgres."""
    # alembic/env.py reads settings.database_url, so migrations need it too.
    if request.param == "sqlite":
        settings_override(data_dir=str(tmp_path))
        url = settings.database_url
    else:
        url = os.environ["TEST_POSTGRES_URL"]
        settings_override(mode="server", database_url=url)

    engine = build_engine(url)

    if request.param == "postgres":
        with engine.begin() as conn:
            conn.execute(sa.text("DROP SCHEMA public CASCADE"))
            conn.execute(sa.text("CREATE SCHEMA public"))

    database.engine.install(engine)
    return engine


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
def engine_db(db_engine: Engine) -> Iterator[Session]:
    """A session on a freshly migrated database, over sqlite and postgres.

    Unlike `db` (sqlite only, via the app factory) this rides `db_engine`, so a
    test using it parametrises as `[sqlite]`/`[postgres]` and the postgres leg
    skips without `TEST_POSTGRES_URL`. `new_session()` resolves the same URL,
    so a second session opened in the test is a real concurrent writer.
    """
    run_migrations()
    with new_session() as session:
        yield session


@pytest.fixture
def db(app: FastAPI) -> Session:
    """A session on the database the test app was just migrated onto.

    Shared so route tests stop each redefining the same one-liner. Depends on
    the file-local `app` fixture, which builds and migrates the database first.
    """
    with new_session() as session:
        yield session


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


@pytest.fixture(autouse=True)
def _keep_caplog_handler(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep caplog working: `create_app` reconfigures logging with `force=True`."""
    monkeypatch.setattr(
        "pypsa_app.backend.observability.bootstrap.configure_logging", lambda *_: None
    )


@pytest.fixture(autouse=True)
def _bundled_knowledge(_process_state: None) -> None:
    """Unit tests ignore a developer's KNOWLEDGE_DIR unless passed `knowledge_dir`."""
    settings_override(knowledge_dir=None)


@pytest.fixture
def app_factory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Factory: build a FastAPI test app with isolated sqlite DB and admin user."""

    def _make(
        *routers: tuple[APIRouter, str],
        **settings_overrides: object,
    ) -> FastAPI:
        # Local mode derives the database URL from data_dir and rejects an explicit one.
        mode = settings_overrides.get("mode", settings_module.current().mode)
        if mode == "server":
            settings_overrides.setdefault(
                "database_url", f"sqlite:///{tmp_path}/pypsa-app.db"
            )
        settings_override(data_dir=str(tmp_path), **settings_overrides)
        run_migrations()

        # The real new_session, now that it resolves the URL on first use
        # rather than at import, so get_db needs no override.
        with new_session() as db:
            admin = User(
                username="system", role=UserRole.ADMIN, status=UserStatus.ACTIVE
            )
            db.add(admin)
            db.commit()
            user_id = admin.id

        app = FastAPI()
        install_exception_handlers(app)
        app.state.session_log = MemorySessionLog()
        for router, prefix in routers:
            app.include_router(router, prefix=prefix)

        async def _override_user():
            with new_session() as s:
                return s.get(User, user_id)

        app.dependency_overrides[get_current_user_optional] = _override_user
        return app

    return _make


@pytest.fixture(scope="session")
def guest_image() -> str:
    """Path or reference of the one microVM guest image the `kvm` suite
    boots, for every job class (tool-call VM, dry-run, run VM alike).

    `GUEST_TEST_IMAGE` overrides it; otherwise the tarball
    `make guest-image` (or the equivalent `docker buildx build` one-liner)
    produces locally. `pytest_runtest_setup` above already skipped every
    `kvm`-marked test before this fixture would be requested if the image is
    missing, so a test that reaches this fixture can assume it exists.
    """
    return _default_guest_image()


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def microvm_runtime(
    guest_image: str,
    tmp_path_factory: pytest.TempPathFactory,
):
    """A started `MicroVMRuntime`, shared by the whole `kvm` session.

    `loop_scope="session"` keeps it on the same event loop as the tests in
    `tests/runner/vm/test_executor_kvm.py` (which pins the same scope via its
    own `pytestmark`); pytest-asyncio's default function-scoped loop would
    otherwise tear down between tests while this session-scoped fixture (and
    the VMs/locks it holds) is still alive.
    """
    pixi_dir = tmp_path_factory.mktemp("pixi")
    vm = VmSettings(
        tool_cpus=1,
        tool_memory_mib=1024,
        image=guest_image,
        pixi_dir=str(pixi_dir),
        dryrun_cpus=1,
        dryrun_memory_mib=1024,
    )
    host = VmHost(vm, VmCap(4, 1.0))
    await host.start()
    yield MicroVMRuntime(host)
    await host.stop()

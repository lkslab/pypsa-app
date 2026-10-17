import contextvars
import os
import secrets
import tempfile
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

# Set before anything imports prefect, to keep its profile and result storage
# out of the developer's real ~/.prefect for the whole test process.
os.environ.setdefault(
    "PREFECT_HOME", tempfile.mkdtemp(prefix="pypsa-app-test-prefect-")
)

import pandas as pd
import pypsa
import pytest
import pytest_asyncio
import sqlalchemy as sa
from fastapi import APIRouter, FastAPI
from limits.aio.storage import memory as limits_memory
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

import pypsa_app.backend.settings as settings_module
from agent_contract import knowledge
from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.error_handlers import install_exception_handlers
from pypsa_app.backend.auth import oidc as oidc_module
from pypsa_app.backend.auth import session as session_module
from pypsa_app.backend.database import _session_factory, get_engine, new_session
from pypsa_app.backend.kernel.record import write_network_record
from pypsa_app.backend.migrations import run_migrations
from pypsa_app.backend.models import User, UserRole, UserStatus
from pypsa_app.backend.services.agent.turn_log import MemoryTurnLog
from pypsa_app.backend.services.agent.turn_spec import LOCAL_APP_URL_ENV
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from pypsa_app.backend.settings import settings
from runner.settings import VmSettings
from runner.vmhost import kvm_available
from tests.helpers import reaper
from tests.helpers.settings import settings_override

# Shared workdir-store fixtures (workdir tests).
pytest_plugins = ["tests.helpers.workdir", "tests.helpers.agent_asgi"]

# Repo root, used to resolve the default guest test image path below.
_REPO_ROOT = Path(__file__).parent.parent


def _default_guest_image() -> str:
    return os.environ.get("GUEST_TEST_IMAGE") or str(
        _REPO_ROOT / "data" / "guest-image" / "guest.tar"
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


def pytest_configure() -> None:
    """Unwind on SIGTERM/SIGHUP, in the controller and every xdist worker alike.

    The default handlers skip fixture teardown and atexit, which leaks the
    Prefect harness server of a killed run.
    """
    reaper.unwind_on_termination()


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
    if not knowledge.is_available(settings_module.KNOWLEDGE_ROOT):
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
def _restore_installed_settings() -> Iterator[None]:
    """Reinstall the pre-test settings instance and its explicit-field state.

    Takes no fixtures and must be set up before `monkeypatch` so its teardown
    runs after monkeypatch's undo. Autouse fixtures are set up in name order,
    so `_bundled_knowledge`, the first to pull in monkeypatch, depends on it.
    """
    instance = settings_module.current()
    state = dict(instance.__dict__)
    fields_set = set(instance.__pydantic_fields_set__)
    yield
    settings_module.install(instance)
    instance.__dict__.clear()
    instance.__dict__.update(state)
    instance.__pydantic_fields_set__.clear()
    instance.__pydantic_fields_set__.update(fields_set)


@pytest.fixture
def fake_session_store(
    monkeypatch: pytest.MonkeyPatch,
) -> FakeSessionStore:
    """Patch get_session_store everywhere it is looked up to a fresh fake."""
    store = FakeSessionStore()
    monkeypatch.setattr(session_module, "get_session_store", lambda: store)
    import pypsa_app.backend.auth.authenticate as authenticate_module

    monkeypatch.setattr(authenticate_module, "get_session_store", lambda: store)
    monkeypatch.setattr(oidc_module, "get_session_store", lambda: store)
    return store


@pytest.fixture(autouse=True)
def _local_app_url(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test gets the pinned local app URL `cli.py` exports before
    serving, so local-mode turn tests don't each need to set it themselves.
    Tests exercising the absent-var 503 path override with
    `monkeypatch.delenv(LOCAL_APP_URL_ENV)`.
    """
    monkeypatch.setenv(LOCAL_APP_URL_ENV, "http://127.0.0.1:8000")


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

    The env_file is disabled on the classes, so every construction resolves
    from explicit kwargs and the env vars a test sets, nothing else.
    `VmSettings` reads the same .env, including inside Settings' validators,
    so it is disabled alongside.
    """
    previous = settings_module.Settings.model_config.get("env_file")
    vm_previous = VmSettings.model_config.get("env_file")
    settings_module.Settings.model_config["env_file"] = None
    VmSettings.model_config["env_file"] = None
    yield
    settings_module.Settings.model_config["env_file"] = previous
    VmSettings.model_config["env_file"] = vm_previous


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


@pytest.fixture(autouse=True)
def _fresh_oidc_client():
    """Rebuild the cached OIDC client per test.

    OIDCClient snapshots settings.oidc_* at construction, so a client cached
    from one test's monkeypatched settings would otherwise leak into the
    next test module (get_oidc_client is process-lifetime @lru_cache,
    same shape as get_engine above).
    """
    oidc_module.get_oidc_client.cache_clear()
    yield
    oidc_module.get_oidc_client.cache_clear()


@pytest.fixture(scope="session")
def _prefect_harness() -> Iterator[None]:
    """One throwaway Prefect API server for the whole test session.

    Pulled lazily by tests marked `prefect` or `prefect_serve`, so the ~4s
    boot is paid once per session and only if something needs it. Everything
    in-process (the eager seam below, direct flow calls) inherits the harness
    settings through the context. Result storage is pinned to one session
    directory on top, because Prefect's default resolves to
    ``~/.prefect/storage`` regardless of PREFECT_HOME. Deliberately not
    exported to the environment, because PREFECT_API_URL in the env would read
    into the app's server-only `prefect_api_url` setting and break every
    local-mode `Settings()` a test builds. The one test that spawns real
    subprocesses (`prefect_serve`) exports what it needs itself.
    """
    import prefect.settings
    from prefect.server.api.server import SubprocessASGIServer
    from prefect.testing.utilities import prefect_test_harness

    storage = Path(os.environ["PREFECT_HOME"]) / "storage"
    with (
        prefect_test_harness(),
        prefect.settings.temporary_settings(
            updates={prefect.settings.PREFECT_LOCAL_STORAGE_PATH: str(storage)}
        ),
    ):
        # The harness registers its server as the default instance. Read the pid
        # only now, since start() may respawn the process.
        server = SubprocessASGIServer._instances[None].server_process
        watchdog = reaper.watch(server.pid) if server else None
        try:
            yield
        finally:
            if watchdog:
                watchdog.kill()
                watchdog.wait()


@pytest.fixture(autouse=True)
def _keep_caplog_handler(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep caplog working: `create_app` reconfigures logging with `force=True`."""
    monkeypatch.setattr("pypsa_app.backend.main.configure_logging", lambda *_: None)


@pytest.fixture(autouse=True)
def _in_process_local_agent(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Serve the agent app in-process in local-mode lifespans instead of spawning it."""
    from pypsa_app.backend import boot
    from pypsa_app.backend.services.agent import endpoint
    from tests.helpers.agent_asgi import start_asgi_agent, stop_asgi_agent

    monkeypatch.setattr(boot, "start_local_agent", start_asgi_agent)
    monkeypatch.setattr(boot, "stop_local_agent", stop_asgi_agent)
    yield
    endpoint.reset()


@pytest.fixture(autouse=True)
def _bundled_knowledge(
    _restore_installed_settings: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unit tests read fixture trees through KNOWLEDGE_ROOT, never a developer's
    KNOWLEDGE_DIR (a local .env may point the singleton at a real checkout)."""
    monkeypatch.setattr(settings_module.settings, "knowledge_dir", None)


@pytest.fixture(autouse=True)
def _eager_flow_runs(request: pytest.FixtureRequest, fresh_engine, monkeypatch):
    """Execute submitted flows in-process instead of through a serve loop.

    Branches on marker to keep the Prefect harness out of the common path:

    - `prefect`: pulls the harness lazily, then installs the seam below. A
      real serve loop runs flow runs as fresh subprocesses, which would see
      neither the per-test database nor any monkeypatched service. This seam
      replaces only the submission: a real flow run is created against the
      session's Prefect API and executed by the real flow engine in a worker
      thread, so ids, states, and persisted results stay authentic.
    - `prefect_serve`: pulls the harness lazily and yields, driving the real
      deployment path instead.
    - no marker: skips the harness entirely and monkeypatches the submission
      points to raise, so a test that starts submitting flows without the
      marker fails loudly instead of quietly hitting a real API.

    Depending on fresh_engine and monkeypatch orders this teardown before
    theirs, so a still-running flow finishes against its own test's engine and
    settings instead of leaking into the next.
    """
    from pypsa_app.backend.services.runs import dispatch as run_dispatch
    from pypsa_app.backend.tasks import dispatch
    from pypsa_app.backend.tasks.serving import LocalPrefect

    if request.node.get_closest_marker("prefect_serve"):
        request.getfixturevalue("_prefect_harness")
        yield
        return

    # A lifespan run in an unrelated test must not start the real serve loop,
    # since the daemon thread and its env edits are process-wide and would
    # outlive the test. A `prefect_serve` test skips this patch and drives its
    # own `LocalPrefect` instance for real.
    monkeypatch.setattr(LocalPrefect, "start", lambda self: None)

    if not request.node.get_closest_marker("prefect"):

        async def _unmarked_submit(*_args, **_kwargs):
            msg = "this test submits a Prefect flow - mark it with @pytest.mark.prefect"
            raise RuntimeError(msg)

        monkeypatch.setattr(dispatch, "arun_deployment", _unmarked_submit)
        monkeypatch.setattr(run_dispatch, "arun_deployment", _unmarked_submit)
        yield
        return

    request.getfixturevalue("_prefect_harness")

    from concurrent.futures import ThreadPoolExecutor

    from prefect.client.orchestration import get_client
    from prefect.flow_engine import run_flow

    from pypsa_app.backend.tasks import serving

    flows_by_path = {
        f"{fl.name}/{serving.DEPLOYMENT_NAME}": fl for fl in serving.SERVED_FLOWS
    } | {
        f"{fl.name}/{serving.RUN_DEPLOYMENT_NAME}": fl
        for fl in serving.RUN_SERVED_FLOWS
    }
    pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="test-flow")

    by_key: dict[str, object] = {}

    async def _submit_in_thread(
        name, parameters=None, tags=None, idempotency_key=None, **_
    ):
        flow = flows_by_path[str(name)]
        async with get_client() as client:
            if idempotency_key in by_key:
                # Prefect hands back the first submission's run, in its current state.
                return await client.read_flow_run(by_key[idempotency_key])
            flow_run = await client.create_flow_run(
                flow, parameters=parameters, tags=tags
            )
        if idempotency_key is not None:
            by_key[idempotency_key] = flow_run.id
        # The flow engine must see the harness's settings context, which
        # plain threads do not inherit.
        ctx = contextvars.copy_context()
        pool.submit(ctx.run, run_flow, flow, flow_run=flow_run, parameters=parameters)
        return flow_run

    monkeypatch.setattr(dispatch, "arun_deployment", _submit_in_thread)
    # run_dispatch.dispatch_run submits runs the same way, through its own
    # module-level import of the same Prefect function.
    monkeypatch.setattr(run_dispatch, "arun_deployment", _submit_in_thread)
    yield
    pool.shutdown(wait=True)


@pytest.fixture
def app_factory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Factory: build a FastAPI test app with isolated sqlite DB and admin user."""

    def _make(
        *routers: tuple[APIRouter, str],
        knowledge_root: Path | None = None,
        **settings_overrides: object,
    ) -> FastAPI:
        # Mirror local mode's derived layout ({data_dir}/pypsa-app.db) so a
        # flow subprocess handed only DATA_DIR resolves the same database.
        # The bundled knowledge tree is a module constant, not a setting.
        if knowledge_root is not None:
            monkeypatch.setattr(settings_module, "KNOWLEDGE_ROOT", knowledge_root)
        url = f"sqlite:///{tmp_path}/pypsa-app.db"
        # Local mode derives the URL from data_dir and rejects an explicit one.
        # Server mode demands postgres, redis and a coherent agent wiring that
        # these sqlite harness apps never have, and local-mode apps with a
        # server-only field set would be rejected; both keep the legacy patches.
        mode = settings_overrides.get("mode", settings_module.current().mode)
        patched = set(settings_overrides) | settings_module.current().model_fields_set
        if mode == "server" or settings_module.SERVER_ONLY_FIELDS & patched:
            monkeypatch.setattr(settings_module.settings, "data_dir", str(tmp_path))
            monkeypatch.setattr(settings_module.settings, "database_url", url)
            for name, value in settings_overrides.items():
                monkeypatch.setattr(settings_module.settings, name, value)
        else:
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
        # Empty by default: a test that needs a backend registers it on this
        # same instance (app.state.backend_registry), mirroring create_app.
        app.state.backend_registry = BackendRegistry()
        app.state.turn_log = MemoryTurnLog()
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

    Imports `runner.percall.vm` lazily so collecting this fixture never requires
    the `microvm` extra outside a `kvm`-marked test actually requesting it.
    `loop_scope="session"` keeps it on the same event loop as the tests in
    `tests/runner/test_percall_vm_executor.py` (which pins the same scope via its
    own `pytestmark`); pytest-asyncio's default function-scoped loop would
    otherwise tear down between tests while this session-scoped fixture (and
    the VMs/locks it holds) is still alive.
    """
    from runner.percall.admission import VmAdmission
    from runner.percall.vm import MicroVMRuntime

    pixi_cache_dir = tmp_path_factory.mktemp("pixi-cache")
    vm = VmSettings(
        tool_cpus=1,
        tool_memory_mib=1024,
        image=guest_image,
        pixi_cache_dir=str(pixi_cache_dir),
        dryrun_cpus=1,
        dryrun_memory_mib=1024,
    )
    runtime = MicroVMRuntime(vm, VmAdmission(4, 2, 1.0))
    await runtime.start()
    yield runtime
    await runtime.stop()

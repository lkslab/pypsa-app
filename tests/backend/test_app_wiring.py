"""What create_app actually assembles, for each shape of deployment.

Until create_app existed no test could import the app at all, so the router
set and the middleware order were only ever exercised in production. These
build the real thing.
"""

import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend import boot, jobs_nudge, liveness
from pypsa_app.backend import cache as cache_module
from pypsa_app.backend.api.no_store import NO_STORE
from pypsa_app.backend.database import new_session
from pypsa_app.backend.jobs_nudge import MemoryJobNudge
from pypsa_app.backend.main import create_app
from pypsa_app.backend.migrations import run_migrations
from pypsa_app.backend.models import Instance, User, UserRole, UserStatus
from pypsa_app.backend.settings import API_V1_PREFIX, Settings
from pypsa_app.worker.loop import Worker
from tests.support.agent_llm import forbid_http, seed_agent_models
from tests.support.app import (
    POSTGRES_URL,
    REDIS_URL,
    VERSION_PATH,
    build,
    build_authenticated,
    paths,
)
from tests.support.fakes.fakellm_endpoint import FakeEndpoint
from tests.support.settings import BUCKET_ENV, settings_override
from tests.support.waiting import wait_for
from tests.support.worker import IdleWorker


@pytest.fixture(autouse=True)
def _no_network(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No test here reaches a provider, any `httpx.Client` raises, except the
    tests that ask for the in-process `fakellm_endpoint`."""
    if "fakellm_endpoint" not in request.fixturenames:
        forbid_http(monkeypatch)


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    """The lifespan tests run local mode, which has no postgres leg; the server
    ones switch mode in their body over the same sqlite database."""
    return {"mode": "local"}


def test_main_has_no_module_level_app() -> None:
    """Importing main builds nothing; uvicorn runs the factory instead."""
    with pytest.raises(ImportError):
        from pypsa_app.backend.main import app

    app = create_app()

    assert isinstance(app, FastAPI)
    networks = f"{API_V1_PREFIX}/projects/{{project_id}}/networks"
    assert {f"{networks}/upload", f"{networks}/upload-url"} <= paths(app)
    assert f"{API_V1_PREFIX}/networks/" not in paths(app)


def test_anonymous_deployment_omits_the_auth_only_routers() -> None:
    app = build()

    assert not any(p.startswith(f"{API_V1_PREFIX}/auth") for p in paths(app))


def test_app_boots_without_oauth_settings() -> None:
    """Default settings carry no OAuth fields, and assembling still works."""
    settings = Settings()

    assert not hasattr(settings, "auth_github_client_id")
    assert not hasattr(settings, "auth_password_enabled")
    assert settings.auth_enabled is False
    assert isinstance(build(), FastAPI)


def test_oauth_login_route_is_gone() -> None:
    """The removed provider login route now 404s."""
    app = build()

    # No context manager, so lifespan (and the database) is never touched.
    response = TestClient(app).get(f"{API_V1_PREFIX}/auth/login/github")

    assert response.status_code == 404


def test_api_responses_are_not_cacheable() -> None:
    # Cloudflare caches a .csv URL by extension and would replay it to anyone.
    client = TestClient(build())

    api = client.get(f"{API_V1_PREFIX}/nope/data.csv")
    spa = client.get("/assets/missing.csv")

    assert api.status_code == 404
    assert api.headers["cache-control"] == NO_STORE
    assert "no-store" not in spa.headers.get("cache-control", "")


def test_oidc_router_is_absent_when_oidc_unconfigured() -> None:
    """auth_enabled alone is not enough, oidc also needs issuer/client/secret."""
    app = build_authenticated()

    assert not any(p.startswith(f"{API_V1_PREFIX}/auth/oidc") for p in paths(app))


def test_oidc_router_is_present_once_oidc_is_configured() -> None:
    app = build_authenticated(
        oidc_issuer_url="https://idp.example.com",
        oidc_client_id="client",
        oidc_client_secret="secret",
    )

    assert any(p.startswith(f"{API_V1_PREFIX}/auth/oidc") for p in paths(app))


def test_runs_are_absent_without_a_configured_backend() -> None:
    # A backend is a server-mode concept; server with none mounts no runs.
    assert not any(
        p.startswith(f"{API_V1_PREFIX}/runs") for p in paths(build_authenticated())
    )


def test_store_routes_are_absent_in_local_mode() -> None:
    assert not any(
        p.startswith(f"{API_V1_PREFIX}/store") for p in paths(build(mode="local"))
    )


def test_store_routes_appear_with_bucket_settings() -> None:
    app = build_authenticated(
        store_bucket_endpoint="http://garage:3900",
        store_bucket_name="store",
        store_bucket_access_key_id="k",
        store_bucket_secret_access_key="s",
    )

    assert f"{API_V1_PREFIX}/store/pointers/{{name}}" in paths(app)


def test_runs_appear_once_a_backend_is_configured(tmp_path: Path) -> None:
    # Configured backends are a server-mode concept.
    backends_path = tmp_path / "backends.yaml"
    backends_path.write_text(
        "backends:\n"
        "  - name: cluster\n"
        "    type: slurm-ssh\n"
        "    host: cluster.invalid\n"
        "    user: runner\n"
        "    key_path: /keys/id_ed25519\n"
        "    known_hosts: /keys/known_hosts\n"
        "    remote_root: /scratch/pypsa-app\n"
    )
    app = build_authenticated(backends_file=str(backends_path))

    assert any(p.startswith(f"{API_V1_PREFIX}/runs") for p in paths(app))


def test_every_deployment_serves_health_and_the_api_root() -> None:
    shapes = (build(), build_authenticated())
    for app in shapes:
        assert "/health" in paths(app)
        assert "/" in paths(app)


def test_local_health_reports_memory_cache() -> None:
    """Local health never dials Redis; the cache is in-memory by definition."""
    # No `with`, so the lifespan (and its migrations) never runs.
    body = TestClient(build()).get("/health").json()

    assert body["mode"] == "local"
    assert body["checks"]["cache"] == {"status": "healthy", "detail": "memory"}


def test_server_health_reports_server_mode_and_redis() -> None:
    body = TestClient(build_authenticated()).get("/health").json()

    assert body["mode"] == "server"
    assert body["checks"]["cache"]["detail"] == "redis"


AGENT_LLM_PATH = f"{API_V1_PREFIX}/settings/agent-llm"


def _migrate(tmp_path: Path, mode: str = "local", **overrides: object) -> None:
    """Point the installed settings at a fresh sqlite file and migrate it.

    The version route reads the module-global settings and session.
    """
    if mode == "server":
        overrides["database_url"] = f"sqlite:///{tmp_path}/test.db"
    settings_override(mode=mode, data_dir=str(tmp_path), **overrides)
    run_migrations()


def test_version_reports_local_mode_without_auth(
    tmp_path: Path,
) -> None:
    _migrate(tmp_path)

    body = TestClient(build()).get(VERSION_PATH).json()

    assert body["mode"] == "local"
    assert body["auth_enabled"] is False
    assert "exec_enabled" not in body


def test_version_reports_runs_enabled_in_local_mode(
    tmp_path: Path,
) -> None:
    """A plain local install always carries runs, no extra gates it."""
    _migrate(tmp_path)

    body = TestClient(build()).get(VERSION_PATH).json()

    assert body["runs_enabled"] is True


def test_version_reports_server_mode_with_auth(
    tmp_path: Path,
) -> None:
    _migrate(tmp_path, mode="server")

    body = TestClient(build_authenticated()).get(VERSION_PATH).json()

    assert body["mode"] == "server"
    assert body["auth_enabled"] is True


def test_version_agent_flags_flip_after_a_settings_put(
    fakellm_endpoint: FakeEndpoint, tmp_path: Path
) -> None:
    """Local capability is per-request, so a saved LLM config takes immediately."""
    _migrate(tmp_path)
    fakellm_endpoint.models = [{"id": "gpt-4o"}]
    # The PUT below needs SYSTEM_MANAGE, resolved from the auth-disabled
    # synthetic admin normally provisioned by ensure_system_user, which this
    # build() never runs (no lifespan) and which would need the real
    # data_dir anyway, so seed the admin row directly instead.
    with new_session() as db:
        db.add(User(username="system", role=UserRole.ADMIN, status=UserStatus.ACTIVE))
        db.commit()
    client = TestClient(build())

    before = client.get(VERSION_PATH).json()
    assert before["agent"] == "unconfigured"
    assert before["agent_models"] == []

    put_res = client.put(
        AGENT_LLM_PATH, json={"api_key": "sk-test", "base_url": fakellm_endpoint.url}
    )
    assert put_res.status_code == 200, put_res.text

    after = client.get(VERSION_PATH).json()
    assert after["agent"] == "ready"
    assert after["agent_models"] == ["gpt-4o"]


def test_version_reports_agent_state_in_server_mode(
    tmp_path: Path,
) -> None:
    """No enabled model is unconfigured, an enabled row makes it ready."""
    _migrate(tmp_path, mode="server")
    client = TestClient(build_authenticated())

    assert client.get(VERSION_PATH).json()["agent"] == "unconfigured"

    with new_session() as db:
        seed_agent_models(db, "gpt-4o")
    assert client.get(VERSION_PATH).json()["agent"] == "ready"


def test_version_lists_enabled_models_default_first_without_the_endpoint(
    tmp_path: Path,
) -> None:
    """`agent_models` mirrors `allowed_models` from curated rows alone, so an
    unreachable endpoint cannot empty the allowlist."""
    _migrate(tmp_path, mode="server", agent_llm_api_key="sk-test")
    with new_session() as db:
        seed_agent_models(db, "a", "b", "c", default="b")

    body = TestClient(build_authenticated()).get(VERSION_PATH).json()

    assert body["agent"] == "ready"
    assert body["agent_models"] == ["b", "a", "c"]


REGISTER_PATH = f"{API_V1_PREFIX}/projects/register"
BROWSE_PATH = f"{API_V1_PREFIX}/projects/browse"
OPEN_FILE_PATH = f"{API_V1_PREFIX}/projects/open-file"


def test_local_mode_mounts_the_registration_routes() -> None:
    """Registration adopts what is on this machine, so it is local-only."""
    assert {REGISTER_PATH, BROWSE_PATH, OPEN_FILE_PATH} <= paths(build())


def test_server_mode_omits_the_registration_routes() -> None:
    server_paths = paths(build_authenticated())

    assert REGISTER_PATH not in server_paths
    assert BROWSE_PATH not in server_paths
    assert OPEN_FILE_PATH not in server_paths


@pytest.mark.parametrize("app_builder", [build, build_authenticated])
def test_networks_are_read_by_project_and_path_only(app_builder) -> None:
    """The UUID-keyed network routes and the admin network list are gone."""
    mounted = paths(app_builder())

    networks = f"{API_V1_PREFIX}/projects/{{project_id}}/networks"
    assert {f"{networks}/detail", f"{networks}/map", f"{networks}/export"} <= mounted
    assert not any(p.startswith(f"{API_V1_PREFIX}/admin/networks") for p in mounted)
    assert not any(p.startswith(f"{API_V1_PREFIX}/networks") for p in mounted)
    assert not any(p.endswith("/promote") for p in mounted)


def test_local_mode_omits_the_admin_router() -> None:
    """Local mode has one user, the synthetic admin, so there is no one to admin."""
    assert not any(p.startswith(f"{API_V1_PREFIX}/admin") for p in paths(build()))


def test_server_mode_mounts_the_admin_router() -> None:
    assert any(
        p.startswith(f"{API_V1_PREFIX}/admin") for p in paths(build_authenticated())
    )


def test_browse_is_mounted_before_the_project_id_route() -> None:
    """/browse must be registered before /{project_id}, which would otherwise
    swallow it as a bad UUID.
    """
    ordered = list(build().openapi()["paths"])

    assert ordered.index(BROWSE_PATH) < ordered.index(
        f"{API_V1_PREFIX}/projects/{{project_id}}"
    )


FEEDBACK_MESSAGE_PATH = (
    f"{API_V1_PREFIX}/agent/sessions/{{session_id}}/messages/{{message_id}}/feedback"
)


def test_local_mode_omits_the_feedback_routes() -> None:
    """Feedback is server-mode only, local mode stores nothing."""
    local_paths = paths(build())

    assert f"{API_V1_PREFIX}/feedback" not in local_paths
    assert FEEDBACK_MESSAGE_PATH not in local_paths


def test_server_mode_mounts_the_feedback_routes() -> None:
    server_paths = paths(build_authenticated())

    assert f"{API_V1_PREFIX}/feedback" in server_paths
    assert FEEDBACK_MESSAGE_PATH in server_paths
    assert f"{API_V1_PREFIX}/admin/feedback" in server_paths


def test_create_app_installs_the_settings_it_was_given() -> None:
    given = Settings()

    create_app(given)

    assert settings_module.current() is given


def test_version_in_local_mode_reports_both_sharing_flags_false(
    tmp_path: Path,
) -> None:
    _migrate(tmp_path)

    body = TestClient(build()).get(VERSION_PATH).json()

    assert body["sharing"] == {"instance_visible": False, "member_lookup": False}


def test_local_lifespan_runs_the_worker_loop_and_stops_it(engine_db) -> None:
    """The worker loop serves under the lifespan, `/health` reads it, stop ends it."""
    app = create_app()

    with TestClient(app) as client:
        task = app.state.worker_task
        assert task is not None
        assert not task.done()
        assert app.state.worker.capped == settings_module.settings.worker_kind_set
        assert app.state.worker.kinds == {
            "run",
            "clone",
            "settle",
            "reconcile",
            "turn",
            "delivery",
            "fill",
            "publish",
            "proposal",
        }
        checks = client.get("/health").json()["checks"]
        assert checks["worker"]["status"] == "healthy"
        assert checks["reconcile"]["status"] == "healthy"
        assert "prefect" not in checks

    assert task.done()
    assert task.exception() is None


def test_lifespan_seeds_the_catalogue_from_an_env_connection(
    engine_db,
    fake_session_store,
    fakellm_endpoint: FakeEndpoint,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An env-only connection is ready after boot, no admin visit to the models page."""
    monkeypatch.setattr(boot, "check_server_infrastructure", lambda _settings: None)
    cache_module.service.install(SimpleNamespace(ping=lambda: True))
    fakellm_endpoint.models = [{"id": "gpt-4o"}]
    settings_override(
        mode="server",
        agent_llm_api_key="sk-test",
        agent_llm_base_url=fakellm_endpoint.url,
        ratelimit_enabled=False,
    )

    with TestClient(create_app(worker_factory=IdleWorker)) as client:
        body = client.get(VERSION_PATH).json()

    assert body["agent"] == "ready"
    assert body["agent_models"] == ["gpt-4o"]
    assert fakellm_endpoint.calls["n"] == 1


def test_local_lifespan_installs_a_memory_nudge_and_hands_it_to_the_worker(
    engine_db,
) -> None:
    app = create_app()

    with TestClient(app):
        nudge = app.state.job_nudge
        assert isinstance(nudge, MemoryJobNudge)
        assert jobs_nudge.current() is nudge
        assert app.state.worker._nudge is nudge


def test_server_mode_api_import_leaves_agent_and_worker_loop_unloaded(
    tmp_path: Path,
) -> None:
    """A server api never runs the worker, so it never loads the agent or the loop.

    In a subprocess, since this test process imports the worker loop itself.
    """
    probe = (
        "import sys, pypsa_app.backend.main; "
        "loaded = [m for m in ('pypsa_app.backend.agent', 'pypsa_app.worker.loop') "
        "if m in sys.modules]; "
        "assert not loaded, loaded"
    )
    env = os.environ | {
        "MODE": "server",
        **BUCKET_ENV,
        "DATABASE_URL": POSTGRES_URL,
        "REDIS_URL": REDIS_URL,
    }

    result = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr


def test_local_lifespan_registers_the_worker_kinds(engine_db) -> None:
    """The in-process worker claims as this instance, so its row must carry the kinds or
    the sweep reads no live run worker.
    """
    app = create_app()

    with TestClient(app):
        with new_session() as db:
            row = db.get(Instance, liveness.current_instance_id())
            assert row is not None
            kinds = sorted(app.state.worker.capped)
            assert row.kinds == "," + "".join(f"{k}," for k in kinds)
            for kind in ("run", "task", "turn"):
                assert liveness.live_worker_exists(db, kind)
            assert kinds == ["run", "task", "turn"]


def test_local_lifespan_builds_a_fresh_worker_per_entry(engine_db) -> None:
    app = create_app(worker_factory=IdleWorker)

    with TestClient(app):
        first = app.state.worker
    with TestClient(app):
        second = app.state.worker
        assert second is not first
        assert not second._stopping.is_set()


def test_a_crashed_worker_loop_is_logged_and_unhealthy(
    engine_db, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class _CrashingWorker(Worker):
        async def run(self) -> None:
            msg = "loop broke"
            raise RuntimeError(msg)

    app = create_app(worker_factory=_CrashingWorker)

    with (
        caplog.at_level(logging.ERROR, logger=boot.__name__),
        TestClient(app) as client,
    ):
        wait_for(
            lambda: True if app.state.worker_task.done() else None,
            timeout=10,
            interval=0.01,
            message="the crashing worker never ended",
        )
        check = client.get("/health").json()["checks"]["worker"]

    assert check["status"] == "unhealthy"
    assert "loop broke" in check["detail"]
    record = next(r for r in caplog.records if r.name == boot.__name__)
    assert record.exc_info is not None
    assert "loop broke" in str(record.exc_info[1])


def test_the_agent_api_carries_only_the_session_and_topic_routes() -> None:
    spec = json.loads((Path(__file__).parents[2] / "openapi.json").read_text())

    agent_paths = [p for p in spec["paths"] if p.startswith(f"{API_V1_PREFIX}/agent/")]

    assert agent_paths
    allowed = (f"{API_V1_PREFIX}/agent/sessions", f"{API_V1_PREFIX}/agent/topics")
    assert all(p.startswith(allowed) for p in agent_paths)


def test_the_map_values_route_references_step_and_target_components() -> None:
    spec = json.loads((Path(__file__).parents[2] / "openapi.json").read_text())

    assert {"Step", "MapTarget"} <= set(spec["components"]["schemas"])
    params = spec["paths"][
        f"{API_V1_PREFIX}/projects/{{project_id}}/networks/map/values"
    ]["get"]["parameters"]
    by_name = {p["name"]: p["schema"] for p in params}
    assert by_name["target"] == {"$ref": "#/components/schemas/MapTarget"}
    assert {"$ref": "#/components/schemas/Step"} in by_name["step"]["anyOf"]


def test_server_settings_take_runs_enabled_from_the_validator(
    engine_db,
) -> None:
    """The validator decides runs_enabled, no attribute repatch."""
    settings_override(mode="server", exec_runtime="unsafe-process")
    assert settings_module.settings.runs_enabled is True


def test_lifespan_checks_server_infrastructure_before_preparing_the_database(
    engine_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings_override(mode="server", ratelimit_enabled=False)

    def _prepare() -> None:
        pytest.fail("the database was prepared before the infrastructure check")

    monkeypatch.setattr(boot, "_prepare_database", _prepare)

    with (
        pytest.raises(RuntimeError, match="postgresql"),
        TestClient(create_app(worker_factory=IdleWorker)),
    ):
        pass


def test_the_lifespan_builds_its_worker_through_the_app_worker_factory(
    engine_db,
) -> None:
    built: list[dict[str, object]] = []

    def factory(**kwargs: object) -> IdleWorker:
        built.append(kwargs)
        return IdleWorker(**kwargs)

    app = create_app(worker_factory=factory)

    assert app.state.worker_factory is factory
    with TestClient(app):
        assert isinstance(app.state.worker, IdleWorker)
    assert len(built) == 1

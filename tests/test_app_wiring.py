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
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend import boot, jobs_nudge, liveness
from pypsa_app.backend.auth.authenticate import _auth_disabled_user_id
from pypsa_app.backend.database import new_session
from pypsa_app.backend.jobs_nudge import MemoryJobNudge
from pypsa_app.backend.main import create_app
from pypsa_app.backend.migrations import run_migrations
from pypsa_app.backend.models import Instance, User, UserRole, UserStatus
from pypsa_app.backend.services.agent import llm
from pypsa_app.backend.settings import API_V1_PREFIX, Settings
from pypsa_app.worker.loop import Worker
from tests.helpers.agent_llm import seed_agent_models, stub_models_fetch
from tests.helpers.settings import settings_override


@pytest.fixture(autouse=True)
def _isolate_discovery(monkeypatch: pytest.MonkeyPatch):
    """Empty the discovery cache each side of a test and default the fetch to
    fail, so no test reaches a real provider or leaks cache state."""
    llm._discovery_cache.clear()
    stub_models_fetch(monkeypatch)
    yield
    llm._discovery_cache.clear()


# Server mode wants postgres plus redis. Nothing connects: create_app only
# assembles, the DB and cache are touched in lifespan.
POSTGRES_URL = "postgresql+psycopg2://u:p@localhost:5432/db"
REDIS_URL = "redis://localhost:6379/0"


def build(**overrides: object) -> FastAPI:
    """An app from the installed settings, rebuilt through the helper only when
    overridden: legacy attribute patches (server-only fields in local mode)
    would not survive a revalidation."""
    return create_app(settings_override(**overrides) if overrides else None)


def build_authenticated(**overrides: object) -> FastAPI:
    # Limiter off, or every request over the app would count against Redis.
    return build(
        mode="server",
        database_url=POSTGRES_URL,
        redis_url=REDIS_URL,
        ratelimit_enabled=False,
        **overrides,
    )


def paths(app: FastAPI) -> set[str]:
    return set(app.openapi()["paths"])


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


VERSION_PATH = f"{API_V1_PREFIX}/version/"
AGENT_LLM_PATH = f"{API_V1_PREFIX}/settings/agent-llm"


def _migrate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Point the global settings at a fresh sqlite file and migrate it.

    The version route reads the module-global settings and session, so tests
    that hit it must prepare that database rather than the app's own settings.
    """
    url = f"sqlite:///{tmp_path}/test.db"
    monkeypatch.setattr(settings_module.settings, "database_url", url)
    run_migrations()


def test_version_reports_local_mode_without_auth(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(settings_module.settings, "mode", "local")
    _migrate(monkeypatch, tmp_path)

    body = TestClient(build()).get(VERSION_PATH).json()

    assert body["mode"] == "local"
    assert body["auth_enabled"] is False


def test_version_reports_runs_enabled_in_local_mode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A plain local install always carries runs, no extra gates it."""
    monkeypatch.setattr(settings_module.settings, "mode", "local")
    _migrate(monkeypatch, tmp_path)

    body = TestClient(build()).get(VERSION_PATH).json()

    assert body["runs_enabled"] is True


def test_version_reports_server_mode_with_auth(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(settings_module.settings, "mode", "server")
    _migrate(monkeypatch, tmp_path)

    body = TestClient(build_authenticated()).get(VERSION_PATH).json()

    assert body["mode"] == "server"
    assert body["auth_enabled"] is True


def test_version_agent_flags_flip_after_a_settings_put(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Local capability is per-request, so a saved LLM config takes immediately."""
    monkeypatch.setattr(settings_module.settings, "mode", "local")
    _migrate(monkeypatch, tmp_path)
    stub_models_fetch(monkeypatch, {"data": [{"id": "gpt-4o"}]})
    # The PUT below needs SYSTEM_MANAGE, resolved from the auth-disabled
    # synthetic admin normally provisioned by ensure_system_user, which this
    # build() never runs (no lifespan) and which would need the real
    # data_dir anyway, so seed the admin row directly instead.
    _auth_disabled_user_id.cache_clear()
    with new_session() as db:
        db.add(User(username="system", role=UserRole.ADMIN, status=UserStatus.ACTIVE))
        db.commit()
    client = TestClient(build())

    before = client.get(VERSION_PATH).json()
    assert before["agent"] == "unconfigured"
    assert before["agent_models"] == []

    put_res = client.put(AGENT_LLM_PATH, json={"api_key": "sk-test", "base_url": None})
    assert put_res.status_code == 200, put_res.text

    after = client.get(VERSION_PATH).json()
    assert after["agent"] == "ready"
    assert after["agent_models"] == ["gpt-4o"]


def test_version_reports_agent_state_in_server_mode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """No usable model is unconfigured, a saved key makes it ready."""
    monkeypatch.setattr(settings_module.settings, "mode", "server")
    _migrate(monkeypatch, tmp_path)
    stub_models_fetch(monkeypatch, {"data": [{"id": "gpt-4o"}]})

    # The version route reads the module-global settings, so the state is
    # driven by patching those rather than the app's own Settings.
    client = TestClient(build_authenticated())

    assert client.get(VERSION_PATH).json()["agent"] == "unconfigured"

    monkeypatch.setattr(settings_module.settings, "agent_llm_api_key", "sk-test")
    assert client.get(VERSION_PATH).json()["agent"] == "ready"


def test_version_lists_enabled_models_default_first_and_keeps_unlisted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`agent_models` mirrors `allowed_models`, default first, rest sorted,
    and a later fetch that stops listing an enabled model keeps it: the
    curated table is the allowlist, not the endpoint's `/models`."""
    monkeypatch.setattr(settings_module.settings, "mode", "local")
    _migrate(monkeypatch, tmp_path)
    monkeypatch.setattr(settings_module.settings, "agent_llm_api_key", "sk-test")
    stub_models_fetch(monkeypatch, {"data": [{"id": "a"}, {"id": "b"}]})
    with new_session() as db:
        seed_agent_models(db, "a", "b", default="b")
    client = TestClient(build())

    assert client.get(VERSION_PATH).json()["agent_models"] == ["b", "a"]

    # The endpoint stops listing "a", which stays allowed.
    stub_models_fetch(monkeypatch, {"data": [{"id": "b"}]})
    llm._discovery_cache.clear()

    assert client.get(VERSION_PATH).json()["agent_models"] == ["b", "a"]


def test_version_keeps_every_enabled_model_when_the_fetch_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A failed `/models` fetch must not empty the allowlist a turn already
    trusts, every curated row stays allowed and the assistant stays ready."""
    monkeypatch.setattr(settings_module.settings, "mode", "local")
    _migrate(monkeypatch, tmp_path)
    monkeypatch.setattr(settings_module.settings, "agent_llm_api_key", "sk-test")
    with new_session() as db:
        seed_agent_models(db, "a", "b")

    # No stub call, the file's autouse fixture defaults the fetch to fail.
    body = TestClient(build()).get(VERSION_PATH).json()

    assert body["agent"] == "ready"
    assert set(body["agent_models"]) == {"a", "b"}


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
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(settings_module.settings, "mode", "local")
    _migrate(monkeypatch, tmp_path)

    body = TestClient(build()).get(VERSION_PATH).json()

    assert body["sharing"] == {"instance_visible": False, "member_lookup": False}


def test_local_lifespan_runs_the_real_worker_loop_and_stops_it(
    app_factory, real_worker: None
) -> None:
    """The real loop serves under the lifespan, `/health` reads it, stop ends it."""
    app_factory()  # isolated sqlite db, migrated, settings patched onto tmp_path
    app = create_app()

    with TestClient(app) as client:
        task = app.state.worker_task
        assert task is not None
        assert not task.done()
        assert app.state.worker.kinds == settings_module.settings.worker_kind_set
        checks = client.get("/health").json()["checks"]
        assert checks["worker"]["status"] == "healthy"
        assert checks["reconcile"]["status"] == "healthy"
        assert "prefect" not in checks

    assert task.done()
    assert task.exception() is None


def test_local_lifespan_installs_a_memory_nudge_and_hands_it_to_the_worker(
    app_factory, real_worker: None
) -> None:
    app_factory()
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


def test_local_lifespan_registers_the_worker_kinds(
    app_factory, real_worker: None
) -> None:
    """The in-process worker claims as this instance, so its row must carry the kinds or
    the sweep reads no live run worker.
    """
    app_factory()
    app = create_app()

    with TestClient(app):
        with new_session() as db:
            row = db.get(Instance, liveness.current_instance_id())
            assert row is not None
            kinds = sorted(settings_module.settings.worker_kind_set)
            assert row.kinds == "," + "".join(f"{k}," for k in kinds)
            for kind in ("run", "task", "turn", "cell_run"):
                assert liveness.live_worker_exists(db, kind)
            assert kinds == ["cell_run", "run", "task", "turn"]


def test_local_lifespan_builds_a_fresh_worker_per_entry(app_factory) -> None:
    app_factory()
    app = create_app()

    with TestClient(app):
        first = app.state.worker
    with TestClient(app):
        second = app.state.worker
        assert second is not first
        assert not second._stopping.is_set()


def test_a_crashed_worker_loop_is_logged_and_unhealthy(
    app_factory, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class _CrashingWorker(Worker):
        async def run(self) -> None:
            msg = "loop broke"
            raise RuntimeError(msg)

    monkeypatch.setattr("pypsa_app.worker.loop.Worker", _CrashingWorker)
    app_factory()
    app = create_app()

    with (
        caplog.at_level(logging.ERROR, logger=boot.__name__),
        TestClient(app) as client,
    ):
        while not app.state.worker_task.done():
            time.sleep(0.01)
        check = client.get("/health").json()["checks"]["worker"]

    assert check["status"] == "unhealthy"
    assert "loop broke" in check["detail"]
    record = next(r for r in caplog.records if r.name == boot.__name__)
    assert record.exc_info is not None
    assert "loop broke" in str(record.exc_info[1])


def test_the_agent_api_carries_only_the_session_routes() -> None:
    spec = json.loads((Path(__file__).parents[1] / "openapi.json").read_text())

    agent_paths = [p for p in spec["paths"] if p.startswith(f"{API_V1_PREFIX}/agent/")]

    assert agent_paths
    assert all(p.startswith(f"{API_V1_PREFIX}/agent/sessions") for p in agent_paths)

"""Tests for per-route rate limiting."""

import re
import uuid
from types import SimpleNamespace

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient
from limits.aio.storage import MemoryStorage
from limits.errors import StorageError

import pypsa_app.backend.auth.authenticate as authenticate_module
import pypsa_app.backend.settings as settings_module
from pypsa_app.backend import boot
from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.routes.statistics import router as statistics_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.main import create_app
from pypsa_app.backend.migrations import run_migrations
from pypsa_app.backend.ratelimit import (
    build_rate_limiter,
    get_client_ip,
    rate_limit_default,
    rate_limit_expensive,
    rate_limit_key,
    rate_limit_login,
)
from pypsa_app.backend.settings import API_V1_PREFIX, Settings
from tests.helpers.settings import repatch_runs_enabled
from tests.helpers.users import add_project, add_user, credential_headers

_SERVER_ENV = {
    "MODE": "server",
    "REDIS_URL": "redis://localhost:6379/0",
    "DATABASE_URL": "postgresql://x/y",
    "AUTH_ENABLED": "true",
}


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        (_SERVER_ENV, True),
        ({**_SERVER_ENV, "RATELIMIT_ENABLED": "false"}, False),
    ],
    ids=["default-on", "override"],
)
def test_ratelimit_enabled(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str], *, expected: bool
) -> None:
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    assert Settings().ratelimit_enabled is expected


def _fake_request(
    *,
    client_host: str | None = "127.0.0.1",
    cf_ip: str | None = None,
    user: object | None = None,
) -> Request:
    """Build a minimal Request stand-in for get_client_ip / rate_limit_key."""
    headers = {"cf-connecting-ip": cf_ip} if cf_ip else {}
    state = SimpleNamespace(user=user)
    client = SimpleNamespace(host=client_host) if client_host else None
    # Cast to Request for the typechecker; the functions only touch the
    # attributes set here.
    return SimpleNamespace(headers=headers, state=state, client=client)  # type: ignore[return-value]


@pytest.mark.parametrize(
    ("trust_cf", "cf_ip", "client_host", "expected"),
    [
        (True, "1.2.3.4", "10.0.0.1", "1.2.3.4"),
        (True, None, "10.0.0.1", "10.0.0.1"),
        (False, "1.2.3.4", "10.0.0.1", "10.0.0.1"),
        (False, None, None, "unknown"),
    ],
    ids=["cf-trusted", "cf-trusted-missing", "cf-untrusted", "no-client"],
)
def test_get_client_ip(
    monkeypatch: pytest.MonkeyPatch,
    cf_ip: str | None,
    client_host: str | None,
    expected: str,
    *,
    trust_cf: bool,
) -> None:
    monkeypatch.setattr(settings_module.settings, "trust_cloudflare_ip", trust_cf)
    req = _fake_request(client_host=client_host, cf_ip=cf_ip)
    assert get_client_ip(req) == expected


_ALICE = SimpleNamespace(id="user-uuid", username="alice")


@pytest.mark.parametrize(
    ("user", "cf_ip", "client_host", "trust_cf", "expected"),
    [
        (_ALICE, None, "10.0.0.1", False, "user:user-uuid"),
        (None, None, "10.0.0.9", False, "ip:10.0.0.9"),
    ],
    ids=["user", "anon"],
)
def test_rate_limit_key(
    monkeypatch: pytest.MonkeyPatch,
    user: object | None,
    cf_ip: str | None,
    client_host: str | None,
    expected: str,
    *,
    trust_cf: bool,
) -> None:
    monkeypatch.setattr(settings_module.settings, "trust_cloudflare_ip", trust_cf)
    req = _fake_request(user=user, client_host=client_host, cf_ip=cf_ip)
    assert rate_limit_key(req, user) == expected


# --- limits-based dependency functions over the HTTP boundary ---


_DETAIL_RE = re.compile(r"Too many requests\. Try again in \d+ seconds\.")


def _limits_settings(**overrides: object) -> Settings:
    return Settings(
        mode="server",
        database_url="postgresql://x/y",
        redis_url="redis://localhost:6379/0",
        auth_enabled=True,
        **overrides,  # type: ignore[arg-type]
    )


class _Identity:
    """Mutable holder so a test can switch the requesting user mid-client."""

    def __init__(self) -> None:
        self.user: object | None = None


def _limits_app(
    settings: Settings,
    identity: _Identity,
    storage: MemoryStorage | None = None,
    *,
    limiter: bool = True,
) -> FastAPI:
    """Real dependency functions on test routes, MemoryStorage-backed."""
    app = FastAPI()
    if limiter:
        app.state.rate_limiter = build_rate_limiter(
            settings, storage=storage if storage is not None else MemoryStorage()
        )
    app.dependency_overrides[get_current_user_optional] = lambda: identity.user

    @app.post("/default", dependencies=[Depends(rate_limit_default)])
    async def default_route() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/login", dependencies=[Depends(rate_limit_login)])
    async def login_route() -> dict[str, bool]:
        return {"ok": True}

    @app.post(
        "/both",
        dependencies=[Depends(rate_limit_default), Depends(rate_limit_expensive)],
    )
    async def both_route() -> dict[str, bool]:
        return {"ok": True}

    return app


def test_limits_429_threshold_headers_and_detail() -> None:
    """N requests pass, the N+1th is a 429 with Retry-After and no X-RateLimit-*."""
    app = _limits_app(_limits_settings(ratelimit_default="3/minute"), _Identity())
    with TestClient(app) as client:
        responses = [client.post("/default") for _ in range(4)]
    codes = [r.status_code for r in responses]
    assert codes == [200] * 3 + [429], codes
    last = responses[-1]
    assert _DETAIL_RE.fullmatch(last.json()["detail"])
    assert "retry-after" in {h.lower() for h in last.headers}
    assert not any(h.lower().startswith("x-ratelimit-") for h in last.headers)


def test_limits_per_user_isolation() -> None:
    """Two authenticated users are separate buckets."""
    identity = _Identity()
    identity.user = SimpleNamespace(id="user-a", username="alice")
    app = _limits_app(_limits_settings(ratelimit_default="2/minute"), identity)
    with TestClient(app) as client:
        codes_a = [client.post("/default").status_code for _ in range(3)]
        identity.user = SimpleNamespace(id="user-b", username="bob")
        code_b = client.post("/default").status_code
    assert codes_a == [200, 200, 429], codes_a
    assert code_b == 200


def test_limits_per_ip_isolation_via_trusted_cf_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Trusted CF-Connecting-IP values are separate buckets."""
    monkeypatch.setattr(settings_module.settings, "trust_cloudflare_ip", True)
    app = _limits_app(_limits_settings(ratelimit_default="2/minute"), _Identity())
    with TestClient(app) as client:
        codes_a = [
            client.post(
                "/default", headers={"CF-Connecting-IP": "10.0.0.3"}
            ).status_code
            for _ in range(3)
        ]
        code_b = client.post(
            "/default", headers={"CF-Connecting-IP": "10.0.0.4"}
        ).status_code
    assert codes_a == [200, 200, 429], codes_a
    assert code_b == 200


def test_limits_untrusted_cf_header_shares_the_transport_bucket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With trust off, different CF headers still land in one client-IP bucket."""
    monkeypatch.setattr(settings_module.settings, "trust_cloudflare_ip", False)
    app = _limits_app(_limits_settings(ratelimit_default="2/minute"), _Identity())
    with TestClient(app) as client:
        codes = [
            client.post(
                "/default", headers={"CF-Connecting-IP": f"10.0.0.{i}"}
            ).status_code
            for i in range(3)
        ]
    assert codes == [200, 200, 429], codes


def test_limits_multi_window_string_enforces_the_tighter_window() -> None:
    """With `5/minute;2/hour` the hour window 429s the third request."""
    app = _limits_app(
        _limits_settings(ratelimit_default="5/minute;2/hour"), _Identity()
    )
    with TestClient(app) as client:
        codes = [client.post("/default").status_code for _ in range(3)]
    assert codes == [200, 200, 429], codes


def test_limits_tier_stacking_increments_both_counters() -> None:
    """Default + expensive stacked: expensive 429s first, default still counts."""
    app = _limits_app(
        _limits_settings(ratelimit_default="4/minute", ratelimit_expensive="2/minute"),
        _Identity(),
    )
    with TestClient(app) as client:
        both_codes = [client.post("/both").status_code for _ in range(3)]
        # The three /both requests each hit the default counter (the 429d one
        # included), so only one default request remains of a fresh key's four.
        default_codes = [client.post("/default").status_code for _ in range(2)]
    assert both_codes == [200, 200, 429], both_codes
    assert default_codes == [200, 429], default_codes


def test_limits_storage_error_fails_closed_with_503() -> None:
    class _BrokenStorage(MemoryStorage):
        async def acquire_sliding_window_entry(
            self, *args: object, **kwargs: object
        ) -> bool:
            raise StorageError(RuntimeError("redis down"))

    app = _limits_app(
        _limits_settings(ratelimit_default="5/minute"),
        _Identity(),
        storage=_BrokenStorage(),
    )
    with TestClient(app) as client:
        response = client.post("/default")
    assert response.status_code == 503
    assert response.json()["detail"] == (
        "Rate limiting temporarily unavailable. Please try again."
    )


def test_limits_missing_app_state_disables_the_dependency() -> None:
    """No app.state.rate_limiter: the dependencies no-op and requests pass."""
    app = _limits_app(
        _limits_settings(ratelimit_default="1/minute"), _Identity(), limiter=False
    )
    with TestClient(app) as client:
        codes = [client.post("/default").status_code for _ in range(5)]
    assert codes == [200] * 5, codes


# --- real app assembly (create_app wiring) ------------------------------------


@pytest.fixture
def real_app(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """create_app on an isolated sqlite DB, limiter off so no Redis is built.

    Tests that want enforcement set app.state.rate_limiter themselves. The
    dependencies read it at request time, so no reload tricks are needed.
    """

    def _make(**overrides: object) -> FastAPI:
        url = f"sqlite:///{tmp_path}/test.db"
        monkeypatch.setattr(settings_module.settings, "database_url", url)
        monkeypatch.setattr(settings_module.settings, "data_dir", str(tmp_path))
        monkeypatch.setattr(settings_module.settings, "ratelimit_enabled", False)
        for name, value in overrides.items():
            monkeypatch.setattr(settings_module.settings, name, value)
        repatch_runs_enabled(monkeypatch, settings_module.current())
        run_migrations()
        monkeypatch.setattr(authenticate_module, "get_auth_disabled_user", lambda: None)
        return create_app()

    return _make


def test_default_tier_covers_routes_mounted_by_create_app(real_app) -> None:
    """The router-level default tier reaches a real mounted API route."""
    app = real_app(
        redis_url="redis://localhost:6379/0",
        mode="server",
        ratelimit_default="3/minute",
    )
    app.state.rate_limiter = build_rate_limiter(
        settings_module.settings, storage=MemoryStorage()
    )
    client = TestClient(app)
    codes = [client.get(f"{API_V1_PREFIX}/version/").status_code for _ in range(4)]
    assert codes == [200] * 3 + [429], codes


def test_expensive_route_enforces_the_configured_tier(
    app_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The statistics route answers 429 once settings.ratelimit_expensive is spent.

    Requests under the limit are 404s because the project id is invented, which
    proves the limiter ran before the handler body did.
    """
    limit = 3
    monkeypatch.setattr(
        settings_module.settings, "ratelimit_expensive", f"{limit}/minute"
    )
    app = app_factory((statistics_router, "/statistics"))
    app.state.rate_limiter = build_rate_limiter(
        settings_module.settings, storage=MemoryStorage()
    )

    body = {
        "project_id": str(uuid.uuid4()),
        "networks": ["networks/x.record"],
        "query": {"metric": "optimal_capacity"},
    }
    client = TestClient(app)
    responses = [client.post("/statistics", json=body) for _ in range(limit + 1)]

    codes = [r.status_code for r in responses]
    assert codes == [404] * limit + [429], codes
    last = responses[-1]
    assert _DETAIL_RE.fullmatch(last.json()["detail"])
    assert "retry-after" in {h.lower() for h in last.headers}


def test_startup_refuses_an_unreachable_storage(
    real_app, fake_session_store, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A limiter whose storage fails its health check refuses to serve."""

    class _DeadStorage(MemoryStorage):
        async def check(self) -> bool:
            return False

    # Server-mode lifespan checks the session store's Redis before the limiter.
    monkeypatch.setattr(
        boot,
        "get_cache_service",
        lambda: SimpleNamespace(ping=lambda: True),
    )
    app = real_app(redis_url="redis://localhost:6379/0", mode="server")
    app.state.rate_limiter = build_rate_limiter(
        settings_module.settings, storage=_DeadStorage()
    )
    with (
        pytest.raises(RuntimeError, match="Rate limit storage unreachable"),
        TestClient(app),
    ):
        pass


def test_disabled_settings_leave_the_limiter_unset(real_app) -> None:
    """ratelimit_active False leaves no limiter on app.state and requests unlimited."""
    app = real_app(mode="local", ratelimit_default="1/minute")
    assert app.state.rate_limiter is None
    client = TestClient(app)
    codes = [client.get(f"{API_V1_PREFIX}/version/").status_code for _ in range(5)]
    assert codes == [200] * 5, codes


def test_limits_key_a_bearer_request_by_user(
    app_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Agent calls count against their user, not the agent container's IP."""
    monkeypatch.setattr(settings_module.settings, "ratelimit_default", "2/minute")
    monkeypatch.setattr(settings_module.settings, "agent_service_secret", "s")
    app = app_factory()
    app.dependency_overrides.pop(get_current_user_optional)
    monkeypatch.setattr(authenticate_module, "get_auth_disabled_user", lambda: None)
    storage = MemoryStorage()
    app.state.rate_limiter = build_rate_limiter(
        settings_module.settings, storage=storage
    )

    @app.get("/probe", dependencies=[Depends(rate_limit_default)])
    async def probe() -> dict[str, bool]:
        return {"ok": True}

    with new_session() as db:
        user = add_user(db)
        project = add_project(db, user)
        headers = credential_headers(user, project)
    client = TestClient(app)

    codes = [client.get("/probe", headers=headers).status_code for _ in range(3)]
    other_ip_user = client.get("/probe").status_code

    assert codes == [200, 200, 429], codes
    # An anonymous caller from the same address sits in its own bucket.
    assert other_ip_user == 200

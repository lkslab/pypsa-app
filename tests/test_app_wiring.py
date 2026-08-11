"""What create_app actually assembles, for each shape of deployment.

Until create_app existed no test could import the app at all, so the router
set, the middleware order and the demo write block were only ever exercised in
production. These build the real thing.
"""

import pytest
from fastapi import FastAPI

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.main import create_app
from pypsa_app.backend.settings import API_V1_PREFIX, Settings

# Settings refuses auth on SQLite, so the authenticated shapes name a postgres
# URL. Nothing connects: create_app only assembles, the DB is touched in lifespan.
POSTGRES_URL = "postgresql+psycopg2://u:p@localhost:5432/db"
SECRET = "a-secret-long-enough-to-satisfy-the-validator"


def build(**overrides: object) -> FastAPI:
    """An app from settings, without touching the process-wide ones."""
    return create_app(Settings(**overrides))


def build_authenticated(**overrides: object) -> FastAPI:
    return build(
        database_url=POSTGRES_URL,
        session_secret_key=SECRET,
        auth_github_client_id="id",
        auth_github_client_secret="secret",
        **overrides,
    )


def build_demo(**overrides: object) -> FastAPI:
    return build(
        database_url=POSTGRES_URL,
        session_secret_key=SECRET,
        demo_mode=True,
        auth_password_enabled=True,
        **overrides,
    )


def paths(app: FastAPI) -> set[str]:
    return set(app.openapi()["paths"])


def test_the_module_level_app_is_importable() -> None:
    """The point of the refactor: importing main used to be all-or-nothing."""
    from pypsa_app.backend.main import app  # noqa: PLC0415

    assert isinstance(app, FastAPI)
    assert f"{API_V1_PREFIX}/networks/" in paths(app)


def test_anonymous_deployment_omits_the_auth_only_routers() -> None:
    app = build()

    assert not any(p.startswith(f"{API_V1_PREFIX}/auth/api-keys") for p in paths(app))
    assert not any(p.startswith(f"{API_V1_PREFIX}/public") for p in paths(app))


def test_authenticated_deployment_adds_api_keys_and_public() -> None:
    app = build_authenticated()

    assert any(p.startswith(f"{API_V1_PREFIX}/auth/api-keys") for p in paths(app))
    assert any(p.startswith(f"{API_V1_PREFIX}/public") for p in paths(app))


def test_runs_are_absent_without_a_configured_backend() -> None:
    assert not any(p.startswith(f"{API_V1_PREFIX}/runs") for p in paths(build()))


def test_runs_appear_once_a_backend_is_configured() -> None:
    app = build(snakedispatch_backends="cluster=http://sd:8000")

    assert any(p.startswith(f"{API_V1_PREFIX}/runs") for p in paths(app))


def test_demo_mode_drops_the_upload_routes_and_keeps_runs() -> None:
    app = build_demo()

    # network_ingest is where upload and from-url live.
    assert f"{API_V1_PREFIX}/networks/from-url" not in paths(app)
    assert any(p.startswith(f"{API_V1_PREFIX}/runs") for p in paths(app))


def test_every_deployment_serves_health_and_the_api_root() -> None:
    shapes = (build(), build_demo(), build_authenticated())
    for app in shapes:
        assert "/health" in paths(app)
        assert "/" in paths(app)


@pytest.mark.parametrize(
    "attribute",
    ["cors_origins", "session_secret_key"],
    ids=["cors", "session-secret"],
)
def test_app_reads_the_settings_it_was_given(
    attribute: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not the module-level ones, which is the whole point of the parameter."""
    monkeypatch.setattr(settings_module.settings, attribute, "sentinel-not-used")
    # Building must not raise, and must not consult the patched global.
    assert isinstance(build(), FastAPI)

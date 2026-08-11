import os
from pathlib import Path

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
from pypsa_app.backend.database import _session_factory, get_engine, new_session
from pypsa_app.backend.models import User, UserRole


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
        monkeypatch.setattr(settings_module.settings, "auth_github_client_id", None)
        monkeypatch.setattr(settings_module.settings, "auth_github_client_secret", None)
        monkeypatch.setattr(settings_module.settings, "auth_password_enabled", False)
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

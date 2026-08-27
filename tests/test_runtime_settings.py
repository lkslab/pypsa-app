"""Runtime settings store and the local-only agent LLM settings API."""

import pytest
from fastapi.testclient import TestClient

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.database import new_session
from pypsa_app.backend.main import create_app
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.settings import Settings

API = "/api/v1"

POSTGRES_URL = "postgresql+psycopg2://u:p@localhost:5432/db"
REDIS_URL = "redis://localhost:6379/0"


@pytest.fixture
def local_app(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """A local-mode app on a fresh SQLite database, migrations applied."""
    monkeypatch.setattr(settings_module.settings, "mode", "local")
    monkeypatch.setattr(settings_module.settings, "data_dir", str(tmp_path))
    monkeypatch.setattr(
        settings_module.settings, "database_url", f"sqlite:///{tmp_path}/test.db"
    )
    with TestClient(create_app()) as client:
        yield client


def test_get_shows_defaults_and_unconfigured(local_app: TestClient) -> None:
    res = local_app.get(f"{API}/settings/agent-llm")

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["models"] == ["claude-sonnet-4-5"]
    assert body["api_key"] is None
    assert body["base_url"] == "https://api.anthropic.com/v1/"
    assert body["configured"] is False


def test_put_api_key_persists_and_survives_new_session(local_app: TestClient) -> None:
    res = local_app.put(f"{API}/settings/agent-llm", json={"api_key": "sk-secret"})

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["api_key"] == "sk-secret"
    assert body["configured"] is True

    # A fresh session sees the stored override, simulating a restart.
    with new_session() as db:
        assert runtime_settings.get_value(db, "agent_llm_api_key") == "sk-secret"
        config = runtime_settings.agent_llm_config(db)
        assert config is not None
        assert config.api_key == "sk-secret"


def test_base_url_override_configures_without_a_key(local_app: TestClient) -> None:
    res = local_app.put(
        f"{API}/settings/agent-llm",
        json={"base_url": "http://localhost:11434/v1"},
    )

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["base_url"] == "http://localhost:11434/v1"
    assert body["api_key"] is None
    # Ollama needs no key, so a stored base_url alone counts as configured.
    assert body["configured"] is True


def test_put_null_clears_override_back_to_default(local_app: TestClient) -> None:
    local_app.put(f"{API}/settings/agent-llm", json={"api_key": "sk-secret"})

    res = local_app.put(f"{API}/settings/agent-llm", json={"api_key": None})

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["api_key"] is None
    assert body["configured"] is False
    with new_session() as db:
        assert runtime_settings.get_value(db, "agent_llm_api_key") is None


def test_put_blank_api_key_is_cleared_like_null(local_app: TestClient) -> None:
    res = local_app.put(f"{API}/settings/agent-llm", json={"api_key": ""})

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["api_key"] is None
    assert body["configured"] is False
    with new_session() as db:
        assert runtime_settings.get_value(db, "agent_llm_api_key") is None


def test_put_blank_base_url_is_cleared_like_null(local_app: TestClient) -> None:
    res = local_app.put(f"{API}/settings/agent-llm", json={"base_url": "  "})

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["base_url"] == "https://api.anthropic.com/v1/"
    assert body["configured"] is False
    with new_session() as db:
        assert runtime_settings.get_value(db, "agent_llm_base_url") is None


def test_put_custom_models(local_app: TestClient) -> None:
    res = local_app.put(
        f"{API}/settings/agent-llm",
        json={"models": ["gpt-5.2", "claude-haiku-4-5"]},
    )

    assert res.status_code == 200, res.text
    assert res.json()["models"] == ["gpt-5.2", "claude-haiku-4-5"]


def test_per_user_overrides_layer_over_global(local_app: TestClient) -> None:
    from pypsa_app.backend.models import User, UserRole

    key = runtime_settings.KEY_API_KEY
    with new_session() as db:
        alice = User(username="alice", role=UserRole.USER)
        bob = User(username="bob", role=UserRole.USER)
        db.add_all([alice, bob])
        db.commit()
        aid, bid = alice.id, bob.id

        # A global value both users fall back to, then Alice's own override.
        runtime_settings.set_value(db, key, "sk-global")
        runtime_settings.set_value(db, key, "sk-alice", aid)

        assert runtime_settings.get_value(db, key, aid) == "sk-alice"
        # Bob has no override, so he sees the global value, not Alice's.
        assert runtime_settings.get_value(db, key, bid) == "sk-global"
        # Clearing Alice's override falls her back to global too.
        runtime_settings.set_value(db, key, None, aid)
        assert runtime_settings.get_value(db, key, aid) == "sk-global"


def test_router_present_in_server_mode() -> None:
    # Agent LLM settings are per-user now, so the router is mounted in server mode too.
    app = create_app(
        Settings(
            mode="server",
            database_url=POSTGRES_URL,
            redis_url=REDIS_URL,
        )
    )

    assert f"{API}/settings/agent-llm" in set(app.openapi()["paths"])

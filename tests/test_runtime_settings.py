"""The instance-wide assistant connection and curated-model routes, with `/models` faked
by `stub_llm_endpoint`.

Authorization uses the 401/403 ladder of the other admin-gated routers, and the
local-mode fixture proves each route works through the synthetic admin.
"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.api.routes import settings as settings_routes
from pypsa_app.backend.auth.authenticate import _auth_disabled_user_id
from pypsa_app.backend.database import new_session
from pypsa_app.backend.main import create_app
from pypsa_app.backend.models import AgentModel
from pypsa_app.backend.services import llm, runtime_settings
from pypsa_app.backend.services.llm import catalogue
from pypsa_app.backend.settings import Settings
from tests.helpers.agent_llm import (
    seed_agent_models,
    stub_decision_post,
    stub_llm_endpoint,
)
from tests.helpers.users import add_user, anonymous, authenticate_as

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
    # The synthetic-admin id is process-lifetime @lru_cache, so a later test's
    # fresh database must not resolve identity against an earlier one's row.
    _auth_disabled_user_id.cache_clear()
    with TestClient(create_app()) as client:
        yield client


@pytest.fixture
def app(app_factory) -> FastAPI:
    """A server-mode app with only the settings router, an admin authenticated
    by default (app_factory's own synthetic user)."""
    return app_factory((settings_routes.router, "/settings"))


def _mark_base_url_set_via_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Simulate AGENT_LLM_BASE_URL set in the environment (a keyless local
    endpoint), so a connection resolves with no saved override at all."""
    fields = set(settings_module.settings.model_fields_set)
    fields.add("agent_llm_base_url")
    monkeypatch.setattr(settings_module.settings, "__pydantic_fields_set__", fields)


@pytest.fixture(autouse=True)
def _isolate_discovery(monkeypatch: pytest.MonkeyPatch) -> None:
    """Default the fetch to a no-network stub, so no test reaches a real provider."""
    stub_llm_endpoint(monkeypatch, {"data": []})


def _by_id(body: dict) -> dict[str, dict]:
    return {m["id"]: m for m in body["models"]}


# --- authorization (server mode) --------------------------------------------

SETTINGS_ROUTES = [
    ("GET", "/settings/agent-llm"),
    ("PUT", "/settings/agent-llm"),
    ("POST", "/settings/agent-llm/test"),
    ("POST", "/settings/agent-llm/decision-test"),
    ("GET", "/settings/agent-models"),
    ("PATCH", "/settings/agent-models"),
]


def _body_for(method: str) -> dict | None:
    if method in ("PUT", "POST"):
        return {"base_url": None}
    if method == "PATCH":
        return {"id": "some-model", "enabled": True}
    return None


@pytest.mark.parametrize(("method", "path"), SETTINGS_ROUTES)
def test_settings_routes_refuse_anonymous(method: str, path: str, app: FastAPI) -> None:
    anonymous(app)

    res = TestClient(app).request(method, path, json=_body_for(method))

    assert res.status_code == 401


@pytest.mark.parametrize(("method", "path"), SETTINGS_ROUTES)
def test_settings_routes_refuse_a_signed_in_non_admin(
    method: str, path: str, app: FastAPI, db
) -> None:
    authenticate_as(app, add_user(db))

    res = TestClient(app).request(method, path, json=_body_for(method))

    assert res.status_code == 403


# --- connection GET/PUT (local mode, synthetic admin) -----------------------


def test_get_shows_unconfigured_defaults(local_app: TestClient) -> None:
    res = local_app.get(f"{API}/settings/agent-llm")

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["base_url"] == "https://openrouter.ai/api/v1"
    assert body["has_api_key"] is False
    assert body["configured"] is False


def test_get_agent_llm_never_leaks_the_key(local_app: TestClient) -> None:
    put_res = local_app.put(f"{API}/settings/agent-llm", json={"api_key": "sk-secret"})

    assert "sk-secret" not in put_res.text
    assert put_res.json()["has_api_key"] is True

    get_res = local_app.get(f"{API}/settings/agent-llm")
    assert "sk-secret" not in get_res.text


def test_put_api_key_persists_and_survives_new_session(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_llm_endpoint(monkeypatch, {"data": [{"id": "llama3"}]})

    res = local_app.put(f"{API}/settings/agent-llm", json={"api_key": "sk-secret"})

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["has_api_key"] is True
    assert body["configured"] is True
    with new_session() as db:
        stored = runtime_settings.get_value(db, runtime_settings.KEY_API_KEY)
        assert stored == "sk-secret"


def test_saved_base_url_with_no_key_configures(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_llm_endpoint(monkeypatch, {"data": [{"id": "llama3"}]})

    res = local_app.put(
        f"{API}/settings/agent-llm", json={"base_url": "http://localhost:11434/v1"}
    )

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["base_url"] == "http://localhost:11434/v1"
    assert body["has_api_key"] is False
    # Ollama needs no key, so a stored base_url alone counts as configured
    # once the bootstrap has something to enable.
    assert body["configured"] is True


def test_put_omitted_field_is_untouched(local_app: TestClient) -> None:
    local_app.put(
        f"{API}/settings/agent-llm",
        json={"base_url": "http://proxy/v1", "api_key": "sk-1"},
    )

    res = local_app.put(f"{API}/settings/agent-llm", json={"api_key": "sk-2"})

    assert res.status_code == 200, res.text
    assert res.json()["base_url"] == "http://proxy/v1"


def test_put_null_clears_override_back_to_env(local_app: TestClient) -> None:
    local_app.put(f"{API}/settings/agent-llm", json={"api_key": "sk-secret"})

    res = local_app.put(f"{API}/settings/agent-llm", json={"api_key": None})

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["has_api_key"] is False
    assert body["configured"] is False
    with new_session() as db:
        assert runtime_settings.get_value(db, runtime_settings.KEY_API_KEY) is None


def test_put_blank_base_url_is_cleared_like_null(local_app: TestClient) -> None:
    local_app.put(f"{API}/settings/agent-llm", json={"base_url": "http://proxy/v1"})

    res = local_app.put(f"{API}/settings/agent-llm", json={"base_url": "  "})

    assert res.status_code == 200, res.text
    assert res.json()["base_url"] == "https://openrouter.ai/api/v1"
    with new_session() as db:
        assert runtime_settings.get_value(db, runtime_settings.KEY_BASE_URL) is None


def test_decision_model_round_trips_set_get_clear(local_app: TestClient) -> None:
    url = f"{API}/settings/agent-llm"
    assert local_app.get(url).json()["decision_model"] is None

    res = local_app.put(url, json={"decision_model": "jev-1"})
    assert res.status_code == 200, res.text
    assert res.json()["decision_model"] == "jev-1"
    assert local_app.get(url).json()["decision_model"] == "jev-1"
    with new_session() as db:
        assert llm.decision_model(db) == "jev-1"

    res = local_app.put(url, json={"decision_model": None})
    assert res.json()["decision_model"] is None
    assert local_app.get(url).json()["decision_model"] is None

    local_app.put(url, json={"decision_model": "jev-1"})
    local_app.put(url, json={"decision_model": "  "})
    assert local_app.get(url).json()["decision_model"] is None


def test_connection_only_put_leaves_the_decision_model(local_app: TestClient) -> None:
    url = f"{API}/settings/agent-llm"
    local_app.put(url, json={"decision_model": "jev-1"})

    res = local_app.put(url, json={"api_key": "sk-2"})

    assert res.status_code == 200, res.text
    assert res.json()["decision_model"] == "jev-1"


def test_base_url_change_keeps_the_decision_model(local_app: TestClient) -> None:
    url = f"{API}/settings/agent-llm"
    local_app.put(url, json={"decision_model": "jev-1"})

    res = local_app.put(url, json={"base_url": "http://new-proxy/v1"})

    assert res.status_code == 200, res.text
    assert res.json()["decision_model"] == "jev-1"


def test_decision_model_set_alongside_a_base_url_change_is_kept(
    local_app: TestClient,
) -> None:
    res = local_app.put(
        f"{API}/settings/agent-llm",
        json={"base_url": "http://new-proxy/v1", "decision_model": "jev-2"},
    )

    assert res.status_code == 200, res.text
    assert res.json()["decision_model"] == "jev-2"


# --- decision connection -----------------------------------------------------


def test_get_shows_the_default_decision_connection(local_app: TestClient) -> None:
    body = local_app.get(f"{API}/settings/agent-llm").json()

    assert body["decision_url"] is None
    assert body["has_decision_api_key"] is False


def test_env_defaults_show_through_and_a_saved_value_wins(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        settings_module.settings, "agent_decision_url", "http://env-decide/v1"
    )
    monkeypatch.setattr(settings_module.settings, "agent_decision_api_key", "sk-env")
    url = f"{API}/settings/agent-llm"

    body = local_app.get(url).json()
    assert body["decision_url"] == "http://env-decide/v1"
    assert body["has_decision_api_key"] is True

    body = local_app.put(
        url, json={"decision_url": "http://saved-decide/v1", "decision_api_key": "sk-s"}
    ).json()
    assert body["decision_url"] == "http://saved-decide/v1"
    with new_session() as db:
        assert llm.decision_settings(db) == ("http://saved-decide/v1", True)
        stored = runtime_settings.get_value(db, runtime_settings.KEY_DECISION_API_KEY)
        assert stored == "sk-s"


def test_put_decision_key_sets_the_flag_and_get_never_leaks_it(
    local_app: TestClient,
) -> None:
    url = f"{API}/settings/agent-llm"

    put_res = local_app.put(url, json={"decision_api_key": "sk-dec-secret"})

    assert put_res.json()["has_decision_api_key"] is True
    assert "sk-dec-secret" not in put_res.text
    get_res = local_app.get(url)
    assert get_res.json()["has_decision_api_key"] is True
    assert "sk-dec-secret" not in get_res.text


@pytest.mark.parametrize("cleared", [None, "  "])
def test_null_and_blank_decision_url_clear_back_to_env(
    local_app: TestClient, cleared: str | None
) -> None:
    url = f"{API}/settings/agent-llm"
    local_app.put(url, json={"decision_url": "http://saved-decide/v1"})

    res = local_app.put(url, json={"decision_url": cleared})

    assert res.json()["decision_url"] is None
    with new_session() as db:
        assert runtime_settings.get_value(db, runtime_settings.KEY_DECISION_URL) is None


def test_null_decision_key_clears_back_to_env(local_app: TestClient) -> None:
    url = f"{API}/settings/agent-llm"
    local_app.put(url, json={"decision_api_key": "sk-d"})

    res = local_app.put(url, json={"decision_api_key": None})

    assert res.json()["has_decision_api_key"] is False


def test_decision_url_change_clears_the_decision_model(local_app: TestClient) -> None:
    url = f"{API}/settings/agent-llm"
    local_app.put(url, json={"decision_model": "jev-1"})

    res = local_app.put(url, json={"decision_url": "http://other-decide/v1"})

    assert res.json()["decision_model"] is None


def test_clearing_the_decision_url_drops_the_decision_model(
    local_app: TestClient,
) -> None:
    url = f"{API}/settings/agent-llm"
    local_app.put(url, json={"decision_url": "http://d/v1", "decision_model": "jev-1"})

    res = local_app.put(url, json={"decision_url": None})

    assert res.json()["decision_url"] is None
    assert res.json()["decision_model"] is None


def test_decision_url_trailing_slash_change_keeps_the_model(
    local_app: TestClient,
) -> None:
    url = f"{API}/settings/agent-llm"
    local_app.put(url, json={"decision_url": "http://d/v1", "decision_model": "jev-1"})

    res = local_app.put(url, json={"decision_url": "http://d/v1/"})

    assert res.json()["decision_model"] == "jev-1"


def test_decision_url_change_carrying_a_model_keeps_that_model(
    local_app: TestClient,
) -> None:
    url = f"{API}/settings/agent-llm"
    local_app.put(url, json={"decision_model": "jev-1"})

    res = local_app.put(
        url, json={"decision_url": "http://other-decide/v1", "decision_model": "jev-2"}
    )

    assert res.json()["decision_model"] == "jev-2"


def test_decision_key_only_put_leaves_the_model(local_app: TestClient) -> None:
    url = f"{API}/settings/agent-llm"
    local_app.put(url, json={"decision_model": "jev-1"})

    res = local_app.put(url, json={"decision_api_key": "sk-d"})

    assert res.json()["decision_model"] == "jev-1"


def test_resolve_decision_is_none_without_a_model(local_app: TestClient) -> None:
    with new_session() as db:
        assert llm.resolve_decision(db) is None


def test_resolve_decision_without_a_url_is_chat_kind_on_the_chat_base_url(
    local_app: TestClient,
) -> None:
    url = f"{API}/settings/agent-llm"
    local_app.put(
        url,
        json={
            "base_url": "http://Proxy:8000/v1",
            "api_key": "sk-chat",
            "decision_model": "jev-1",
        },
    )

    with new_session() as db:
        assert llm.resolve_decision(db) == llm.DecisionConnection(
            base_url="http://Proxy:8000/v1",
            api_key="sk-chat",
            model="jev-1",
            kind="chat",
        )


def test_resolve_decision_key_is_own_then_same_host_chat_key_else_none(
    local_app: TestClient,
) -> None:
    url = f"{API}/settings/agent-llm"
    local_app.put(
        url,
        json={
            "base_url": "http://Proxy:8000/v1",
            "api_key": "sk-chat",
            "decision_url": "http://proxy:8000/decide",
            "decision_model": "jev-1",
        },
    )
    with new_session() as db:
        resolved = llm.resolve_decision(db)
        assert resolved == llm.DecisionConnection(
            base_url="http://proxy:8000/decide",
            api_key="sk-chat",
            model="jev-1",
            kind="decision",
        )
        # The inherited chat key is never reported as an own key.
        assert llm.decision_settings(db) == ("http://proxy:8000/decide", False)

    local_app.put(url, json={"decision_api_key": "sk-own"})
    with new_session() as db:
        assert llm.resolve_decision(db).api_key == "sk-own"

    local_app.put(
        url, json={"decision_api_key": None, "decision_url": "http://elsewhere/d"}
    )
    local_app.put(url, json={"decision_model": "jev-1"})
    with new_session() as db:
        assert llm.resolve_decision(db).api_key is None


# --- catalogue GET (env-only connection, bootstrap, refresh) ----------------


def test_env_only_connection_lists_fetched_models(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mark_base_url_set_via_env(monkeypatch)
    stub_llm_endpoint(monkeypatch, {"data": [{"id": "llama3"}, {"id": "mistral"}]})

    res = local_app.get(f"{API}/settings/agent-models", params={"refresh": "true"})

    assert res.status_code == 200, res.text
    ids = [m["id"] for m in res.json()["models"]]
    assert ids == ["llama3", "mistral"]


def test_bootstrap_with_a_succeeding_probe_enables_and_stars_the_candidate(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mark_base_url_set_via_env(monkeypatch)
    calls = stub_llm_endpoint(
        monkeypatch, {"data": [{"id": "llama3"}, {"id": "mistral"}]}
    )

    res = local_app.get(f"{API}/settings/agent-models", params={"refresh": "true"})

    models = _by_id(res.json())
    assert models["llama3"]["enabled"] is True
    assert models["llama3"]["default"] is True
    assert models["llama3"]["probe_status"] == "ok"
    assert models["llama3"]["probe_checked_at"] is not None
    assert models["mistral"]["enabled"] is False
    assert models["mistral"]["default"] is False
    assert models["mistral"]["probe_status"] is None
    assert res.json()["bootstrap_refusal"] is None
    assert calls["probes"] == ["llama3"]


def test_bootstrap_with_a_refused_probe_enables_nothing_and_shows_the_refusal(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mark_base_url_set_via_env(monkeypatch)
    calls = stub_llm_endpoint(
        monkeypatch,
        {"data": [{"id": "llama3"}, {"id": "mistral"}]},
        probes={"llama3": "model llama3 is not available to this key"},
    )

    res = local_app.get(f"{API}/settings/agent-models", params={"refresh": "true"})

    body = res.json()
    models = _by_id(body)
    assert not any(m["enabled"] for m in models.values())
    assert not any(m["default"] for m in models.values())
    assert body["bootstrap_refusal"]["message"] == (
        "model llama3 is not available to this key"
    )
    assert body["bootstrap_refusal"]["checked_at"] is not None
    assert calls["probes"] == ["llama3"]

    # A plain read reports the stored refusal and probes nothing...
    plain = local_app.get(f"{API}/settings/agent-models").json()
    assert plain["bootstrap_refusal"]["message"] == body["bootstrap_refusal"]["message"]
    assert calls["probes"] == ["llama3"]
    # ...and the next refresh retries the bootstrap probe.
    local_app.get(f"{API}/settings/agent-models", params={"refresh": "true"})
    assert calls["probes"] == ["llama3", "llama3"]


def test_bootstrap_refusal_shows_the_providers_sentence_from_a_json_body(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mark_base_url_set_via_env(monkeypatch)
    stub_llm_endpoint(
        monkeypatch,
        {"data": [{"id": "llama3"}]},
        probes={"llama3": '{"error": {"message": "no access to llama3", "code": 1}}'},
    )

    body = local_app.get(
        f"{API}/settings/agent-models", params={"refresh": "true"}
    ).json()

    assert body["bootstrap_refusal"]["message"] == "no access to llama3"


def test_starring_probes_once_and_a_refused_star_still_saves(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mark_base_url_set_via_env(monkeypatch)
    calls = stub_llm_endpoint(
        monkeypatch,
        {"data": [{"id": "llama3"}, {"id": "mistral"}]},
        probes={"mistral": "no access to mistral"},
    )
    local_app.get(
        f"{API}/settings/agent-models", params={"refresh": "true"}
    )  # bootstraps llama3 as default
    calls["probes"].clear()

    res = local_app.patch(
        f"{API}/settings/agent-models", json={"id": "mistral", "default": True}
    )

    assert res.status_code == 200, res.text
    models = _by_id(res.json())
    assert models["mistral"]["default"] is True
    assert models["mistral"]["enabled"] is True
    assert models["mistral"]["probe_status"] == "refused"
    assert models["mistral"]["probe_message"] == "no access to mistral"
    assert models["llama3"]["default"] is False
    assert calls["probes"] == ["mistral"]


def test_enabling_into_a_non_empty_table_does_not_probe(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mark_base_url_set_via_env(monkeypatch)
    calls = stub_llm_endpoint(
        monkeypatch, {"data": [{"id": "llama3"}, {"id": "mistral"}]}
    )
    local_app.get(
        f"{API}/settings/agent-models", params={"refresh": "true"}
    )  # bootstraps llama3 as default
    assert calls["probes"] == ["llama3"]

    res = local_app.patch(
        f"{API}/settings/agent-models", json={"id": "mistral", "enabled": True}
    )

    assert res.status_code == 200, res.text
    assert _by_id(res.json())["mistral"]["probe_status"] is None
    assert calls["probes"] == ["llama3"]


def test_enabling_into_an_empty_table_stars_and_probes_the_row(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mark_base_url_set_via_env(monkeypatch)
    calls = stub_llm_endpoint(
        monkeypatch,
        {"data": [{"id": "llama3"}, {"id": "mistral"}]},
        probes={"llama3": "refused"},
    )
    local_app.get(
        f"{API}/settings/agent-models", params={"refresh": "true"}
    )  # bootstrap refused, table empty
    calls["probes"].clear()

    res = local_app.patch(
        f"{API}/settings/agent-models", json={"id": "mistral", "enabled": True}
    )

    assert res.status_code == 200, res.text
    mistral = _by_id(res.json())["mistral"]
    assert mistral["enabled"] is True
    assert mistral["default"] is True
    assert mistral["probe_status"] == "ok"
    assert calls["probes"] == ["mistral"]


def test_an_unlisted_id_can_be_added_and_starred_and_is_marked_unlisted(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An id the endpoint does not list is enabled anyway (a proxy's `/models`
    is no authority on what it serves), shown as unavailable, and can be starred."""
    _mark_base_url_set_via_env(monkeypatch)
    calls = stub_llm_endpoint(monkeypatch, {"data": [{"id": "llama3"}]})
    local_app.get(
        f"{API}/settings/agent-models", params={"refresh": "true"}
    )  # bootstraps llama3 as default
    calls["probes"].clear()

    add_res = local_app.patch(
        f"{API}/settings/agent-models", json={"id": "hidden-model", "enabled": True}
    )
    assert add_res.status_code == 200, add_res.text
    added = _by_id(add_res.json())["hidden-model"]
    assert added["enabled"] is True
    assert _by_id(add_res.json())["llama3"]["default"] is True
    listed = _by_id(
        local_app.get(f"{API}/settings/agent-models", params={"refresh": "true"}).json()
    )
    assert listed["hidden-model"]["available"] is False
    calls["probes"].clear()

    star_res = local_app.patch(
        f"{API}/settings/agent-models", json={"id": "hidden-model", "default": True}
    )
    assert star_res.status_code == 200, star_res.text
    starred = _by_id(star_res.json())["hidden-model"]
    assert starred["default"] is True
    assert starred["probe_status"] == "ok"
    assert calls["probes"] == ["hidden-model"]


def test_bootstrap_losing_a_race_to_a_competing_default_is_ignored(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A default inserted by a rival between the empty-table check and the
    commit trips the partial unique index; the loser swallows it and the
    winner's row survives."""
    _mark_base_url_set_via_env(monkeypatch)
    stub_llm_endpoint(monkeypatch, {"data": [{"id": "llama3"}]})
    real_probe = catalogue.probe_model

    def probe_then_lose_race(connection, model_id):
        result = real_probe(connection, model_id)
        with new_session() as rival:
            rival.add(AgentModel(id="winner", is_default=True))
            rival.commit()
        return result

    monkeypatch.setattr(catalogue, "probe_model", probe_then_lose_race)

    res = local_app.get(f"{API}/settings/agent-models", params={"refresh": "true"})

    assert res.status_code == 200, res.text
    with new_session() as db:
        defaults = [m.id for m in db.query(AgentModel).filter_by(is_default=True)]
        assert defaults == ["winner"]
        assert db.query(AgentModel).count() == 1


def test_refresh_reprobes_the_current_default_only(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mark_base_url_set_via_env(monkeypatch)
    stub_llm_endpoint(monkeypatch, {"data": [{"id": "llama3"}, {"id": "mistral"}]})
    local_app.get(
        f"{API}/settings/agent-models", params={"refresh": "true"}
    )  # bootstraps llama3 as default
    local_app.patch(
        f"{API}/settings/agent-models", json={"id": "mistral", "enabled": True}
    )

    calls = stub_llm_endpoint(
        monkeypatch,
        {"data": [{"id": "llama3"}, {"id": "mistral"}]},
        probes={"llama3": "key revoked"},
    )
    res = local_app.get(f"{API}/settings/agent-models", params={"refresh": "true"})

    assert calls["probes"] == ["llama3"]
    models = _by_id(res.json())
    assert models["llama3"]["probe_status"] == "refused"
    assert models["llama3"]["probe_message"] == "key revoked"
    assert models["mistral"]["probe_status"] is None


def test_base_url_change_wipe_clears_a_stored_refusal_so_the_probe_reruns(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mark_base_url_set_via_env(monkeypatch)
    stub_llm_endpoint(
        monkeypatch,
        {"data": [{"id": "llama3"}]},
        probes={"llama3": "no access"},
    )
    refused = local_app.get(
        f"{API}/settings/agent-models", params={"refresh": "true"}
    ).json()
    assert refused["bootstrap_refusal"]["message"] == "no access"

    calls = stub_llm_endpoint(monkeypatch, {"data": [{"id": "gpt-x"}]})
    put_res = local_app.put(
        f"{API}/settings/agent-llm", json={"base_url": "http://new-proxy/v1"}
    )
    assert put_res.status_code == 200, put_res.text
    # The save's sync re-bootstraps the wiped table with the one probe.
    assert calls["probes"] == ["gpt-x"]

    body = local_app.get(f"{API}/settings/agent-models").json()
    assert body["bootstrap_refusal"] is None
    models = _by_id(body)
    assert models["gpt-x"]["default"] is True
    assert models["gpt-x"]["probe_status"] == "ok"


def test_no_connection_lists_no_models(local_app: TestClient) -> None:
    res = local_app.get(f"{API}/settings/agent-models", params={"refresh": "true"})

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["models"] == []
    assert body["error"] is None


# --- the network is touched by a save and a refresh only -------------------


def test_only_a_save_and_a_refresh_fetch_and_probe(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mark_base_url_set_via_env(monkeypatch)
    calls = stub_llm_endpoint(monkeypatch, {"data": [{"id": "llama3"}]})
    with new_session() as db:
        seed_agent_models(db, "llama3")

    for path in ("/version/", "/settings/agent-llm", "/settings/agent-models"):
        assert local_app.get(f"{API}{path}").status_code == 200
    local_app.patch(
        f"{API}/settings/agent-models", json={"id": "mistral", "enabled": True}
    )
    local_app.patch(
        f"{API}/settings/agent-models", json={"id": "mistral", "enabled": False}
    )
    assert calls["n"] == 0
    assert calls["probes"] == []

    put = local_app.put(f"{API}/settings/agent-llm", json={"api_key": "sk-new"})
    assert put.status_code == 200, put.text
    assert calls["n"] == 1
    assert calls["probes"] == ["llama3"]

    local_app.get(f"{API}/settings/agent-models", params={"refresh": "true"})
    assert calls["n"] == 2
    assert calls["probes"] == ["llama3", "llama3"]

    local_app.get(f"{API}/version/")
    local_app.get(f"{API}/settings/agent-models")
    assert calls["n"] == 2


def test_a_plain_read_lists_the_curated_rows_without_the_endpoint(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mark_base_url_set_via_env(monkeypatch)
    calls = stub_llm_endpoint(monkeypatch, {"data": [{"id": "llama3"}]})
    with new_session() as db:
        seed_agent_models(db, "alpha", "beta", default="beta")

    body = local_app.get(f"{API}/settings/agent-models").json()

    assert [m["id"] for m in body["models"]] == ["beta", "alpha"]
    assert all(m["available"] is True for m in body["models"])
    assert all(m["context_length"] is None for m in body["models"])
    assert body["error"] is None
    assert calls["n"] == 0


def test_a_plain_read_reports_the_refusal_while_the_table_is_empty(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mark_base_url_set_via_env(monkeypatch)
    stub_llm_endpoint(
        monkeypatch, {"data": [{"id": "llama3"}]}, probes={"llama3": "no access"}
    )
    local_app.get(f"{API}/settings/agent-models", params={"refresh": "true"})

    body = local_app.get(f"{API}/settings/agent-models").json()

    assert body["models"] == []
    assert body["bootstrap_refusal"]["message"] == "no access"


def test_a_save_retries_a_refused_bootstrap(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mark_base_url_set_via_env(monkeypatch)
    stub_llm_endpoint(
        monkeypatch, {"data": [{"id": "llama3"}]}, probes={"llama3": "no access"}
    )
    refused = local_app.put(f"{API}/settings/agent-llm", json={"api_key": "sk-a"})
    assert refused.status_code == 200, refused.text
    shown = local_app.get(f"{API}/settings/agent-models").json()
    assert shown["bootstrap_refusal"]["message"] == "no access"

    calls = stub_llm_endpoint(monkeypatch, {"data": [{"id": "llama3"}]})
    local_app.put(f"{API}/settings/agent-llm", json={"decision_model": "jev-1"})

    assert calls["probes"] == ["llama3"]
    body = local_app.get(f"{API}/settings/agent-models").json()
    assert body["bootstrap_refusal"] is None
    assert _by_id(body)["llama3"]["default"] is True


def test_refresh_without_a_connection_is_the_empty_view(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = stub_llm_endpoint(monkeypatch, {"data": [{"id": "llama3"}]})

    body = local_app.get(
        f"{API}/settings/agent-models", params={"refresh": "true"}
    ).json()

    assert body == {"models": [], "bootstrap_refusal": None, "error": None}
    assert calls["n"] == 0


# --- curation PATCH ----------------------------------------------------------


def test_enable_and_star_via_patch(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mark_base_url_set_via_env(monkeypatch)
    stub_llm_endpoint(monkeypatch, {"data": [{"id": "llama3"}, {"id": "mistral"}]})
    local_app.get(
        f"{API}/settings/agent-models", params={"refresh": "true"}
    )  # bootstraps llama3 as default

    enable_res = local_app.patch(
        f"{API}/settings/agent-models", json={"id": "mistral", "enabled": True}
    )
    enabled = _by_id(enable_res.json())
    assert enabled["mistral"]["enabled"] is True
    assert enabled["mistral"]["default"] is False

    star_res = local_app.patch(
        f"{API}/settings/agent-models", json={"id": "mistral", "default": True}
    )
    starred = _by_id(star_res.json())
    assert starred["mistral"]["default"] is True
    assert starred["llama3"]["default"] is False
    assert starred["llama3"]["enabled"] is True

    disable_res = local_app.patch(
        f"{API}/settings/agent-models", json={"id": "llama3", "enabled": False}
    )
    assert "llama3" not in _by_id(disable_res.json())


def test_starring_a_disabled_model_enables_it(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mark_base_url_set_via_env(monkeypatch)
    stub_llm_endpoint(monkeypatch, {"data": [{"id": "llama3"}, {"id": "mistral"}]})
    local_app.get(
        f"{API}/settings/agent-models", params={"refresh": "true"}
    )  # bootstraps llama3 as default

    res = local_app.patch(
        f"{API}/settings/agent-models", json={"id": "mistral", "default": True}
    )

    models = _by_id(res.json())
    assert models["mistral"]["enabled"] is True
    assert models["mistral"]["default"] is True
    assert models["llama3"]["default"] is False


def test_disabling_the_default_is_422(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mark_base_url_set_via_env(monkeypatch)
    stub_llm_endpoint(monkeypatch, {"data": [{"id": "llama3"}]})
    local_app.get(
        f"{API}/settings/agent-models", params={"refresh": "true"}
    )  # bootstraps llama3 as default

    res = local_app.patch(
        f"{API}/settings/agent-models", json={"id": "llama3", "enabled": False}
    )

    assert res.status_code == 422, res.text


def test_starring_an_enabled_but_vanished_model_moves_the_default(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An enabled row the endpoint stopped returning can still be made the
    default, the star moving off the old one."""
    _mark_base_url_set_via_env(monkeypatch)
    stub_llm_endpoint(monkeypatch, {"data": [{"id": "llama3"}, {"id": "mistral"}]})
    local_app.get(
        f"{API}/settings/agent-models", params={"refresh": "true"}
    )  # bootstraps llama3 as default
    local_app.patch(
        f"{API}/settings/agent-models", json={"id": "mistral", "enabled": True}
    )

    stub_llm_endpoint(monkeypatch, {"data": [{"id": "llama3"}]})
    local_app.get(f"{API}/settings/agent-models", params={"refresh": "true"})

    res = local_app.patch(
        f"{API}/settings/agent-models", json={"id": "mistral", "default": True}
    )

    assert res.status_code == 200, res.text
    models = _by_id(res.json())
    assert models["mistral"]["default"] is True
    assert models["llama3"]["default"] is False
    listed = _by_id(
        local_app.get(f"{API}/settings/agent-models", params={"refresh": "true"}).json()
    )
    assert listed["mistral"]["available"] is False


# --- base URL change, availability, failed fetch ----------------------------


def test_base_url_change_clears_models_then_rebootstraps(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mark_base_url_set_via_env(monkeypatch)
    stub_llm_endpoint(monkeypatch, {"data": [{"id": "llama3"}]})
    local_app.get(
        f"{API}/settings/agent-models", params={"refresh": "true"}
    )  # bootstraps llama3 as default

    calls = stub_llm_endpoint(monkeypatch, {"data": [{"id": "gpt-x"}, {"id": "gpt-y"}]})
    put_res = local_app.put(
        f"{API}/settings/agent-llm", json={"base_url": "http://new-proxy/v1"}
    )
    assert put_res.status_code == 200, put_res.text

    # The save's sync re-bootstraps the wiped table with the one probe.
    assert calls["probes"] == ["gpt-x"]

    res = local_app.get(f"{API}/settings/agent-models", params={"refresh": "true"})
    models = _by_id(res.json())
    assert "llama3" not in models
    assert models["gpt-x"]["default"] is True
    assert models["gpt-x"]["enabled"] is True
    assert models["gpt-x"]["probe_status"] == "ok"
    assert models["gpt-y"]["enabled"] is False


def test_base_url_change_is_a_single_commit(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The setting write and the curated-model wipe land in one commit, so a
    failure between them (a crash, a lost connection) cannot save the new
    URL while leaving the old provider's rows in place."""
    _mark_base_url_set_via_env(monkeypatch)
    stub_llm_endpoint(monkeypatch, {"data": [{"id": "llama3"}]})
    local_app.get(
        f"{API}/settings/agent-models", params={"refresh": "true"}
    )  # bootstraps llama3 as default

    from sqlalchemy.orm import Session as OrmSession

    commits = {"n": 0}
    original_commit = OrmSession.commit

    def counting_commit(self: OrmSession) -> None:
        commits["n"] += 1
        original_commit(self)

    monkeypatch.setattr(OrmSession, "commit", counting_commit)
    with new_session() as db:
        llm.save_connection(db, {"base_url": "http://new-proxy/v1"})

    assert commits["n"] == 1


def test_refresh_marks_a_vanished_enabled_model_unavailable(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mark_base_url_set_via_env(monkeypatch)
    stub_llm_endpoint(monkeypatch, {"data": [{"id": "llama3"}, {"id": "mistral"}]})
    local_app.get(
        f"{API}/settings/agent-models", params={"refresh": "true"}
    )  # bootstraps llama3 as default
    local_app.patch(
        f"{API}/settings/agent-models", json={"id": "mistral", "enabled": True}
    )

    stub_llm_endpoint(monkeypatch, {"data": [{"id": "llama3"}]})
    res = local_app.get(f"{API}/settings/agent-models", params={"refresh": "true"})

    models = _by_id(res.json())
    assert models["mistral"]["available"] is False
    assert models["mistral"]["enabled"] is True

    disable_res = local_app.patch(
        f"{API}/settings/agent-models", json={"id": "mistral", "enabled": False}
    )
    assert disable_res.status_code == 200, disable_res.text
    assert "mistral" not in _by_id(disable_res.json())


def test_failed_fetch_reports_error_and_keeps_enabled_models_available(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mark_base_url_set_via_env(monkeypatch)
    stub_llm_endpoint(monkeypatch, {"data": [{"id": "llama3"}]})
    local_app.get(
        f"{API}/settings/agent-models", params={"refresh": "true"}
    )  # bootstraps llama3 as default

    stub_llm_endpoint(monkeypatch)
    res = local_app.get(f"{API}/settings/agent-models", params={"refresh": "true"})

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["error"] is not None
    assert "Could not list models from the endpoint" in body["error"]
    models = _by_id(body)
    assert models["llama3"]["available"] is True


# --- connection test ---------------------------------------------------------

TEST_URL = f"{API}/settings/agent-llm/test"
TWO_MODELS = {"data": [{"id": "alpha"}, {"id": "beta"}]}


def _test(client: TestClient, **body: str | None) -> dict:
    res = client.post(TEST_URL, json=body)
    assert res.status_code == 200, res.text
    return res.json()


def test_connection_test_unreachable_on_transport_error(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_llm_endpoint(monkeypatch, None)

    body = _test(local_app, base_url="http://x/v1", api_key="sk-a")

    assert body["outcome"] == "unreachable"
    assert body["status_code"] is None
    assert body["message"] == "ConnectError"


@pytest.mark.parametrize("status", [400, 404, 500])
def test_connection_test_unreachable_on_another_status(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    stub_llm_endpoint(
        monkeypatch,
        {"error": {"message": "ChatGPT API error"}},
        models_status=status,
    )

    body = _test(local_app, base_url="http://x/v1", api_key="sk-a")

    assert body["outcome"] == "unreachable"
    assert body["status_code"] == status
    assert body["message"] == "ChatGPT API error"


@pytest.mark.parametrize("status", [401, 403])
def test_connection_test_key_rejected_on_models(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    stub_llm_endpoint(
        monkeypatch, {"error": {"message": "bad key"}}, models_status=status
    )

    body = _test(local_app, base_url="http://x/v1", api_key="sk-a")

    assert body["outcome"] == "key_rejected"
    assert body["status_code"] == status
    assert body["message"] == "bad key"


def test_connection_test_redacts_a_key_echoed_by_the_provider(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_llm_endpoint(
        monkeypatch,
        {"error": {"message": "Invalid token sk-secret-123"}},
        models_status=401,
    )

    body = _test(local_app, base_url="http://x/v1", api_key="sk-secret-123")

    assert body["outcome"] == "key_rejected"
    assert "sk-secret-123" not in str(body)
    assert body["message"] == "Invalid token ***"


def test_connection_test_ok_with_count(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_llm_endpoint(monkeypatch, TWO_MODELS)

    body = _test(local_app, base_url="http://x/v1", api_key="sk-a")

    assert body == {
        "outcome": "ok",
        "model_count": 2,
        "status_code": None,
        "message": None,
    }


def test_connection_test_ok_on_an_empty_listing(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = stub_llm_endpoint(monkeypatch, {"data": []})

    body = _test(local_app, base_url="http://x/v1", api_key="sk-a")

    assert body["outcome"] == "ok"
    assert body["model_count"] == 0
    assert calls["probes"] == []


def test_connection_test_blank_fields_fall_back_to_the_saved_values(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    local_app.put(f"{API}/settings/agent-llm", json={"api_key": "sk-saved"})
    calls = stub_llm_endpoint(monkeypatch, TWO_MODELS)

    _test(local_app, api_key="  ")
    _test(local_app, api_key="sk-typed")

    assert calls["auth"] == ["Bearer sk-saved", "Bearer sk-typed"]


def test_connection_test_never_probes_an_unlisted_starred_default(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    with new_session() as db:
        seed_agent_models(db, "gone", default="gone")
    calls = stub_llm_endpoint(monkeypatch, TWO_MODELS, probes={"alpha": "refused"})

    body = _test(local_app, base_url="http://x/v1", api_key="sk-a")

    assert calls["probes"] == []
    assert body["outcome"] == "ok"
    assert body["model_count"] == 2


def test_connection_test_has_no_side_effects(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_llm_endpoint(monkeypatch, TWO_MODELS)
    with new_session() as db:
        before = (
            runtime_settings.get_value(db, runtime_settings.KEY_BASE_URL),
            runtime_settings.get_value(db, runtime_settings.KEY_API_KEY),
        )

    _test(local_app, base_url="http://other/v1", api_key="sk-new")

    with new_session() as db:
        assert db.query(AgentModel).count() == 0
        assert (
            runtime_settings.get_value(db, runtime_settings.KEY_BASE_URL),
            runtime_settings.get_value(db, runtime_settings.KEY_API_KEY),
        ) == before


def test_connection_test_leaves_curated_rows_and_probe_columns(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    with new_session() as db:
        seed_agent_models(db, "alpha")
    stub_llm_endpoint(monkeypatch, TWO_MODELS)

    _test(local_app, base_url="http://x/v1", api_key="sk-a")

    with new_session() as db:
        row = db.get(AgentModel, "alpha")
        assert row is not None
        assert row.probe_status is None
        assert row.probe_checked_at is None
        assert db.query(AgentModel).count() == 1


def test_connection_test_response_never_carries_the_key(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_llm_endpoint(
        monkeypatch, {"error": {"message": "bad key sk-secret"}}, models_status=401
    )

    res = local_app.post(TEST_URL, json={"api_key": "sk-secret"})

    assert "sk-secret" not in res.text


def test_put_attaches_the_test_and_still_saves_on_a_failing_provider(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_llm_endpoint(monkeypatch, None)

    res = local_app.put(
        f"{API}/settings/agent-llm",
        json={"base_url": "http://x/v1", "api_key": "sk-secret"},
    )

    assert res.status_code == 200, res.text
    assert res.json()["test"]["outcome"] == "unreachable"
    assert "sk-secret" not in res.text
    got = local_app.get(f"{API}/settings/agent-llm").json()
    assert got["base_url"] == "http://x/v1"
    assert got["has_api_key"] is True
    assert "test" not in got


def test_put_without_a_resolved_connection_has_no_test(
    local_app: TestClient,
) -> None:
    res = local_app.put(f"{API}/settings/agent-llm", json={"base_url": None})

    assert res.json()["test"] is None


def _probe_columns(model_id: str) -> tuple:
    with new_session() as db:
        row = db.get(AgentModel, model_id)
        assert row is not None
        return row.probe_status, row.probe_message, row.probe_checked_at


def test_put_with_a_new_key_reprobes_the_starred_default(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mark_base_url_set_via_env(monkeypatch)
    with new_session() as db:
        seed_agent_models(db, "gone", default="gone")
    calls = stub_llm_endpoint(monkeypatch, TWO_MODELS)

    res = local_app.put(f"{API}/settings/agent-llm", json={"api_key": "sk-new"})

    assert res.status_code == 200, res.text
    assert calls["probes"] == ["gone"]
    status, _, checked_at = _probe_columns("gone")
    assert status == "ok"
    assert checked_at is not None
    test = res.json()["test"]
    assert test["outcome"] == "ok"
    assert test["model_count"] == 2


def test_put_with_a_new_key_still_saves_when_the_reprobe_is_refused(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mark_base_url_set_via_env(monkeypatch)
    with new_session() as db:
        seed_agent_models(db, "gone", default="gone")
    stub_llm_endpoint(monkeypatch, TWO_MODELS, probes={"gone": "no access"})

    res = local_app.put(f"{API}/settings/agent-llm", json={"api_key": "sk-new"})

    assert res.status_code == 200, res.text
    assert res.json()["has_api_key"] is True
    status, message, _ = _probe_columns("gone")
    assert status == "refused"
    assert message == "no access"


@pytest.mark.parametrize(
    "update", [{"api_key": "sk-same"}, {"decision_model": "jev-1"}]
)
def test_put_without_a_key_change_still_reprobes_the_default(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch, update: dict
) -> None:
    _mark_base_url_set_via_env(monkeypatch)
    local_app.put(f"{API}/settings/agent-llm", json={"api_key": "sk-same"})
    with new_session() as db:
        seed_agent_models(db, "gone", default="gone")
    calls = stub_llm_endpoint(monkeypatch, TWO_MODELS)

    res = local_app.put(f"{API}/settings/agent-llm", json=update)

    assert res.status_code == 200, res.text
    assert calls["probes"] == ["gone"]
    assert _probe_columns("gone")[0] == "ok"


def test_put_with_a_new_key_and_no_starred_model_does_not_probe(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mark_base_url_set_via_env(monkeypatch)
    calls = stub_llm_endpoint(monkeypatch, {"data": []})

    res = local_app.put(f"{API}/settings/agent-llm", json={"api_key": "sk-new"})

    assert res.status_code == 200, res.text
    assert calls["probes"] == []


def test_put_with_a_new_base_url_and_key_wipes_rows_and_does_not_probe(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mark_base_url_set_via_env(monkeypatch)
    with new_session() as db:
        seed_agent_models(db, "gone", default="gone")
    calls = stub_llm_endpoint(monkeypatch, {"data": []})

    res = local_app.put(
        f"{API}/settings/agent-llm",
        json={"base_url": "http://new-proxy/v1", "api_key": "sk-new"},
    )

    assert res.status_code == 200, res.text
    assert calls["probes"] == []
    with new_session() as db:
        assert db.query(AgentModel).count() == 0


def test_put_attaches_a_key_rejected_test(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_llm_endpoint(monkeypatch, {"error": {"message": "bad key"}}, models_status=401)

    res = local_app.put(
        f"{API}/settings/agent-llm",
        json={"base_url": "http://x/v1", "api_key": "sk-a"},
    )

    assert res.status_code == 200, res.text
    test = res.json()["test"]
    assert test["outcome"] == "key_rejected"
    assert test["status_code"] == 401


def test_router_present_in_server_mode() -> None:
    app = create_app(
        Settings(mode="server", database_url=POSTGRES_URL, redis_url=REDIS_URL)
    )

    assert f"{API}/settings/agent-llm" in set(app.openapi()["paths"])


# --- decision connection test ------------------------------------------------

DECISION_TEST_URL = f"{API}/settings/agent-llm/decision-test"
NOUL_ANSWER = {"answers": {"check": {"type": "noul", "noul": "0.9", "confidence": 0.8}}}


def _decision_test(client: TestClient, **body: str | None) -> dict:
    """Post the test button, naming a Decisions endpoint unless `decision_url` is
    given."""
    body.setdefault("decision_url", "http://decide/v1")
    res = client.post(DECISION_TEST_URL, json=body)
    assert res.status_code == 200, res.text
    return res.json()


def _save(client: TestClient, **body: str | None) -> None:
    assert client.put(f"{API}/settings/agent-llm", json=body).status_code == 200


def test_decision_test_ok_posts_the_given_url_model_and_key(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = stub_decision_post(monkeypatch, NOUL_ANSWER)

    body = _decision_test(
        local_app,
        decision_url="http://decide/v1",
        decision_api_key="sk-d",
        decision_model="jev-1",
    )

    assert body == {"outcome": "ok", "status_code": None, "message": None}
    assert calls["url"] == "http://decide/v1"
    assert calls["auth"] == "Bearer sk-d"
    assert calls["body"] == {
        "model": "jev-1",
        "state": "Connection test.",
        "questions": {
            "check": {"type": "noul", "instructions": "Is this a connection test?"}
        },
    }


def test_decision_test_without_a_url_sends_one_chat_completion_for_the_model(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _save(local_app, base_url="http://proxy/v1", api_key="sk-chat")
    calls = stub_llm_endpoint(monkeypatch, {"data": []})

    body = _decision_test(local_app, decision_url=None, decision_model="jev-1")

    assert body == {"outcome": "ok", "status_code": None, "message": None}
    assert calls["probes"] == ["jev-1"]
    assert calls["auth"] == ["Bearer sk-chat"]


def test_decision_test_without_a_url_key_rejected_on_401(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _save(local_app, base_url="http://proxy/v1", api_key="sk-chat")
    stub_llm_endpoint(
        monkeypatch,
        {"data": []},
        {"jev-1": '{"error": {"message": "bad key sk-chat"}}'},
        probe_status=401,
    )

    body = _decision_test(local_app, decision_url=None, decision_model="jev-1")

    assert body["outcome"] == "key_rejected"
    assert body["status_code"] == 401
    assert "sk-chat" not in body["message"]


def test_decision_test_without_a_url_unreachable_on_transport_error(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_llm_endpoint(monkeypatch, None)

    body = _decision_test(local_app, decision_url=None, decision_model="jev-1")

    assert body["outcome"] == "unreachable"
    assert body["status_code"] is None


def test_decision_test_blank_fields_use_the_saved_values(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _save(
        local_app,
        decision_url="http://saved/v1",
        decision_api_key="sk-saved",
        decision_model="jev-1",
    )
    calls = stub_decision_post(monkeypatch, NOUL_ANSWER)

    body = _decision_test(local_app, decision_url=" ", decision_api_key="")

    assert body["outcome"] == "ok"
    assert calls["url"] == "http://saved/v1"
    assert calls["auth"] == "Bearer sk-saved"
    assert calls["body"]["model"] == "jev-1"


def test_decision_test_sends_the_chat_key_to_the_chat_host(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _save(
        local_app,
        base_url="http://proxy/v1",
        api_key="sk-chat",
        decision_model="jev-1",
    )
    calls = stub_decision_post(monkeypatch, NOUL_ANSWER)

    _decision_test(local_app, decision_url="http://proxy/decide")

    assert calls["auth"] == "Bearer sk-chat"


def test_decision_test_sends_no_key_to_another_host(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _save(
        local_app,
        base_url="http://proxy/v1",
        api_key="sk-chat",
        decision_model="jev-1",
    )
    calls = stub_decision_post(monkeypatch, NOUL_ANSWER)

    _decision_test(local_app, decision_url="http://elsewhere/decide")

    assert calls["auth"] is None


def test_decision_test_key_rejected_on_401(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_decision_post(monkeypatch, {"error": {"message": "bad key"}}, status=401)

    body = _decision_test(local_app, decision_model="jev-1")

    assert body["outcome"] == "key_rejected"
    assert body["status_code"] == 401


def test_decision_test_unreachable_carries_the_provider_sentence(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_decision_post(
        monkeypatch, {"error": {"message": "model exploded"}}, status=500
    )

    body = _decision_test(local_app, decision_model="jev-1")

    assert body["outcome"] == "unreachable"
    assert body["status_code"] == 500
    assert body["message"] == "model exploded"


def test_decision_test_unreachable_on_transport_error(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_decision_post(monkeypatch, None)

    body = _decision_test(local_app, decision_model="jev-1")

    assert body["outcome"] == "unreachable"
    assert body["status_code"] is None
    assert body["message"] == "ConnectError"


@pytest.mark.parametrize(
    "payload",
    [
        {"ok": True},
        {"answers": {"check": {"type": "noul", "noul": "high", "confidence": 1}}},
        {"answers": {"check": {"type": "text", "noul": 1, "confidence": 1}}},
        {"answers": {"check": {"type": "noul", "noul": 1}}},
        {"answers": {"check": {"type": "noul", "noul": 10**400, "confidence": 1}}},
    ],
)
def test_decision_test_unparseable_on_a_body_without_a_noul_answer(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch, payload: dict
) -> None:
    stub_decision_post(monkeypatch, payload)

    body = _decision_test(local_app, decision_model="jev-1")

    assert body["outcome"] == "unparseable"
    assert body["message"] == "The endpoint did not return a decision answer"


def test_decision_test_unparseable_on_a_non_json_2xx_body(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_decision_post(monkeypatch, {}, raw_body="<html>not json</html>")

    body = _decision_test(local_app, decision_model="jev-1")

    assert body["outcome"] == "unparseable"
    assert body["message"] == "The endpoint did not return a decision answer"


def test_decision_test_without_a_model_is_unprocessable(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = stub_decision_post(monkeypatch, NOUL_ANSWER)

    res = local_app.post(DECISION_TEST_URL, json={})

    assert res.status_code == 422
    assert "decision model" in res.text
    assert calls["url"] is None


def test_decision_test_redacts_an_echoed_key(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_decision_post(
        monkeypatch, {"error": {"message": "bad key sk-secret-1"}}, status=500
    )

    body = _decision_test(
        local_app, decision_api_key="sk-secret-1", decision_model="jev-1"
    )

    assert "sk-secret-1" not in body["message"]
    assert "***" in body["message"]

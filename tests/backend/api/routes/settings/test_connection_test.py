"""The assistant connection test route, against the in-process `fakellm_endpoint`."""

import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.database import new_session
from pypsa_app.backend.main import create_app
from pypsa_app.backend.models import AgentModel
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.settings import Settings
from tests.backend.api.routes.settings.helpers import API
from tests.support.agent_llm import seed_agent_models
from tests.support.fakes.fakellm_endpoint import FakeEndpoint
from tests.support.settings import BUCKET_SETTINGS

# Nothing listens on port 1, so a connection to it is refused.
UNREACHABLE_URL = "http://127.0.0.1:1/v1"


POSTGRES_URL = "postgresql+psycopg2://u:p@localhost:5432/db"


REDIS_URL = "redis://localhost:6379/0"


# --- connection test ---------------------------------------------------------


TEST_URL = f"{API}/settings/agent-llm/test"


TWO_MODELS = [{"id": "alpha"}, {"id": "beta"}]


def _test(client: TestClient, **body: str | None) -> dict:
    res = client.post(TEST_URL, json=body)
    assert res.status_code == 200, res.text
    return res.json()


def test_connection_test_unreachable_on_transport_error(local_app: TestClient) -> None:
    body = _test(local_app, base_url=UNREACHABLE_URL, api_key="sk-a")

    assert body["outcome"] == "unreachable"
    assert body["status_code"] is None
    assert body["message"] == "ConnectError"


@pytest.mark.parametrize("status", [400, 404, 500])
def test_connection_test_unreachable_on_another_status(
    local_app: TestClient, endpoint: FakeEndpoint, status: int
) -> None:
    endpoint.models_error = "ChatGPT API error"
    endpoint.models_status = status

    body = _test(local_app, base_url=endpoint.url, api_key="sk-a")

    assert body["outcome"] == "unreachable"
    assert body["status_code"] == status
    assert body["message"] == "ChatGPT API error"


def test_connection_test_labels_a_bodyless_failure_with_its_status(
    local_app: TestClient, endpoint: FakeEndpoint
) -> None:
    endpoint.models_status = 500

    body = _test(local_app, base_url=endpoint.url, api_key="sk-a")

    assert body["outcome"] == "unreachable"
    assert body["status_code"] == 500
    assert body["message"] == "HTTP 500"


@pytest.mark.parametrize("status", [401, 403])
def test_connection_test_key_rejected_on_models(
    local_app: TestClient, endpoint: FakeEndpoint, status: int
) -> None:
    endpoint.models_error = "bad key"
    endpoint.models_status = status

    body = _test(local_app, base_url=endpoint.url, api_key="sk-a")

    assert body["outcome"] == "key_rejected"
    assert body["status_code"] == status
    assert body["message"] == "bad key"


def test_connection_test_redacts_a_key_echoed_by_the_provider(
    local_app: TestClient, endpoint: FakeEndpoint
) -> None:
    endpoint.models_error = "Invalid token sk-secret-123"
    endpoint.models_status = 401

    body = _test(local_app, base_url=endpoint.url, api_key="sk-secret-123")

    assert body["outcome"] == "key_rejected"
    assert "sk-secret-123" not in str(body)
    assert body["message"] == "Invalid token ***"


def test_connection_test_ok_with_count(
    local_app: TestClient, endpoint: FakeEndpoint
) -> None:
    endpoint.models = TWO_MODELS

    body = _test(local_app, base_url=endpoint.url, api_key="sk-a")

    assert body == {
        "outcome": "ok",
        "model_count": 2,
        "status_code": None,
        "message": None,
    }


def test_connection_test_ok_on_an_empty_listing(
    local_app: TestClient, endpoint: FakeEndpoint
) -> None:
    endpoint.models = []
    calls = endpoint.calls

    body = _test(local_app, base_url=endpoint.url, api_key="sk-a")

    assert body["outcome"] == "ok"
    assert body["model_count"] == 0
    assert calls["probes"] == []


def test_connection_test_blank_fields_fall_back_to_the_saved_values(
    local_app: TestClient, endpoint: FakeEndpoint
) -> None:
    local_app.put(
        f"{API}/settings/agent-llm",
        json={"base_url": endpoint.url, "api_key": "sk-saved"},
    )
    endpoint.calls["auth"].clear()
    endpoint.models = TWO_MODELS
    calls = endpoint.calls

    _test(local_app, api_key="  ")
    _test(local_app, api_key="sk-typed")

    assert calls["auth"] == ["Bearer sk-saved", "Bearer sk-typed"]


def test_connection_test_never_probes_an_unlisted_starred_default(
    local_app: TestClient, endpoint: FakeEndpoint
) -> None:
    with new_session() as db:
        seed_agent_models(db, "gone", default="gone")
    endpoint.models = TWO_MODELS
    endpoint.probes = {"alpha": "refused"}
    calls = endpoint.calls

    body = _test(local_app, base_url=endpoint.url, api_key="sk-a")

    assert calls["probes"] == []
    assert body["outcome"] == "ok"
    assert body["model_count"] == 2


def test_connection_test_has_no_side_effects(
    local_app: TestClient, endpoint: FakeEndpoint
) -> None:
    endpoint.models = TWO_MODELS
    with new_session() as db:
        before = (
            runtime_settings.load_overrides(db).get("agent_llm_base_url"),
            runtime_settings.load_overrides(db).get("agent_llm_api_key"),
        )

    _test(local_app, base_url=endpoint.url, api_key="sk-new")

    with new_session() as db:
        assert db.query(AgentModel).count() == 0
        assert (
            runtime_settings.load_overrides(db).get("agent_llm_base_url"),
            runtime_settings.load_overrides(db).get("agent_llm_api_key"),
        ) == before


def test_connection_test_leaves_curated_rows_and_probe_columns(
    local_app: TestClient, endpoint: FakeEndpoint
) -> None:
    with new_session() as db:
        seed_agent_models(db, "alpha")
    endpoint.models = TWO_MODELS

    _test(local_app, base_url=endpoint.url, api_key="sk-a")

    with new_session() as db:
        row = db.get(AgentModel, "alpha")
        assert row is not None
        assert row.probe_status is None
        assert row.probe_checked_at is None
        assert db.query(AgentModel).count() == 1


def test_connection_test_response_never_carries_the_key(
    local_app: TestClient, endpoint: FakeEndpoint
) -> None:
    endpoint.models_error = "bad key sk-secret"
    endpoint.models_status = 401

    res = local_app.post(
        TEST_URL, json={"base_url": endpoint.url, "api_key": "sk-secret"}
    )

    assert "sk-secret" not in res.text


def test_put_attaches_the_test_and_still_saves_on_a_failing_provider(
    local_app: TestClient,
) -> None:
    res = local_app.put(
        f"{API}/settings/agent-llm",
        json={"base_url": UNREACHABLE_URL, "api_key": "sk-secret"},
    )

    assert res.status_code == 200, res.text
    assert res.json()["test"]["outcome"] == "unreachable"
    assert "sk-secret" not in res.text
    got = local_app.get(f"{API}/settings/agent-llm").json()
    assert got["base_url"] == UNREACHABLE_URL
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
    env_app: TestClient, endpoint: FakeEndpoint
) -> None:
    with new_session() as db:
        seed_agent_models(db, "gone", default="gone")
    endpoint.models = TWO_MODELS
    calls = endpoint.calls

    res = env_app.put(f"{API}/settings/agent-llm", json={"api_key": "sk-new"})

    assert res.status_code == 200, res.text
    assert calls["probes"] == ["gone"]
    status, _, checked_at = _probe_columns("gone")
    assert status == "ok"
    assert checked_at is not None
    test = res.json()["test"]
    assert test["outcome"] == "ok"
    assert test["model_count"] == 2


def test_put_with_a_new_key_still_saves_when_the_reprobe_is_refused(
    env_app: TestClient, endpoint: FakeEndpoint
) -> None:
    with new_session() as db:
        seed_agent_models(db, "gone", default="gone")
    endpoint.models = TWO_MODELS
    endpoint.probes = {"gone": "no access"}

    res = env_app.put(f"{API}/settings/agent-llm", json={"api_key": "sk-new"})

    assert res.status_code == 200, res.text
    assert res.json()["has_api_key"] is True
    status, message, _ = _probe_columns("gone")
    assert status == "refused"
    assert message == "no access"


@pytest.mark.parametrize("update", [{"api_key": "sk-same"}, {}])
def test_put_without_a_key_change_still_reprobes_the_default(
    env_app: TestClient, endpoint: FakeEndpoint, update: dict
) -> None:
    env_app.put(f"{API}/settings/agent-llm", json={"api_key": "sk-same"})
    with new_session() as db:
        seed_agent_models(db, "gone", default="gone")
    endpoint.models = TWO_MODELS
    calls = endpoint.calls

    res = env_app.put(f"{API}/settings/agent-llm", json=update)

    assert res.status_code == 200, res.text
    assert calls["probes"] == ["gone"]
    assert _probe_columns("gone")[0] == "ok"


def test_put_with_a_new_key_and_no_starred_model_does_not_probe(
    env_app: TestClient, endpoint: FakeEndpoint
) -> None:
    endpoint.models = []
    calls = endpoint.calls

    res = env_app.put(f"{API}/settings/agent-llm", json={"api_key": "sk-new"})

    assert res.status_code == 200, res.text
    assert calls["probes"] == []


def test_put_with_a_new_base_url_and_key_wipes_rows_and_does_not_probe(
    local_app: TestClient, endpoint: FakeEndpoint
) -> None:
    with new_session() as db:
        seed_agent_models(db, "gone", default="gone")
    endpoint.models = []
    calls = endpoint.calls

    res = local_app.put(
        f"{API}/settings/agent-llm",
        json={"base_url": endpoint.other_url, "api_key": "sk-new"},
    )

    assert res.status_code == 200, res.text
    assert calls["probes"] == []
    with new_session() as db:
        assert db.query(AgentModel).count() == 0


def test_put_attaches_a_key_rejected_test(
    local_app: TestClient, endpoint: FakeEndpoint
) -> None:
    endpoint.models_error = "bad key"
    endpoint.models_status = 401

    res = local_app.put(
        f"{API}/settings/agent-llm",
        json={"base_url": endpoint.url, "api_key": "sk-a"},
    )

    assert res.status_code == 200, res.text
    test = res.json()["test"]
    assert test["outcome"] == "key_rejected"
    assert test["status_code"] == 401


def test_router_present_in_server_mode() -> None:
    app = create_app(
        Settings(
            mode="server",
            **BUCKET_SETTINGS,
            database_url=POSTGRES_URL,
            redis_url=REDIS_URL,
        )
    )

    assert f"{API}/settings/agent-llm" in set(app.openapi()["paths"])

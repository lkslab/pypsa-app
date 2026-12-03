"""The chat connection: resolve, save, test and boot-sync, over `fakellm_endpoint`."""

import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.settings import AgentLLMSettingsUpdate
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.llm import (
    agent_capability,
    agent_models,
    connection_settings,
    llm_settings,
    resolve_connection,
    save_and_test,
    save_connection,
    save_llm_settings,
    sync_on_boot,
)
from tests.support.agent_llm import seed_agent_models
from tests.support.fakes.fakellm import MODEL_ID
from tests.support.fakes.fakellm_endpoint import FakeEndpoint
from tests.support.settings import settings_override


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    return {"mode": "server"}


def test_nothing_resolves_on_an_unconfigured_instance(db: Session) -> None:
    assert resolve_connection(db) is None


@pytest.mark.parametrize(
    "settings_overrides", [{"mode": "local", "agent_llm_api_key": "sk-env"}]
)
def test_local_mode_resolves_the_env_key_and_a_save_is_refused(db: Session) -> None:
    connection = resolve_connection(db)
    assert connection is not None
    assert connection.api_key == "sk-env"

    with pytest.raises(UnprocessableError, match="agent_llm_api_key"):
        save_connection(db, {"api_key": "sk-saved"}, actor="test")

    connection = resolve_connection(db)
    assert connection is not None
    assert connection.api_key == "sk-env"


def test_save_and_resolve_round_trip_with_the_key_masked(db: Session) -> None:
    save_connection(
        db, {"base_url": "http://host/v1", "api_key": "sk-secret"}, actor="test"
    )

    connection = resolve_connection(db)
    base_url, has_api_key, configured = connection_settings(db)
    shown = llm_settings(db)

    assert connection is not None
    assert (connection.base_url, connection.api_key) == ("http://host/v1", "sk-secret")
    assert (base_url, has_api_key, configured) == ("http://host/v1", True, False)
    assert shown.has_api_key is True
    assert "sk-secret" not in shown.model_dump_json()


def test_a_blank_value_clears_the_override(db: Session) -> None:
    save_connection(db, {"api_key": "sk-secret"}, actor="test")

    save_connection(db, {"api_key": ""}, actor="test")

    assert resolve_connection(db) is None
    assert runtime_settings.load_overrides(db).get("agent_llm_api_key") is None


def test_save_and_test_reports_ok(db: Session, fakellm_endpoint: FakeEndpoint) -> None:
    fakellm_endpoint.models = [{"id": MODEL_ID}, {"id": "other"}]

    result = save_and_test(
        db, {"base_url": fakellm_endpoint.url, "api_key": "sk-test"}, actor="test"
    )

    assert result is not None
    assert (result.outcome, result.model_count) == ("ok", 2)
    assert agent_capability(db).models == [MODEL_ID]


def test_save_and_test_reports_the_label_of_a_refused_key(
    db: Session, fakellm_endpoint: FakeEndpoint
) -> None:
    fakellm_endpoint.models_status = 401
    fakellm_endpoint.models_error = "bad key"

    result = save_and_test(
        db, {"base_url": fakellm_endpoint.url, "api_key": "sk-bad"}, actor="test"
    )

    assert result is not None
    assert result.outcome == "key_rejected"
    assert result.message == "bad key"
    assert resolve_connection(db) is not None


def test_save_and_test_is_none_without_a_connection(db: Session) -> None:
    assert save_and_test(db, {}, actor="test") is None


def test_save_llm_settings_answers_with_the_settings_and_the_test(
    db: Session, fakellm_endpoint: FakeEndpoint
) -> None:
    body = AgentLLMSettingsUpdate(base_url=fakellm_endpoint.url, api_key="sk-test")

    saved = save_llm_settings(db, body, actor="test")

    assert saved.base_url == fakellm_endpoint.url
    assert saved.has_api_key is True
    assert saved.configured is True
    assert saved.test is not None
    assert saved.test.outcome == "ok"


def test_sync_on_boot_seeds_from_settings(
    db: Session, fakellm_endpoint: FakeEndpoint
) -> None:
    settings_override(agent_llm_base_url=fakellm_endpoint.url)
    assert agent_capability(db).state == "unconfigured"

    sync_on_boot(db)

    capability = agent_capability(db)
    assert capability.state == "ready"
    assert capability.models == [MODEL_ID]


def test_sync_on_boot_leaves_a_seeded_catalogue_alone(
    db: Session, fakellm_endpoint: FakeEndpoint
) -> None:
    settings_override(agent_llm_base_url=fakellm_endpoint.url)
    seed_agent_models(db, "kept")

    sync_on_boot(db)

    assert agent_capability(db).models == ["kept"]
    assert fakellm_endpoint.calls["n"] == 0


def test_agent_capability_reflects_a_saved_connection(
    db: Session, fakellm_endpoint: FakeEndpoint
) -> None:
    assert agent_capability(db).state == "unconfigured"

    save_and_test(
        db, {"base_url": fakellm_endpoint.url, "api_key": "sk-test"}, actor="test"
    )

    assert agent_capability(db).state == "ready"


def test_agent_models_refresh_merges_the_endpoint_listing(
    db: Session, fakellm_endpoint: FakeEndpoint
) -> None:
    fakellm_endpoint.models = [{"id": MODEL_ID}, {"id": "extra"}]
    save_connection(
        db, {"base_url": fakellm_endpoint.url, "api_key": "sk-test"}, actor="test"
    )

    response = agent_models(db, refresh=True)

    by_id = {m.id: m for m in response.models}
    assert by_id[MODEL_ID].enabled is True
    assert by_id["extra"].enabled is False
    assert response.error is None


def test_agent_models_refresh_reports_a_refused_listing(
    db: Session, fakellm_endpoint: FakeEndpoint
) -> None:
    fakellm_endpoint.models_status = 401
    fakellm_endpoint.models_error = "bad key"
    save_connection(
        db, {"base_url": fakellm_endpoint.url, "api_key": "sk-bad"}, actor="test"
    )

    response = agent_models(db, refresh=True)

    assert response.models == []
    assert response.error is not None
    assert "401" in response.error


def test_agent_models_refresh_without_a_connection_is_empty(db: Session) -> None:
    response = agent_models(db, refresh=True)

    assert (response.models, response.error) == ([], None)

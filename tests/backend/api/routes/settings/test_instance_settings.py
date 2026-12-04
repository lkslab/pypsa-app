"""The generic admin settings routes: list, write and reset one field."""

import logging

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes import settings as settings_routes
from pypsa_app.backend.models import RuntimeSetting, UserRole
from pypsa_app.backend.services.access.audit import AUDIT_LOGGER
from pypsa_app.backend.settings import FIELD_CATEGORIES
from tests.support.settings import settings_override
from tests.support.users import add_user, anonymous, authenticate_as

URL = "/settings/instance"
LOCAL_URL = "/api/v1/settings/instance"


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    return {"mode": "server"}


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((settings_routes.router, "/settings"),)


@pytest.fixture
def client(app: FastAPI, db) -> TestClient:
    authenticate_as(app, add_user(db, role=UserRole.ADMIN))
    return TestClient(app)


def _field(client: TestClient, name: str) -> dict:
    body = client.get(URL).json()
    return next(f for f in body["fields"] if f["name"] == name)


class TestList:
    def test_secret_value_and_default_are_hidden(self, client: TestClient) -> None:
        assert client.put(f"{URL}/agent_llm_api_key", json={"value": "sk-1"}).is_success

        field = _field(client, "agent_llm_api_key")

        assert field["is_set"] is True
        assert field["value"] is None
        assert field["default"] is None
        assert "sk-1" not in client.get(URL).text

    def test_secret_unset_reports_not_set(self, client: TestClient) -> None:
        assert _field(client, "agent_llm_api_key")["is_set"] is False

    def test_reports_source_class_and_lock(self, client: TestClient) -> None:
        settings_override(map_style_url="https://x.example/style")
        client.put(f"{URL}/agent_dryrun_timeout", json={"value": 120})

        pinned = _field(client, "map_style_url")
        overridden = _field(client, "agent_dryrun_timeout")
        default = _field(client, "default_model")
        boot = _field(client, "record_cache_size")

        assert (pinned["source"], pinned["locked"]) == ("env", True)
        assert (overridden["source"], overridden["locked"]) == ("override", False)
        assert overridden["value"] == 120
        assert overridden["editable"] == "live"
        assert (default["source"], default["locked"]) == ("default", False)
        assert (boot["editable"], boot["locked"]) == ("boot", True)

    def test_categories_follow_the_fields(self, client: TestClient) -> None:
        body = client.get(URL).json()

        assert body["categories"]
        assert {f["category"] for f in body["fields"]} <= set(body["categories"])
        assert body["categories"] == [
            c for c in FIELD_CATEGORIES if c in set(body["categories"])
        ]

    def test_local_mode_omits_server_only_fields(self, local_app: TestClient) -> None:
        names = {f["name"] for f in local_app.get(LOCAL_URL).json()["fields"]}

        assert "session_ttl" not in names
        assert "agent_dryrun_timeout" in names


class TestWrite:
    def test_put_stores_the_value(self, client: TestClient) -> None:
        res = client.put(f"{URL}/agent_dryrun_timeout", json={"value": 99})

        assert res.status_code == 200
        assert res.json()["source"] == "override"
        assert res.json()["value"] == 99
        assert _field(client, "agent_dryrun_timeout")["value"] == 99

    def test_restart_field_is_pending(self, client: TestClient) -> None:
        res = client.put(f"{URL}/worker_runs", json={"value": 5})

        assert res.status_code == 200
        assert res.json()["editable"] == "restart"
        assert res.json()["pending_restart"] is True

    def test_delete_returns_to_default(self, client: TestClient) -> None:
        client.put(f"{URL}/agent_dryrun_timeout", json={"value": 99})

        res = client.delete(f"{URL}/agent_dryrun_timeout")

        assert res.status_code == 200
        assert res.json()["source"] == "default"
        assert res.json()["value"] == 300

    def test_put_null_clears_the_override(self, client: TestClient) -> None:
        client.put(f"{URL}/agent_dryrun_timeout", json={"value": 99})

        res = client.put(f"{URL}/agent_dryrun_timeout", json={"value": None})

        assert res.status_code == 200
        assert res.json()["source"] == "default"

    def test_invalid_value_names_the_field(self, client: TestClient) -> None:
        res = client.put(f"{URL}/agent_dryrun_timeout", json={"value": 0})

        assert res.status_code == 422
        assert res.json()["detail"].startswith("agent_dryrun_timeout: ")
        assert "greater than" in res.json()["detail"]

    def test_pinned_field_is_refused(self, client: TestClient) -> None:
        settings_override(map_style_url="https://x.example/style")

        res = client.put(f"{URL}/map_style_url", json={"value": "https://y"})

        assert res.status_code == 422
        assert res.json()["detail"].startswith("map_style_url: ")

    def test_boot_field_is_refused(self, client: TestClient) -> None:
        res = client.put(f"{URL}/record_cache_size", json={"value": 3})

        assert res.status_code == 422
        assert res.json()["detail"].startswith("record_cache_size: ")

    @pytest.mark.parametrize("name", ["nope", "store_upstream"])
    def test_unknown_name_is_refused(self, client: TestClient, name: str) -> None:
        for res in (
            client.put(f"{URL}/{name}", json={"value": 1}),
            client.delete(f"{URL}/{name}"),
        ):
            assert res.status_code == 422
            assert res.json()["detail"] == f"{name}: unknown setting"

    def test_stale_retired_row_is_left_untouched(
        self, client: TestClient, db, caplog: pytest.LogCaptureFixture
    ) -> None:
        db.add(RuntimeSetting(key="store_upstream", value='"https://old.example.org"'))
        db.commit()

        with caplog.at_level(logging.INFO, logger=AUDIT_LOGGER):
            res = client.delete(f"{URL}/store_upstream")

        assert res.status_code == 422
        assert res.json()["detail"] == "store_upstream: unknown setting"
        assert [r.key for r in db.query(RuntimeSetting).all()] == ["store_upstream"]
        assert not [r for r in caplog.records if r.name == AUDIT_LOGGER]

    def test_out_of_scope_name_is_refused(self, local_app: TestClient) -> None:
        res = local_app.put(f"{LOCAL_URL}/session_ttl", json={"value": 5})

        assert res.status_code == 422
        assert res.json()["detail"] == "session_ttl: unknown setting"


class TestAuthorization:
    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("GET", URL),
            ("PUT", f"{URL}/agent_dryrun_timeout"),
            ("DELETE", f"{URL}/agent_dryrun_timeout"),
        ],
    )
    def test_member_gets_403_and_anonymous_401(
        self, method: str, path: str, app: FastAPI, db
    ) -> None:
        body = {"value": 5} if method == "PUT" else None
        authenticate_as(app, add_user(db))
        assert TestClient(app).request(method, path, json=body).status_code == 403

        anonymous(app)
        assert TestClient(app).request(method, path, json=body).status_code == 401

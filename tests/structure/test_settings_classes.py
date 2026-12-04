"""Every setting carries an `editable` class marker."""

import typing

import pytest

from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.settings import EDITABLE_CLASSES, FIELD_EDITABLE, Settings

BOOT = {
    "mode",
    "database_url",
    "data_dir",
    "db_reset_on_drift",
    "log_format",
    "sentry_dsn",
    "sentry_environment",
    "telemetry_level",
    "telemetry_salt",
    "record_cache_size",
}


def test_every_field_carries_an_editable_class() -> None:
    assert set(FIELD_EDITABLE) == set(Settings.model_fields)
    assert set(FIELD_EDITABLE.values()) <= set(EDITABLE_CLASSES)


def test_boot_fields_are_the_env_only_ones() -> None:
    assert {n for n, c in FIELD_EDITABLE.items() if c == "boot"} == BOOT


def test_oidc_only_and_trust_cloudflare_ip_are_live() -> None:
    assert FIELD_EDITABLE["oidc_only"] == "live"
    assert FIELD_EDITABLE["trust_cloudflare_ip"] == "live"


@pytest.mark.parametrize("marker", [None, "sometimes"])
def test_field_without_a_valid_marker_raises(
    monkeypatch: pytest.MonkeyPatch, marker: str | None
) -> None:
    field = Settings.model_fields["oidc_only"]
    extra = dict(field.json_schema_extra or {})
    if marker is None:
        extra.pop("editable")
    else:
        extra["editable"] = marker
    monkeypatch.setattr(field, "json_schema_extra", extra)
    with pytest.raises(RuntimeError, match="oidc_only"):
        settings_module._field_editable()


SECRETS = {
    "oidc_client_secret",
    "store_bucket_secret_access_key",
    "exec_host_secret",
    "agent_llm_api_key",
    "smtp_password",
    "telemetry_salt",
}


def test_secret_marker_set_is_the_expected_six() -> None:
    assert settings_module.FIELD_SECRETS == SECRETS
    assert "sentry_dsn" not in settings_module.FIELD_SECRETS
    assert "store_bucket_access_key_id" not in settings_module.FIELD_SECRETS


def test_every_field_resolves_to_a_control() -> None:
    for name in Settings.model_fields:
        control, options = settings_module.field_control(name)
        assert control in typing.get_args(settings_module.Control)
        assert (options is not None) == (control == "enumeration")
    assert settings_module.field_control("mode") == ("enumeration", ("local", "server"))
    assert settings_module.field_control("agent_llm_api_key")[0] == "secret"
    assert settings_module.field_control("telemetry_salt")[0] == "secret"
    assert settings_module.field_control("cors_origins")[0] == "list"
    assert settings_module.field_control("worker_kinds")[0] == "list"
    assert settings_module.field_control("callback_url_allowed_domains")[0] == "list"
    assert settings_module.field_control("agent_subagent_models")[0] == "json"
    assert settings_module.field_control("store_exclude")[0] == "json"
    assert settings_module.field_control("oidc_only")[0] == "boolean"
    assert settings_module.field_control("sentry_dsn")[0] == "string"
    assert settings_module.field_control("files_inline_fetch_mib")[0] == "integer"


def test_nullable_env_var_and_label() -> None:
    assert settings_module.field_nullable("agent_llm_api_key")
    assert not settings_module.field_nullable("base_url")
    assert settings_module.env_var("agent_llm_base_url") == "AGENT_LLM_BASE_URL"
    assert settings_module.field_label("agent_llm_base_url") == "Agent LLM base URL"
    assert settings_module.field_label("oidc_client_id") == "OIDC client ID"


def test_categories_follow_schema_order() -> None:
    seen: list[str] = []
    for field in Settings.model_fields.values():
        category = field.json_schema_extra.get("category")
        if category and category not in seen:
            seen.append(category)
    assert settings_module.FIELD_CATEGORIES == tuple(seen)

"""Every setting carries an `editable` class marker."""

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

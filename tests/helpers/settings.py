"""Build and install test settings."""

import pytest

from pypsa_app.backend.settings import Settings, current, install


def settings_override(**overrides: object) -> Settings:
    """Install a Settings that keeps the explicit fields of the installed one
    and applies the overrides. A validation error propagates."""
    cur = current()
    explicit = {name: getattr(cur, name) for name in cur.model_fields_set}
    instance = Settings(**(explicit | overrides))
    install(instance)
    return instance


def repatch_runs_enabled(monkeypatch: pytest.MonkeyPatch, instance: Settings) -> None:
    """Re-decide `runs_enabled` after attribute patches on a built instance.

    Server-mode test apps patch `mode`/`exec_runtime` onto a local-mode instance
    (real server Settings demand postgres), so the value fixed at construction
    is stale. Reuses the validator's rule; monkeypatch restores the old value.
    """
    stale = instance._runs_enabled
    instance.decide_runs_enabled()
    decided = instance._runs_enabled
    instance._runs_enabled = stale
    monkeypatch.setattr(instance, "_runs_enabled", decided)

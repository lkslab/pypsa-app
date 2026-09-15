"""The generated .env.example boots the server mode it declares.

Functions are imported straight from scripts.generate_settings_docs, the same
way tests/test_regenerate_migration.py imports scripts.regenerate_migration.
No subprocess, so a red assertion points at the generator, not a script exit
code.
"""

import os
import re
from pathlib import Path

import pytest

from agent.settings import AgentSettings
from pypsa_app.backend.settings import DERIVED_DATABASE_URL, Settings
from scripts.generate_settings_docs import generate_docs, generate_env
from snakedispatch.config import LauncherConfig, SSHSettings

REPO_ROOT = Path(__file__).resolve().parent.parent

_ENV_VAR_RE = re.compile(r"^(?:# )?([A-Z_][A-Z0-9_]*)=", re.MULTILINE)


def _expected_env_keys() -> set[str]:
    """Every env var name the three settings classes are expected to render.

    AGENT_EXEC_RUNTIME is deliberately in both the app's Settings and
    AgentSettings (as exec_runtime); the union just holds it once, matching
    the generator rendering it a single time.
    """
    keys = {name.upper() for name in Settings.model_fields}
    keys |= {f"AGENT_{name.upper()}" for name in AgentSettings.model_fields}
    keys |= {
        f"SNAKEDISPATCH_{name.upper()}"
        for name in LauncherConfig.model_fields
        if name != "ssh"
    }
    keys |= {f"SNAKEDISPATCH_SSH__{name.upper()}" for name in SSHSettings.model_fields}
    return keys


def test_generated_env_boots_the_server_mode_it_declares(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A developer's shell may already export any of these case-insensitively
    # (Settings has case_sensitive=False), and real env outranks _env_file, so
    # scrub them here to make the constructed Settings reflect only the generated file.
    for key in list(os.environ):
        if key.lower() in Settings.model_fields:
            monkeypatch.delenv(key)

    env_path = tmp_path / ".env.example"
    env_path.write_text(generate_env())

    settings = Settings(_env_file=env_path)

    assert settings.mode == "server"
    assert settings.database_url.startswith("postgresql")


def test_every_settings_field_appears_exactly_once_in_generate_env() -> None:
    """Covers all three settings classes: the app's Settings, AgentSettings
    (agent service, AGENT_ prefix) and LauncherConfig (snakedispatch,
    SNAKEDISPATCH_ prefix, nested SNAKEDISPATCH_SSH__ for SSHSettings)."""
    env_text = generate_env()
    matches = _ENV_VAR_RE.findall(env_text)
    counts = {name: matches.count(name) for name in set(matches)}

    for key in _expected_env_keys():
        assert counts.get(key) == 1, f"{key} should appear once in generate_env()"


def test_no_sentinel_in_generated_output() -> None:
    assert DERIVED_DATABASE_URL not in generate_env()
    assert DERIVED_DATABASE_URL not in generate_docs()


def test_regenerated_files_match_committed_output() -> None:
    env_path = REPO_ROOT / "compose" / ".env.example"
    docs_path = REPO_ROOT / "docs" / "configuration.md"

    assert env_path.read_text() == generate_env()
    assert docs_path.read_text() == generate_docs()

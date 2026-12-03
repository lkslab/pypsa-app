"""Tests for carrying the app's own assistant connection into a launched batch."""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

from testbench.evals.instance import read_assistant_settings, sqlite_path

if TYPE_CHECKING:
    from pathlib import Path


def _app_db(data_dir: Path) -> sqlite3.Connection:
    data_dir.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(sqlite_path(data_dir))
    con.executescript(
        """
        CREATE TABLE users (id TEXT PRIMARY KEY, username TEXT);
        CREATE TABLE user_settings (user_id TEXT, key TEXT, value TEXT);
        CREATE TABLE runtime_settings (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE agent_models (id TEXT PRIMARY KEY, is_default INTEGER);
        """
    )
    return con


def test_reads_connection_and_models_with_the_default_first(tmp_path: Path) -> None:
    con = _app_db(tmp_path)
    con.execute("INSERT INTO users VALUES ('u1', 'system')")
    con.execute(
        "INSERT INTO user_settings VALUES ('u1', 'agent_llm_api_key', 'user-key')"
    )
    con.execute(
        "INSERT INTO runtime_settings VALUES ('agent_llm_base_url', '\"http://llm/v1\"')"
    )
    con.execute(
        "INSERT INTO runtime_settings VALUES ('agent_llm_api_key', '\"instance-key\"')"
    )
    con.execute("INSERT INTO agent_models VALUES ('cheap', 0)")
    con.execute("INSERT INTO agent_models VALUES ('main', 1)")
    con.commit()
    con.close()

    settings = read_assistant_settings(tmp_path)

    assert settings is not None
    assert settings.base_url == "http://llm/v1"
    assert settings.api_key == "instance-key"
    assert settings.models == ["main", "cheap"]


def test_returns_none_without_a_db_a_key_or_models(tmp_path: Path) -> None:
    assert read_assistant_settings(tmp_path / "nowhere") is None
    con = _app_db(tmp_path)
    con.execute(
        "INSERT INTO runtime_settings VALUES ('agent_llm_base_url', '\"http://llm\"')"
    )
    con.commit()
    con.close()
    assert read_assistant_settings(tmp_path) is None


def test_reads_a_legacy_data_dir_with_the_models_setting_and_default_url(
    tmp_path: Path,
) -> None:
    con = _app_db(tmp_path)
    con.execute("DROP TABLE agent_models")
    con.execute("INSERT INTO users VALUES ('u1', 'system')")
    con.execute("INSERT INTO user_settings VALUES ('u1', 'agent_llm_api_key', 'k')")
    con.execute("INSERT INTO user_settings VALUES ('u1', 'agent_llm_models', 'a, b')")
    con.commit()
    con.close()

    settings = read_assistant_settings(tmp_path)

    assert settings is not None
    assert settings.base_url == "https://openrouter.ai/api/v1"
    assert settings.models == ["a", "b"]

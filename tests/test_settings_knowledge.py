"""Knowledge-base and LLM-key settings resolution."""

from pathlib import Path

import pytest

from pypsa_app.backend.settings import KNOWLEDGE_ROOT, Settings

POSTGRES_URL = "postgresql+psycopg2://u:p@localhost:5432/db"
REDIS_URL = "redis://localhost:6379/0"


def test_knowledge_path_is_the_bundled_tree(monkeypatch: pytest.MonkeyPatch) -> None:
    import pypsa_app

    monkeypatch.delenv("KNOWLEDGE_DIR", raising=False)
    s = Settings(data_dir="/data", _env_file=None)
    assert s.knowledge_path == Path(pypsa_app.__file__).parent / "knowledge"


def test_knowledge_dir_overrides_the_bundled_tree(tmp_path: Path) -> None:
    (tmp_path / "topics").mkdir()
    s = Settings(data_dir="/data", knowledge_dir=str(tmp_path), _env_file=None)
    assert s.knowledge_path == tmp_path.resolve()


def test_empty_agent_llm_api_key_env_falls_back_to_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENT_LLM_API_KEY", "")
    s = Settings(
        mode="server",
        database_url=POSTGRES_URL,
        redis_url=REDIS_URL,
        _env_file=None,
    )
    assert s.agent_llm_api_key is None


def test_empty_agent_decision_api_key_env_falls_back_to_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENT_DECISION_API_KEY", "")
    s = Settings(
        mode="server",
        database_url=POSTGRES_URL,
        redis_url=REDIS_URL,
        _env_file=None,
    )
    assert s.agent_decision_api_key is None


def test_knowledge_path_defaults_to_the_bundled_tree(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("KNOWLEDGE_DIR", raising=False)
    assert Settings(_env_file=None).knowledge_path == KNOWLEDGE_ROOT


def test_knowledge_dir_wins_and_is_expanded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "x" / "topics").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path))

    s = Settings(knowledge_dir="~/x")

    assert s.knowledge_path == (tmp_path / "x").resolve()


def test_knowledge_dir_is_not_a_server_only_setting(tmp_path: Path) -> None:
    (tmp_path / "topics").mkdir()

    s = Settings(mode="local", knowledge_dir=str(tmp_path))

    assert s.knowledge_path == tmp_path.resolve()


def test_knowledge_dir_without_topics_refuses_to_boot(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"KNOWLEDGE_DIR.*topics"):
        Settings(knowledge_dir=str(tmp_path))

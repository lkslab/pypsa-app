"""Knowledge resolver, contracted against a mini cookbook tree and real git.

The resolver is a pure seam, a root directory in and parsed dicts out. The
fixture tree under tests/fixtures/knowledge mirrors the shapes zygon's
cookbooks use (v2 cards next to a v1/ shelf, flat and directory methods),
small enough to read in one screen. The fetch tests pull from a throwaway repo
built in tmp_path over file://, so nothing here touches the network.
"""

import base64
import logging
import subprocess
from pathlib import Path

import pytest

from agent import knowledge
from agent.knowledge import (
    KnowledgeError,
    ensure_knowledge,
    list_topics,
    load_country,
    load_method,
    load_recipe,
    load_topic,
    model_section,
)

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"


def _git(*args: str, cwd: Path) -> str:
    result = subprocess.run(
        ["git", "-c", "user.email=test@test", "-c", "user.name=test", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def _commit(repo: Path, name: str, body: str) -> str:
    (repo / "cookbooks").mkdir(exist_ok=True)
    (repo / "cookbooks" / name).write_text(body)
    _git("add", "-A", cwd=repo)
    _git("commit", "-m", f"add {name}", cwd=repo)
    return _git("rev-parse", "HEAD", cwd=repo)


@pytest.fixture
def origin(tmp_path: Path) -> Path:
    """A two-commit knowledge repo to clone from."""
    repo = tmp_path / "origin"
    repo.mkdir()
    _git("init", "-b", "main", cwd=repo)
    _commit(repo, "first.yaml", "id: first\n")
    return repo


# --- topics -----------------------------------------------------------------


def test_list_topics_merges_v2_and_v1_sorted_by_rank():
    topics = list_topics(FIXTURE_ROOT, "pypsa-eur")

    assert [t["id"] for t in topics] == ["alpha", "beta"]
    assert [t["rank"] for t in topics] == [1, 2]
    assert [t["schema_version"] for t in topics] == [2, 1]
    assert [t["coverage"] for t in topics] == ["ready", "partial"]
    assert topics[0]["title"] == "Onshore wind expansion"
    assert topics[0]["question"].startswith("How much onshore wind")


def test_list_topics_skips_functionality_index():
    ids = [t["id"] for t in list_topics(FIXTURE_ROOT, "pypsa-eur")]

    assert "FUNCTIONALITY" not in ids


def test_list_topics_defaults_question_to_empty_on_v1_cards():
    beta = next(t for t in list_topics(FIXTURE_ROOT, "pypsa-eur") if t["id"] == "beta")

    assert beta["question"] == ""


def test_list_topics_is_empty_for_a_model_without_cards():
    assert list_topics(FIXTURE_ROOT, "pypsa-earth") == []


def test_load_topic_resolves_v2_card():
    topic = load_topic(FIXTURE_ROOT, "pypsa-eur", "alpha")

    assert topic["schema_version"] == 2
    assert topic["version_anchor"] == "308c7397"
    assert topic["recipes"] == ["generation_conversion/wind"]


def test_load_topic_falls_back_to_v1_and_defaults_schema_version():
    topic = load_topic(FIXTURE_ROOT, "pypsa-eur", "beta")

    assert topic["schema_version"] == 1
    assert topic["coverage"] == "partial"


def test_load_topic_unknown_slug_raises():
    with pytest.raises(KnowledgeError, match="No topic 'gamma' for pypsa-eur"):
        load_topic(FIXTURE_ROOT, "pypsa-eur", "gamma")


def test_load_topic_rejects_path_traversal():
    with pytest.raises(KnowledgeError):
        load_topic(FIXTURE_ROOT, "pypsa-eur", "../topics/alpha")


def test_load_topic_rejects_absolute_slug(tmp_path):
    (tmp_path / "evil.yaml").write_text("id: evil\n")

    with pytest.raises(KnowledgeError):
        load_topic(FIXTURE_ROOT, "pypsa-eur", str(tmp_path / "evil"))


# --- recipes ----------------------------------------------------------------


def test_load_recipe_finds_the_model_file():
    recipe = load_recipe(FIXTURE_ROOT, "pypsa-eur", "generation_conversion", "wind")

    assert recipe["id"] == "wind"
    assert [entry["model"] for entry in recipe["models"]] == [
        "pypsa-eur",
        "pypsa-earth",
    ]


def test_load_recipe_unknown_slug_raises():
    with pytest.raises(KnowledgeError, match="solar"):
        load_recipe(FIXTURE_ROOT, "pypsa-eur", "generation_conversion", "solar")


def test_model_section_picks_the_matching_entry():
    recipe = load_recipe(FIXTURE_ROOT, "pypsa-eur", "generation_conversion", "wind")

    assert model_section(recipe, "pypsa-earth")["carriers"] == ["onwind", "offwind"]
    assert "offwind-dc" in model_section(recipe, "pypsa-eur")["carriers"]


def test_model_section_missing_model_raises_with_the_document_id():
    doc = {"id": "wind", "models": [{"model": "pypsa-eur"}]}

    with pytest.raises(KnowledgeError, match="wind has no pypsa-earth section"):
        model_section(doc, "pypsa-earth")


# --- methods ----------------------------------------------------------------


def test_load_method_resolves_flat_file():
    method = load_method(FIXTURE_ROOT, "pypsa-eur", "flat")

    assert method["status"] == "verified"
    assert method["family"] == "comparison"


def test_load_method_resolves_directory_spec():
    method = load_method(FIXTURE_ROOT, "pypsa-eur", "dir")

    assert method["status"] == "draft"
    assert method["title"] == "Curtailment share by carrier"


def test_load_method_never_resolves_v1():
    with pytest.raises(KnowledgeError, match="Method 'old' has no executable"):
        load_method(FIXTURE_ROOT, "pypsa-eur", "old")


def test_load_method_unknown_slug_raises():
    with pytest.raises(KnowledgeError, match="nope"):
        load_method(FIXTURE_ROOT, "pypsa-eur", "nope")


def test_load_method_rejects_absolute_slug(tmp_path):
    """An absolute slug must not turn `<slug>/spec.yaml` into an arbitrary read."""
    (tmp_path / "evil").mkdir()
    (tmp_path / "evil" / "spec.yaml").write_text("id: evil\n")

    with pytest.raises(KnowledgeError):
        load_method(FIXTURE_ROOT, "pypsa-eur", str(tmp_path / "evil"))


# --- countries --------------------------------------------------------------


def test_load_country_upper_cases_the_iso2():
    assert load_country(FIXTURE_ROOT, "pypsa-eur", "de")["name"] == "Germany"
    assert load_country(FIXTURE_ROOT, "pypsa-eur", "DE")["scorecard"]["hydro"] == "fair"


def test_load_country_unknown_raises():
    with pytest.raises(KnowledgeError, match="FR"):
        load_country(FIXTURE_ROOT, "pypsa-eur", "fr")


# --- fetch ------------------------------------------------------------------


def test_ensure_knowledge_fetches_into_root(tmp_path, monkeypatch, origin):
    head = _git("rev-parse", "HEAD", cwd=origin)
    monkeypatch.setattr(knowledge, "KNOWLEDGE_REPO_URL", f"file://{origin}")
    monkeypatch.setattr(knowledge, "KNOWLEDGE_REV", head)
    root = tmp_path / "knowledge"

    assert ensure_knowledge(root, None) == root
    assert (root / "cookbooks" / "first.yaml").read_text() == "id: first\n"
    assert _git("rev-parse", "HEAD", cwd=root) == head


def test_ensure_knowledge_works_in_place_on_a_non_empty_root(
    tmp_path, monkeypatch, origin
):
    """Root can be a bind mount, so it must be filled in place, never renamed
    or replaced."""
    head = _git("rev-parse", "HEAD", cwd=origin)
    monkeypatch.setattr(knowledge, "KNOWLEDGE_REPO_URL", f"file://{origin}")
    monkeypatch.setattr(knowledge, "KNOWLEDGE_REV", head)
    root = tmp_path / "knowledge"
    root.mkdir()
    (root / "junk.txt").write_text("left over from an older rev")
    inode = root.stat().st_ino

    ensure_knowledge(root, None)

    assert root.stat().st_ino == inode
    assert (root / "cookbooks" / "first.yaml").exists()
    assert not (root / "junk.txt").exists()


def test_ensure_knowledge_is_a_no_op_when_head_matches(tmp_path, monkeypatch, origin):
    head = _git("rev-parse", "HEAD", cwd=origin)
    monkeypatch.setattr(knowledge, "KNOWLEDGE_REPO_URL", f"file://{origin}")
    monkeypatch.setattr(knowledge, "KNOWLEDGE_REV", head)
    root = tmp_path / "knowledge"
    ensure_knowledge(root, None)
    marker = root / "cookbooks" / "marker.txt"
    marker.write_text("untouched")

    ensure_knowledge(root, None)

    assert marker.read_text() == "untouched"


def test_ensure_knowledge_refetches_when_head_differs(tmp_path, monkeypatch, origin):
    first = _git("rev-parse", "HEAD", cwd=origin)
    monkeypatch.setattr(knowledge, "KNOWLEDGE_REPO_URL", f"file://{origin}")
    monkeypatch.setattr(knowledge, "KNOWLEDGE_REV", first)
    root = tmp_path / "knowledge"
    ensure_knowledge(root, None)
    marker = root / "cookbooks" / "marker.txt"
    marker.write_text("stale")
    second = _commit(origin, "second.yaml", "id: second\n")
    monkeypatch.setattr(knowledge, "KNOWLEDGE_REV", second)

    ensure_knowledge(root, None)

    assert (root / "cookbooks" / "second.yaml").exists()
    assert not marker.exists()
    assert _git("rev-parse", "HEAD", cwd=root) == second


def test_ensure_knowledge_raises_when_the_fetch_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(
        knowledge, "KNOWLEDGE_REPO_URL", f"file://{tmp_path / 'missing'}"
    )
    root = tmp_path / "knowledge"

    with pytest.raises(KnowledgeError, match="KNOWLEDGE_REPO_TOKEN"):
        ensure_knowledge(root, None)

    assert not (root / "cookbooks").exists()


def test_ensure_knowledge_retries_after_a_failed_fetch(tmp_path, monkeypatch, origin):
    """A failure leaves root re-initialisable, so the next call still works."""
    head = _git("rev-parse", "HEAD", cwd=origin)
    monkeypatch.setattr(
        knowledge, "KNOWLEDGE_REPO_URL", f"file://{tmp_path / 'missing'}"
    )
    monkeypatch.setattr(knowledge, "KNOWLEDGE_REV", head)
    root = tmp_path / "knowledge"
    with pytest.raises(KnowledgeError):
        ensure_knowledge(root, None)

    monkeypatch.setattr(knowledge, "KNOWLEDGE_REPO_URL", f"file://{origin}")

    assert ensure_knowledge(root, None) == root
    assert _git("rev-parse", "HEAD", cwd=root) == head


def test_ensure_knowledge_keeps_the_token_out_of_argv(tmp_path, monkeypatch, caplog):
    token = "ghs-s3cr3t-token"
    commands: list[list[str]] = []
    envs: list[dict[str, str]] = []
    stderr = "fatal: could not read from https://github.com/lkslab/zygon-knowledge.git"

    def fake_run(cmd, **kwargs):
        commands.append(list(cmd))
        envs.append(dict(kwargs.get("env") or {}))
        if "fetch" in cmd:
            return subprocess.CompletedProcess(cmd, 128, "", stderr)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(knowledge.subprocess, "run", fake_run)
    caplog.set_level(logging.WARNING, logger="agent.knowledge")

    with pytest.raises(KnowledgeError) as excinfo:
        ensure_knowledge(tmp_path / "knowledge", token)

    assert token not in str(excinfo.value)
    assert token not in caplog.text
    assert "could not read from" in caplog.text
    assert all(token not in " ".join(cmd) for cmd in commands)
    assert any(knowledge.KNOWLEDGE_REPO_URL in cmd for cmd in commands)


def test_ensure_knowledge_passes_the_token_as_a_fetch_header(tmp_path, monkeypatch):
    token = "ghs-s3cr3t-token"
    envs: dict[str, dict[str, str]] = {}

    def fake_run(cmd, **kwargs):
        envs[cmd[1]] = dict(kwargs.get("env") or {})
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(knowledge.subprocess, "run", fake_run)

    ensure_knowledge(tmp_path / "knowledge", token)

    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    fetch = envs["fetch"]
    assert fetch["GIT_CONFIG_COUNT"] == "1"
    assert fetch["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader"
    assert fetch["GIT_CONFIG_VALUE_0"] == f"Authorization: Basic {basic}"
    assert "GIT_CONFIG_COUNT" not in envs["init"]
    assert "GIT_CONFIG_COUNT" not in envs["checkout"]


def test_ensure_knowledge_writes_no_credentials_into_the_checkout(
    tmp_path, monkeypatch, origin
):
    head = _git("rev-parse", "HEAD", cwd=origin)
    monkeypatch.setattr(knowledge, "KNOWLEDGE_REPO_URL", f"file://{origin}")
    monkeypatch.setattr(knowledge, "KNOWLEDGE_REV", head)
    root = tmp_path / "knowledge"

    ensure_knowledge(root, "ghs-s3cr3t-token")

    config = (root / ".git" / "config").read_text()
    assert "ghs-s3cr3t-token" not in config
    assert "x-access-token" not in config
    assert "extraheader" not in config

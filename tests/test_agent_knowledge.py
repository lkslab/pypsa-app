"""Knowledge resolver, contracted against a mini knowledge tree and real git.

The resolver is a pure seam, a root directory in and parsed dicts out. The
fixture tree under tests/fixtures/knowledge mirrors the shapes the knowledge
base uses (cards with one section per model, flat and directory methods),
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
    carrier_index,
    ensure_knowledge,
    list_carriers,
    list_topics,
    load_carrier,
    load_country,
    load_method,
    load_topic,
    locate_carrier,
    model_section,
    topic_index,
)
from tests.helpers.git import git

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"


def _commit(repo: Path, name: str, body: str) -> str:
    (repo / "topics").mkdir(exist_ok=True)
    (repo / "topics" / name).write_text(body)
    git("add", "-A", cwd=repo)
    git("commit", "-m", f"add {name}", cwd=repo)
    return git("rev-parse", "HEAD", cwd=repo)


@pytest.fixture
def origin(tmp_path: Path) -> Path:
    """A two-commit knowledge repo to clone from."""
    repo = tmp_path / "origin"
    repo.mkdir()
    git("init", "-b", "main", cwd=repo)
    _commit(repo, "first.yaml", "id: first\n")
    return repo


# --- topics -----------------------------------------------------------------


def test_list_topics_lists_only_cards_with_a_section_for_the_model():
    eur = list_topics(FIXTURE_ROOT, "pypsa-eur")
    earth = list_topics(FIXTURE_ROOT, "pypsa-earth")

    assert [t["id"] for t in eur] == ["alpha"]
    assert list(eur[0]) == ["id", "title", "coverage", "question"]
    assert eur[0]["coverage"] == "ready"
    assert eur[0]["question"].startswith("How much onshore wind")
    assert [(t["id"], t["coverage"]) for t in earth] == [("beta", "partial")]


def test_topic_index_lists_every_card_with_coverage_per_model():
    rows = topic_index(FIXTURE_ROOT)

    assert [r["id"] for r in rows] == ["alpha", "beta"]
    assert rows[0]["coverage"] == {"pypsa-eur": "ready"}
    assert rows[1]["coverage"] == {"pypsa-earth": "partial"}


def test_load_topic_resolves_card_with_its_model_sections():
    topic = load_topic(FIXTURE_ROOT, "alpha")

    assert "schema_version" not in topic
    section = model_section(topic, "pypsa-eur")
    assert section["version_anchor"]["ref"] == "308c7397"
    assert "recipes" not in section


def test_load_topic_unknown_slug_raises():
    with pytest.raises(KnowledgeError, match="No topic 'gamma'"):
        load_topic(FIXTURE_ROOT, "gamma")


def test_load_topic_rejects_path_traversal():
    with pytest.raises(KnowledgeError):
        load_topic(FIXTURE_ROOT, "../topics/alpha")


def test_load_topic_rejects_absolute_slug(tmp_path):
    (tmp_path / "evil.yaml").write_text("id: evil\n")

    with pytest.raises(KnowledgeError):
        load_topic(FIXTURE_ROOT, str(tmp_path / "evil"))


# --- carriers ---------------------------------------------------------------


def test_load_carrier_finds_the_shared_card():
    card = load_carrier(FIXTURE_ROOT, "wind", "generation_conversion")

    assert card["id"] == "wind"
    assert [entry["model"] for entry in card["models"]] == [
        "pypsa-eur",
        "pypsa-earth",
    ]


def test_locate_carrier_finds_the_book_when_none_is_given():
    doc, path = locate_carrier(FIXTURE_ROOT, "load")

    assert doc["id"] == "load"
    assert path.parent.name == "demand"


def test_load_carrier_wrong_book_is_a_miss():
    with pytest.raises(KnowledgeError, match="'load' in generation_conversion"):
        load_carrier(FIXTURE_ROOT, "load", "generation_conversion")


def test_load_carrier_unknown_slug_points_at_the_list():
    with pytest.raises(KnowledgeError, match="No carrier card 'solar'") as info:
        load_carrier(FIXTURE_ROOT, "solar")

    assert "list_carriers" in str(info.value)
    assert "get_topic_card" not in str(info.value)


def test_load_carrier_rejects_path_traversal():
    with pytest.raises(KnowledgeError):
        load_carrier(FIXTURE_ROOT, "../topics/alpha")


def test_carrier_index_lists_every_card_with_its_models():
    rows = carrier_index(FIXTURE_ROOT)

    assert [(row["book"], row["id"]) for row in rows] == [
        ("demand", "load"),
        ("generation_conversion", "hydro"),
        ("generation_conversion", "wind"),
    ]
    assert rows[0]["models"] == ["pypsa-eur", "pypsa-earth"]
    assert rows[1]["models"] == ["pypsa-eur"]
    assert "\n" not in rows[0]["summary"]


def test_list_carriers_groups_by_book_and_filters_by_model():
    eur = list_carriers(FIXTURE_ROOT, "pypsa-eur")
    earth = list_carriers(FIXTURE_ROOT, "pypsa-earth")

    assert list(eur) == ["generation_conversion", "demand"]
    assert [row["id"] for row in eur["generation_conversion"]] == ["hydro", "wind"]
    assert eur["demand"] == [{"id": "load", "title": "Electricity load"}]
    assert [row["id"] for row in earth["generation_conversion"]] == ["wind"]
    assert list(eur["demand"][0]) == ["id", "title"]


def test_model_section_picks_the_matching_entry():
    card = load_carrier(FIXTURE_ROOT, "wind", "generation_conversion")

    assert model_section(card, "pypsa-earth")["carriers"] == ["onwind", "offwind"]
    assert "offwind-dc" in model_section(card, "pypsa-eur")["carriers"]


def test_model_section_missing_model_raises_with_the_document_id():
    doc = {"id": "wind", "models": [{"model": "pypsa-eur"}]}

    with pytest.raises(KnowledgeError, match="wind has no pypsa-earth section"):
        model_section(doc, "pypsa-earth")


# --- methods ----------------------------------------------------------------


def test_load_method_resolves_flat_file():
    method = load_method(FIXTURE_ROOT, "flat")

    assert "status" not in method
    assert method["family"] == "comparison"


def test_load_method_resolves_directory_spec():
    method = load_method(FIXTURE_ROOT, "dir")

    assert "status" not in method
    assert method["title"] == "Curtailment share by carrier"


def test_load_method_unknown_slug_raises():
    with pytest.raises(KnowledgeError, match="No method 'nope'"):
        load_method(FIXTURE_ROOT, "nope")


def test_load_method_rejects_absolute_slug(tmp_path):
    """An absolute slug must not turn `<slug>/spec.yaml` into an arbitrary read."""
    (tmp_path / "evil").mkdir()
    (tmp_path / "evil" / "spec.yaml").write_text("id: evil\n")

    with pytest.raises(KnowledgeError):
        load_method(FIXTURE_ROOT, str(tmp_path / "evil"))


# --- countries --------------------------------------------------------------


def test_load_country_upper_cases_the_iso2():
    assert load_country(FIXTURE_ROOT, "pypsa-eur", "de")["name"] == "Germany"
    assert load_country(FIXTURE_ROOT, "pypsa-eur", "DE")["scorecard"]["hydro"] == "fair"


def test_load_country_unknown_raises():
    with pytest.raises(KnowledgeError, match="FR"):
        load_country(FIXTURE_ROOT, "pypsa-eur", "fr")


# --- fetch ------------------------------------------------------------------


def test_ensure_knowledge_fetches_into_root(tmp_path, monkeypatch, origin):
    head = git("rev-parse", "HEAD", cwd=origin)
    monkeypatch.setattr(knowledge, "KNOWLEDGE_REPO_URL", f"file://{origin}")
    monkeypatch.setattr(knowledge, "KNOWLEDGE_REV", head)
    root = tmp_path / "knowledge"

    assert ensure_knowledge(root, None) == root
    assert (root / "topics" / "first.yaml").read_text() == "id: first\n"
    assert git("rev-parse", "HEAD", cwd=root) == head


def test_ensure_knowledge_works_in_place_on_a_non_empty_root(
    tmp_path, monkeypatch, origin
):
    """Root can be a bind mount, so it must be filled in place, never renamed
    or replaced."""
    head = git("rev-parse", "HEAD", cwd=origin)
    monkeypatch.setattr(knowledge, "KNOWLEDGE_REPO_URL", f"file://{origin}")
    monkeypatch.setattr(knowledge, "KNOWLEDGE_REV", head)
    root = tmp_path / "knowledge"
    root.mkdir()
    (root / "junk.txt").write_text("left over from an older rev")
    inode = root.stat().st_ino

    ensure_knowledge(root, None)

    assert root.stat().st_ino == inode
    assert (root / "topics" / "first.yaml").exists()
    assert not (root / "junk.txt").exists()


def test_ensure_knowledge_is_a_no_op_when_head_matches(tmp_path, monkeypatch, origin):
    head = git("rev-parse", "HEAD", cwd=origin)
    monkeypatch.setattr(knowledge, "KNOWLEDGE_REPO_URL", f"file://{origin}")
    monkeypatch.setattr(knowledge, "KNOWLEDGE_REV", head)
    root = tmp_path / "knowledge"
    ensure_knowledge(root, None)
    marker = root / "topics" / "marker.txt"
    marker.write_text("untouched")

    ensure_knowledge(root, None)

    assert marker.read_text() == "untouched"


def test_ensure_knowledge_refetches_when_head_differs(tmp_path, monkeypatch, origin):
    first = git("rev-parse", "HEAD", cwd=origin)
    monkeypatch.setattr(knowledge, "KNOWLEDGE_REPO_URL", f"file://{origin}")
    monkeypatch.setattr(knowledge, "KNOWLEDGE_REV", first)
    root = tmp_path / "knowledge"
    ensure_knowledge(root, None)
    marker = root / "topics" / "marker.txt"
    marker.write_text("stale")
    second = _commit(origin, "second.yaml", "id: second\n")
    monkeypatch.setattr(knowledge, "KNOWLEDGE_REV", second)

    ensure_knowledge(root, None)

    assert (root / "topics" / "second.yaml").exists()
    assert not marker.exists()
    assert git("rev-parse", "HEAD", cwd=root) == second


def test_ensure_knowledge_raises_when_the_fetch_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(
        knowledge, "KNOWLEDGE_REPO_URL", f"file://{tmp_path / 'missing'}"
    )
    root = tmp_path / "knowledge"

    with pytest.raises(KnowledgeError, match="KNOWLEDGE_REPO_TOKEN"):
        ensure_knowledge(root, None)

    assert not (root / "topics").exists()


def test_ensure_knowledge_retries_after_a_failed_fetch(tmp_path, monkeypatch, origin):
    """A failure leaves root re-initialisable, so the next call still works."""
    head = git("rev-parse", "HEAD", cwd=origin)
    monkeypatch.setattr(
        knowledge, "KNOWLEDGE_REPO_URL", f"file://{tmp_path / 'missing'}"
    )
    monkeypatch.setattr(knowledge, "KNOWLEDGE_REV", head)
    root = tmp_path / "knowledge"
    with pytest.raises(KnowledgeError):
        ensure_knowledge(root, None)

    monkeypatch.setattr(knowledge, "KNOWLEDGE_REPO_URL", f"file://{origin}")

    assert ensure_knowledge(root, None) == root
    assert git("rev-parse", "HEAD", cwd=root) == head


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
    head = git("rev-parse", "HEAD", cwd=origin)
    monkeypatch.setattr(knowledge, "KNOWLEDGE_REPO_URL", f"file://{origin}")
    monkeypatch.setattr(knowledge, "KNOWLEDGE_REV", head)
    root = tmp_path / "knowledge"

    ensure_knowledge(root, "ghs-s3cr3t-token")

    config = (root / ".git" / "config").read_text()
    assert "ghs-s3cr3t-token" not in config
    assert "x-access-token" not in config
    assert "extraheader" not in config

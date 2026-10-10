"""Knowledge loader, contracted against a mini tree in the flat layout.

The loader is a pure seam, a root directory in and typed cards out. The
fixture tree under tests/fixtures/knowledge mirrors the shapes zygon-knowledge
uses (topics, carrier books, flat and directory methods, country scorecards),
small enough to read in one screen.
"""

import shutil
from pathlib import Path

import pytest

from agent_contract import knowledge
from agent_contract.knowledge import (
    KnowledgeError,
    is_available,
    list_carriers,
    list_data_quality,
    list_methods,
    list_topics,
    load_carrier,
    load_data_quality,
    load_method,
    load_topic,
    policy_dir,
)

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """A writable copy of the fixture tree for tests that break a card."""
    root = tmp_path / "knowledge"
    shutil.copytree(FIXTURE_ROOT, root)
    return root


# --- topics -----------------------------------------------------------------


def test_list_topics_is_sorted_by_id():
    assert [t.id for t in list_topics(FIXTURE_ROOT)] == ["alpha", "beta"]


def test_load_topic_parses_into_its_model():
    topic = load_topic(FIXTURE_ROOT, "alpha")

    assert topic.title == "Onshore wind expansion"
    assert topic.when_to_use[0].startswith("how much onshore wind")
    eur = topic.section("pypsa-eur")
    assert eur.methods[0].id == "flat"
    assert eur.version_anchor is not None
    assert eur.version_anchor.ref == "308c7397"
    assert topic.section("pypsa-earth").version_anchor is None


def test_unknown_fields_are_ignored():
    # alpha's eur section carries `unknown_extra_field`.
    assert not hasattr(
        load_topic(FIXTURE_ROOT, "alpha").section("pypsa-eur"), "unknown_extra_field"
    )


def test_topic_without_a_section_for_the_model_names_the_ones_it_has():
    with pytest.raises(
        KnowledgeError,
        match="topics/beta has no pypsa-eur section, it covers: pypsa-earth",
    ):
        load_topic(FIXTURE_ROOT, "beta").section("pypsa-eur")


def test_load_topic_unknown_slug_raises():
    with pytest.raises(KnowledgeError, match="No topic 'gamma'; call list_topics"):
        load_topic(FIXTURE_ROOT, "gamma")


def test_load_topic_rejects_path_traversal():
    with pytest.raises(KnowledgeError):
        load_topic(FIXTURE_ROOT, "../topics/alpha")


def test_load_topic_rejects_absolute_slug(tmp_path):
    (tmp_path / "evil.yaml").write_text("id: evil\n")

    with pytest.raises(KnowledgeError, match="No topic"):
        load_topic(FIXTURE_ROOT, str(tmp_path / "evil"))


def test_topic_missing_approach_names_the_card_and_no_path(tree: Path):
    path = tree / "topics" / "beta.yaml"
    path.write_text(path.read_text().replace("  approach:", "  approx:"))

    with pytest.raises(KnowledgeError) as exc:
        load_topic(tree, "beta")

    message = str(exc.value)
    assert "'topics/beta'" in message
    assert "approach" in message
    assert str(tree) not in message


def test_listing_raises_on_the_first_bad_card(tree: Path):
    (tree / "topics" / "zzz.yaml").write_text("id: zzz\n")

    with pytest.raises(KnowledgeError, match="'topics/zzz'"):
        list_topics(tree)


def test_a_card_that_is_not_a_mapping_is_malformed(tree: Path):
    (tree / "topics" / "alpha.yaml").write_text("- just\n- a list\n")

    with pytest.raises(KnowledgeError, match="'topics/alpha' is malformed"):
        load_topic(tree, "alpha")


def test_unparseable_yaml_is_malformed(tree: Path):
    (tree / "topics" / "alpha.yaml").write_text("id: [unclosed\n")

    with pytest.raises(KnowledgeError, match="'topics/alpha' is malformed"):
        load_topic(tree, "alpha")


# --- carriers ---------------------------------------------------------------


def test_list_carriers_is_sorted_by_book_then_id():
    pairs = [(c.book, c.id) for c in list_carriers(FIXTURE_ROOT)]

    assert pairs == [
        ("demand", "electricity-load"),
        ("generation_conversion", "hydro"),
        ("generation_conversion", "wind"),
    ]


def test_load_carrier_finds_a_card_without_a_book():
    carrier = load_carrier(FIXTURE_ROOT, "electricity-load")

    assert carrier.book == "demand"
    section = carrier.section("pypsa-eur")
    assert section.demand_dimensions == {"sectors": ["electricity"]}


def test_load_carrier_parses_levers_ladder_and_asserts():
    section = load_carrier(FIXTURE_ROOT, "wind", "generation_conversion").section(
        "pypsa-eur"
    )

    assert section.levers[0].key == "renewable.onwind.capacity_per_sqkm"
    assert section.levers[0].default == "3"
    assert [(b.rung, b.variant) for b in section.boundary] == [
        ("L1", "raise/lower onshore wind land-use intensity")
    ]
    assert [a.stage for a in section.asserts] == [
        "solved",
        "solved",
        "solved",
        "prepared",
    ]


def test_load_carrier_refuses_the_wrong_book():
    with pytest.raises(
        KnowledgeError, match="No carrier 'wind' in demand; call list_carriers"
    ):
        load_carrier(FIXTURE_ROOT, "wind", "demand")


def test_load_carrier_unknown_slug_raises():
    with pytest.raises(KnowledgeError, match="No carrier 'solar'; call list_carriers"):
        load_carrier(FIXTURE_ROOT, "solar")


def test_load_carrier_rejects_traversal_in_slug_and_book():
    with pytest.raises(KnowledgeError):
        load_carrier(FIXTURE_ROOT, "../topics/alpha")
    with pytest.raises(KnowledgeError):
        load_carrier(FIXTURE_ROOT, "wind", "../carriers/generation_conversion")  # type: ignore[arg-type]


def test_carrier_missing_boundary_names_the_card(tree: Path):
    path = tree / "carriers" / "demand" / "electricity-load.yaml"
    path.write_text(path.read_text().replace("  boundary:", "  ladder:"))

    with pytest.raises(KnowledgeError) as exc:
        load_carrier(tree, "electricity-load")

    assert "'carriers/electricity-load'" in str(exc.value)
    assert "boundary" in str(exc.value)
    assert str(tree) not in str(exc.value)


# --- methods ----------------------------------------------------------------


def test_list_methods_covers_flat_and_directory_specs():
    ids = [m.id for m in list_methods(FIXTURE_ROOT)]
    assert ids == sorted(ids)
    assert {"dir", "flat"} <= set(ids)


def test_load_method_resolves_flat_file():
    method = load_method(FIXTURE_ROOT, "flat")

    assert method.family == "comparison"
    assert method.section("pypsa-eur").success_metric[0]["name"] == "capacity-differs"


def test_load_method_resolves_directory_spec():
    method = load_method(FIXTURE_ROOT, "dir")

    assert method.title == "Curtailment share by carrier"
    assert method.section("pypsa-eur").invalidates == ["solve_network"]


def test_load_method_unknown_slug_raises():
    with pytest.raises(KnowledgeError, match="No method 'nope'; call get_topic_card"):
        load_method(FIXTURE_ROOT, "nope")


def test_load_method_rejects_absolute_slug(tmp_path):
    """An absolute slug must not turn `<slug>/spec.yaml` into an arbitrary read."""
    (tmp_path / "evil").mkdir()
    (tmp_path / "evil" / "spec.yaml").write_text("id: evil\n")

    with pytest.raises(KnowledgeError, match="No method"):
        load_method(FIXTURE_ROOT, str(tmp_path / "evil"))


def test_section_of_a_card_without_models_says_so(tree: Path):
    path = tree / "methods" / "flat.yaml"
    path.write_text(path.read_text().split("models:")[0] + "models: []\n")

    with pytest.raises(
        KnowledgeError,
        match="methods/flat has no pypsa-eur section, it covers: no models",
    ):
        load_method(tree, "flat").section("pypsa-eur")


# --- data quality -----------------------------------------------------------


def test_load_data_quality_upper_cases_the_iso2():
    assert load_data_quality(FIXTURE_ROOT, "pypsa-eur", "de").name == "Germany"
    assert load_data_quality(FIXTURE_ROOT, "pypsa-eur", "DE").families[
        "demand-balances"
    ] == {"grade": "B"}


def test_list_data_quality_per_model():
    assert [c.country for c in list_data_quality(FIXTURE_ROOT, "pypsa-eur")] == [
        "DE",
        "FR",
    ]
    assert list_data_quality(FIXTURE_ROOT, "pypsa-earth") == []


def test_load_data_quality_unknown_raises():
    with pytest.raises(KnowledgeError, match="IT"):
        load_data_quality(FIXTURE_ROOT, "pypsa-eur", "it")


# --- the tree itself ----------------------------------------------------------


def test_is_available_needs_a_topics_directory(tmp_path):
    assert is_available(FIXTURE_ROOT)
    assert not is_available(tmp_path)
    assert not is_available(None)


def test_policy_dir_is_the_policy_folder(tmp_path):
    assert policy_dir(tmp_path) == tmp_path / "policy"


def test_missing_tree_raises_the_installation_error(tmp_path):
    for call in (
        lambda: list_topics(tmp_path),
        lambda: load_topic(tmp_path, "alpha"),
        lambda: list_carriers(tmp_path),
        lambda: load_method(tmp_path, "flat"),
        lambda: load_data_quality(tmp_path, "pypsa-eur", "DE"),
    ):
        with pytest.raises(KnowledgeError, match="missing from this installation"):
            call()


def test_cards_are_reread_on_every_call(tree: Path):
    assert load_topic(tree, "alpha").title == "Onshore wind expansion"
    path = tree / "topics" / "alpha.yaml"
    path.write_text(path.read_text().replace("Onshore wind expansion", "Changed"))

    assert load_topic(tree, "alpha").title == "Changed"


def test_card_models_are_frozen():
    topic = load_topic(FIXTURE_ROOT, "alpha")
    with pytest.raises(ValueError, match="frozen"):
        topic.title = "x"  # type: ignore[misc]
    assert knowledge.CARRIER_BOOKS == ("generation_conversion", "demand")


# --- raw card access ----------------------------------------------------------
#
# The Context tab reads raw mappings plus the file each came from; these
# cover the `locate_*`/index layer and the dict `model_section` it keeps.


def test_topic_index_lists_every_card_with_its_models():
    rows = knowledge.topic_index(FIXTURE_ROOT)

    assert [r["id"] for r in rows] == ["alpha", "beta"]
    assert rows[0]["models"] == ["pypsa-eur", "pypsa-earth"]
    assert rows[1]["models"] == ["pypsa-earth"]


def test_locate_topic_returns_the_card_file():
    doc, path = knowledge.locate_topic(FIXTURE_ROOT, "alpha")

    assert doc["id"] == "alpha"
    assert path == FIXTURE_ROOT / "topics" / "alpha.yaml"


def test_carrier_index_lists_every_card_with_its_models():
    rows = knowledge.carrier_index(FIXTURE_ROOT)

    assert [(row["book"], row["id"]) for row in rows] == [
        ("demand", "electricity-load"),
        ("generation_conversion", "hydro"),
        ("generation_conversion", "wind"),
    ]
    assert rows[0]["models"] == ["pypsa-eur"]
    assert rows[2]["models"] == ["pypsa-eur", "pypsa-earth"]
    assert "\n" not in rows[0]["summary"]


def test_locate_carrier_finds_the_book_when_none_is_given():
    doc, path = knowledge.locate_carrier(FIXTURE_ROOT, "electricity-load")

    assert doc["id"] == "electricity-load"
    assert path.parent.name == "demand"


def test_locate_method_returns_the_spec_file():
    _doc, path = knowledge.locate_method(FIXTURE_ROOT, "dir")

    assert path == FIXTURE_ROOT / "methods" / "dir" / "spec.yaml"


def test_model_section_picks_the_matching_entry():
    doc, _path = knowledge.locate_carrier(FIXTURE_ROOT, "wind")

    eur = knowledge.model_section(doc, "pypsa-eur")
    assert eur["boundary"][0]["rung"] == "L1"
    assert knowledge.model_section(doc, "pypsa-earth")["model"] == "pypsa-earth"


def test_model_section_missing_model_raises_with_the_document_id():
    doc = {"id": "wind", "models": [{"model": "pypsa-eur"}]}

    with pytest.raises(KnowledgeError, match="wind has no pypsa-earth section"):
        knowledge.model_section(doc, "pypsa-earth")


def test_locate_country_upper_cases_the_iso2():
    doc, path = knowledge.locate_country(FIXTURE_ROOT, "pypsa-eur", "de")

    assert doc["name"] == "Germany"
    assert path.name == "DE.yaml"


def test_list_countries_is_the_sorted_card_set():
    assert knowledge.list_countries(FIXTURE_ROOT, "pypsa-eur") == ["DE", "FR"]
    assert knowledge.list_countries(FIXTURE_ROOT, "pypsa-earth") == []

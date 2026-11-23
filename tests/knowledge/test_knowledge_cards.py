"""Knowledge handle, contracted against a mini tree in the flat layout."""

import shutil
from pathlib import Path

import pytest

import knowledge
from knowledge import Knowledge, KnowledgeError
from tests.support.knowledge import FIXTURE_TREE, fixture_knowledge


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """A writable copy of the fixture tree for tests that break a card."""
    root = tmp_path / "knowledge"
    shutil.copytree(FIXTURE_TREE, root)
    return root


def eur(root: Path) -> Knowledge:
    handle = Knowledge.open(root, "pypsa-eur")
    assert handle is not None
    return handle


def test_open_needs_a_topics_directory_and_a_model(tmp_path: Path):
    assert Knowledge.open(FIXTURE_TREE, "pypsa-eur") == Knowledge(
        FIXTURE_TREE, "pypsa-eur"
    )
    assert Knowledge.open(tmp_path, "pypsa-eur") is None
    assert Knowledge.open(None, "pypsa-eur") is None
    assert Knowledge.open(FIXTURE_TREE, None) is None


def test_topics_skip_cards_the_model_lacks():
    assert [t.id for t in fixture_knowledge("pypsa-eur").topics()] == ["alpha"]
    assert [t.id for t in fixture_knowledge("pypsa-earth").topics()] == [
        "alpha",
        "beta",
    ]


def test_topics_are_sorted_by_id(tree: Path):
    (tree / "topics" / "aaa.yaml").write_text(
        (tree / "topics" / "alpha.yaml").read_text().replace("id: alpha", "id: aaa")
    )

    assert [t.id for t in eur(tree).topics()] == ["aaa", "alpha"]


def test_topic_parses_into_its_model():
    topic, section = fixture_knowledge().topic("alpha")

    assert topic.title == "Onshore wind expansion"
    assert topic.when_to_use[0].startswith("how much onshore wind")
    assert section.methods[0].id == "flat"
    assert section.version_anchor is not None
    assert section.version_anchor.ref == "308c7397"
    assert topic.section("pypsa-earth").version_anchor is None


def test_unknown_fields_are_ignored():
    # alpha's eur section carries `unknown_extra_field`.
    _, section = fixture_knowledge().topic("alpha")
    assert not hasattr(section, "unknown_extra_field")


def test_topic_without_a_section_for_the_model_carries_nothing_over():
    with pytest.raises(
        KnowledgeError,
        match=(
            r"topics/beta has no pypsa-eur section, it covers: pypsa-earth\. "
            r"Do not carry it over to pypsa-eur\."
        ),
    ):
        fixture_knowledge().topic("beta")


def test_topic_unknown_slug_raises():
    with pytest.raises(KnowledgeError, match="No topic 'gamma'; call list_topics"):
        fixture_knowledge().topic("gamma")


def test_topic_rejects_path_traversal():
    with pytest.raises(KnowledgeError):
        fixture_knowledge().topic("../topics/alpha")


def test_topic_rejects_absolute_slug(tmp_path: Path):
    (tmp_path / "evil.yaml").write_text("id: evil\n")

    with pytest.raises(KnowledgeError, match="No topic"):
        fixture_knowledge().topic(str(tmp_path / "evil"))


def test_topic_missing_approach_names_the_card_and_no_path(tree: Path):
    path = tree / "topics" / "beta.yaml"
    path.write_text(path.read_text().replace("  approach:", "  approx:"))

    with pytest.raises(KnowledgeError) as exc:
        Knowledge(tree, "pypsa-earth").topic("beta")

    message = str(exc.value)
    assert "'topics/beta'" in message
    assert "approach" in message
    assert str(tree) not in message


def test_listing_raises_on_the_first_bad_card(tree: Path):
    (tree / "topics" / "zzz.yaml").write_text("id: zzz\n")

    with pytest.raises(KnowledgeError, match="'topics/zzz'"):
        eur(tree).topics()


def test_a_card_that_is_not_a_mapping_is_malformed(tree: Path):
    (tree / "topics" / "alpha.yaml").write_text("- just\n- a list\n")

    with pytest.raises(KnowledgeError, match="'topics/alpha' is malformed"):
        eur(tree).topic("alpha")


def test_unparseable_yaml_is_malformed(tree: Path):
    (tree / "topics" / "alpha.yaml").write_text("id: [unclosed\n")

    with pytest.raises(KnowledgeError, match="'topics/alpha' is malformed"):
        eur(tree).topic("alpha")


def test_carriers_are_sorted_by_book_then_id():
    pairs = [(c.book, c.id) for c in fixture_knowledge().carriers()]

    assert pairs == [
        ("demand", "electricity-load"),
        ("generation_conversion", "hydro"),
        ("generation_conversion", "wind"),
    ]


def test_carriers_skip_cards_the_model_lacks():
    assert [c.id for c in fixture_knowledge("pypsa-earth").carriers()] == ["wind"]


def test_carrier_finds_a_card_without_a_book():
    carrier, section = fixture_knowledge().carrier("electricity-load")

    assert carrier.book == "demand"
    assert section.demand_dimensions == {"sectors": ["electricity"]}


def test_carrier_parses_levers_and_ladder():
    _, section = fixture_knowledge().carrier("wind", "generation_conversion")

    assert section.levers[0].key == "renewable.onwind.capacity_per_sqkm"
    assert section.levers[0].default == "3"
    assert [(b.rung, b.variant) for b in section.boundary] == [
        ("L1", "raise/lower onshore wind land-use intensity")
    ]


def test_carrier_without_a_section_for_the_model_carries_nothing_over():
    with pytest.raises(
        KnowledgeError,
        match=r"carriers/electricity-load has no pypsa-earth section.*"
        r"Do not carry it over to pypsa-earth\.",
    ):
        fixture_knowledge("pypsa-earth").carrier("electricity-load")


def test_carrier_refuses_the_wrong_book():
    with pytest.raises(
        KnowledgeError, match="No carrier 'wind' in demand; call list_carriers"
    ):
        fixture_knowledge().carrier("wind", "demand")


def test_carrier_unknown_slug_raises():
    with pytest.raises(KnowledgeError, match="No carrier 'solar'; call list_carriers"):
        fixture_knowledge().carrier("solar")


def test_carrier_rejects_traversal_in_slug_and_book():
    with pytest.raises(KnowledgeError):
        fixture_knowledge().carrier("../topics/alpha")
    with pytest.raises(KnowledgeError):
        fixture_knowledge().carrier("wind", "../carriers/generation_conversion")  # type: ignore[arg-type]


def test_carrier_missing_boundary_names_the_card(tree: Path):
    path = tree / "carriers" / "demand" / "electricity-load.yaml"
    path.write_text(path.read_text().replace("  boundary:", "  ladder:"))

    with pytest.raises(KnowledgeError) as exc:
        eur(tree).carrier("electricity-load")

    assert "'carriers/electricity-load'" in str(exc.value)
    assert "boundary" in str(exc.value)
    assert str(tree) not in str(exc.value)


def test_methods_cover_flat_and_directory_specs():
    assert [m.id for m in fixture_knowledge().methods()] == ["dir", "flat"]


def test_method_resolves_flat_file():
    method, section = fixture_knowledge().method("flat")

    assert method.family == "comparison"
    assert section.success_metric[0]["name"] == "capacity-differs"


def test_method_resolves_directory_spec():
    method, section = fixture_knowledge().method("dir")

    assert method.title == "Curtailment share by carrier"
    assert section.invalidates == ["solve_network"]


def test_method_unknown_slug_raises():
    with pytest.raises(KnowledgeError, match="No method 'nope'; call get_topic_card"):
        fixture_knowledge().method("nope")


def test_method_rejects_absolute_slug(tmp_path: Path):
    """An absolute slug must not turn `<slug>/spec.yaml` into an arbitrary read."""
    (tmp_path / "evil").mkdir()
    (tmp_path / "evil" / "spec.yaml").write_text("id: evil\n")

    with pytest.raises(KnowledgeError, match="No method"):
        fixture_knowledge().method(str(tmp_path / "evil"))


def test_method_of_a_card_without_models_says_so(tree: Path):
    path = tree / "methods" / "flat.yaml"
    path.write_text(path.read_text().split("models:")[0] + "models: []\n")

    with pytest.raises(
        KnowledgeError,
        match=r"methods/flat has no pypsa-eur section, it covers: no models\. "
        r"Do not carry it over to pypsa-eur\.",
    ):
        eur(tree).method("flat")
    assert [m.id for m in eur(tree).methods()] == ["dir"]


def test_data_quality_upper_cases_the_iso2():
    handle = fixture_knowledge()

    assert handle.data_quality("de").name == "Germany"
    assert handle.data_quality("DE").families["demand-balances"] == {"grade": "B"}


def test_data_quality_cards_per_model():
    assert [c.country for c in fixture_knowledge().data_quality_cards()] == ["DE"]
    assert fixture_knowledge("pypsa-earth").data_quality_cards() == []


def test_data_quality_unknown_raises():
    with pytest.raises(KnowledgeError, match="FR"):
        fixture_knowledge().data_quality("fr")


@pytest.mark.parametrize("code", ["Germany", "D", "D1", ""])
def test_data_quality_rejects_a_non_iso2_code(code: str):
    with pytest.raises(KnowledgeError, match="Germany is DE, Nigeria is NG"):
        fixture_knowledge().data_quality(code)


def test_anchors_name_each_card_once():
    assert fixture_knowledge().anchors() == {
        "topics/alpha": "308c7397",
        "carriers/demand/electricity-load": "308c7397",
        "carriers/generation_conversion/hydro": "308c7397",
        "carriers/generation_conversion/wind": "308c7397",
        "methods/flat": "308c7397",
    }


def test_anchors_skip_sections_without_one():
    anchors = fixture_knowledge("pypsa-earth").anchors()

    assert "topics/alpha" not in anchors
    assert anchors["carriers/generation_conversion/wind"] == "308c7397"


def test_cards_are_reread_on_every_call(tree: Path):
    handle = eur(tree)
    assert handle.topic("alpha")[0].title == "Onshore wind expansion"
    path = tree / "topics" / "alpha.yaml"
    path.write_text(path.read_text().replace("Onshore wind expansion", "Changed"))

    assert handle.topic("alpha")[0].title == "Changed"


def test_card_models_are_frozen():
    topic, _ = fixture_knowledge().topic("alpha")
    with pytest.raises(ValueError, match="frozen"):
        topic.title = "x"  # type: ignore[misc]
    assert knowledge.CARRIER_BOOKS == ("generation_conversion", "demand")
    assert knowledge.MODELS == ("pypsa-eur", "pypsa-earth")


INPUT_CARD = """\
id: grids
title: Grid inputs
models:
  - model: pypsa-eur
    version_anchor: {ref: abc1234, date: "2026-01-01"}
    files:
      - path: resources/{run}/base.csv
        source: grid
        shows: The base grid
        question: Where are the lines?
        query: {variable: s_nom, reduce: sum}
      - path: data/{technology}.geojson
        source: geometry
        shows: Regions
        question: Which regions?
        query: {}
  - model: pypsa-earth
    version_anchor: {ref: abc1234, date: "2026-01-01"}
    files: []
"""


def write_input_card(root: Path, text: str = INPUT_CARD, name: str = "grids") -> None:
    (root / "inputs").mkdir(exist_ok=True)
    (root / "inputs" / f"{name}.yaml").write_text(text)


def test_input_files_list_the_models_files(tree: Path):
    write_input_card(tree)

    files = eur(tree).input_files()

    assert [f.path for f in files] == [
        "resources/{run}/base.csv",
        "data/{technology}.geojson",
    ]
    assert files[0].source == "grid"
    assert files[0].query == {"variable": "s_nom", "reduce": "sum"}


def test_input_files_are_empty_for_a_model_the_card_lacks(tree: Path):
    write_input_card(tree, INPUT_CARD.split("  - model: pypsa-earth")[0])

    earth = Knowledge.open(tree, "pypsa-earth")
    assert earth is not None
    assert earth.input_files() == []


def test_input_files_are_empty_without_an_inputs_directory(tree: Path):
    assert eur(tree).input_files() == []


def test_input_files_are_sorted_by_card_id(tree: Path):
    write_input_card(tree, INPUT_CARD.replace("id: grids", "id: zzz"), "zzz")
    write_input_card(
        tree,
        INPUT_CARD.replace("id: grids", "id: aaa").replace("base.csv", "first.csv"),
        "aaa",
    )

    paths = [f.path for f in eur(tree).input_files()]

    assert paths[0] == "resources/{run}/first.csv"
    assert paths[2] == "resources/{run}/base.csv"


def test_anchors_carry_the_input_card(tree: Path):
    write_input_card(tree)

    assert eur(tree).anchors()["inputs/grids"] == "abc1234"


def test_a_malformed_input_card_raises(tree: Path):
    write_input_card(tree, "id: grids\ntitle: x\nmodels: nope\n")

    with pytest.raises(KnowledgeError, match="inputs/grids"):
        eur(tree).input_files()


def test_an_input_section_without_an_anchor_raises(tree: Path):
    text = INPUT_CARD.split("  - model: pypsa-earth")[0].replace(
        '    version_anchor: {ref: abc1234, date: "2026-01-01"}\n', ""
    )
    write_input_card(tree, text)

    with pytest.raises(KnowledgeError, match="inputs/grids"):
        eur(tree).input_files()

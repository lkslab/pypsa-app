"""The entity-ref parser in the refs service."""

from pypsa_app.backend.services.refs import ENTITY_REF_KINDS, parse_entity_ref_offsets


def test_parses_known_kinds_in_order_with_offsets() -> None:
    text = 'a :run{id="r1"} b :network{id="n1"} :report{id="p1"} :run{id="r1"}'

    refs = parse_entity_ref_offsets(text)

    assert [ref for _, ref in refs] == [
        ("run", "r1"),
        ("network", "n1"),
        ("report", "p1"),
        ("run", "r1"),
    ]
    assert refs[0][0] == text.index(":run")
    assert ENTITY_REF_KINDS == {"run", "network", "report"}


def test_unknown_kind_and_missing_id_stay_literal() -> None:
    assert parse_entity_ref_offsets(':task{id="x"} :run{}') == []

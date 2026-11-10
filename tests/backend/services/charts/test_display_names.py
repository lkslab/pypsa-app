"""The carrier display-name rules and their byte-equal client copy."""

import json
from pathlib import Path

import pytest

from pypsa_app.backend.services.charts import display_names
from pypsa_app.backend.services.charts.display_names import display_name

_ROOT = Path(__file__).resolve().parents[4]
_CLIENT = _ROOT / "frontend/app/src/lib/registry/carrier-names.json"
_BACKEND = Path(display_names.__file__).with_name("carrier_names.json")
_EXAMPLES = json.loads(_BACKEND.read_text(encoding="utf-8"))["examples"]


@pytest.mark.parametrize(
    "example", _EXAMPLES, ids=[f"{e['name']}|{e['dimension']}" for e in _EXAMPLES]
)
def test_examples(example: dict[str, str]) -> None:
    assert display_name(example["name"], example["dimension"]) == example["expected"]


def test_tables_are_byte_equal() -> None:
    assert _CLIENT.read_bytes() == _BACKEND.read_bytes()


def test_default_dimension_is_carrier() -> None:
    assert display_name("AC") == "AC"
    assert display_name("AC", "bus_carrier") == "Electricity"

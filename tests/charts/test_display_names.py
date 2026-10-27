"""The carrier naming convention: the backend's table is the client's, and
both letter the documented examples alike (the client runs the same list in
`carrier-names.test.ts`)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pypsa_app.backend.services.charts.display_names import display_name

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "src/pypsa_app/backend/services/charts/carrier_names.json"
CLIENT = ROOT / "frontend/app/src/lib/registry/carrier-names.json"
EXAMPLES = json.loads(BACKEND.read_text(encoding="utf-8"))["examples"]


def test_client_table_is_the_backend_table() -> None:
    assert CLIENT.read_bytes() == BACKEND.read_bytes()


@pytest.mark.parametrize(
    ("name", "dimension", "shown"), EXAMPLES, ids=[e[0] for e in EXAMPLES]
)
def test_letters_the_documented_examples(
    name: str, dimension: str | None, shown: str
) -> None:
    assert display_name(name, dimension) == shown

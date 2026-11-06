"""The pypsa-eur pin trio on the checked-out repo and knowledge tree.

The profile's `pinned_ref`, the `workflows/pypsa-eur` gitlink and every
pypsa-eur topic, carrier and method card's anchor (read through
`Knowledge.anchors()`) must name one commit, so a fork bump without the
knowledge re-anchor fails here at merge rather than in a usage run. The rule is
`pin_trio` in scripts/preflight.py, the same one the preflight's repo rows
apply. Skipped when the submodule is not fetched, and a failure instead under
REQUIRE_KNOWLEDGE_TESTS=1 (see tests/conftest.py).
"""

from pathlib import Path

import pytest

from pypsa_app.backend.settings import KNOWLEDGE_ROOT
from tests.support.scripts import load_script

pytestmark = pytest.mark.knowledge

REPO_ROOT = Path(__file__).resolve().parents[2]
preflight = load_script(REPO_ROOT / "scripts" / "preflight.py")


def test_pypsa_eur_pin_trio_agrees():
    trio = preflight.pin_trio(REPO_ROOT, KNOWLEDGE_ROOT)

    assert trio.agree, trio.describe()

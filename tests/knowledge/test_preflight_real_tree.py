"""The pypsa-eur pin trio on the checked-out repo and the shipped cards.

The profile's `pinned_ref` and every pypsa-eur card anchor (from
`Knowledge.anchors()`) must name one commit, so a fork bump without the
knowledge re-anchor fails here at merge rather than in a usage run.
"""

from pathlib import Path

from knowledge import default_root
from tests.support.scripts import load_script

REPO_ROOT = Path(__file__).resolve().parents[2]
preflight = load_script(REPO_ROOT / "scripts" / "preflight.py")


def test_pypsa_eur_pin_trio_agrees():
    trio = preflight.pin_trio(REPO_ROOT, default_root())

    assert trio.agree, trio.describe()

"""The pypsa-eur pin the preflight reads from the shipped manifest."""

import re
from pathlib import Path

from knowledge import default_root
from tests.support.scripts import load_script

REPO_ROOT = Path(__file__).resolve().parents[2]
preflight = load_script(REPO_ROOT / "scripts" / "preflight.py")


def test_pypsa_eur_manifest_carries_a_full_commit_pin():
    pin, error = preflight.read_pin(default_root())

    assert error is None
    assert pin is not None
    assert re.fullmatch(r"[0-9a-f]{40}", pin)

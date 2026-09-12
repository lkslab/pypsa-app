"""The default workflow repo and ref settings pin the private fork checkout.

default_workflow_ref must track the workflows/pypsa-eur submodule gitlink, so
this test reads that gitlink straight from git instead of hardcoding the sha,
and skips when the checkout has none (e.g. an sdist build with no .git).
"""

import subprocess
from pathlib import Path

import pytest

from pypsa_app.backend.settings import Settings

REPO_ROOT = Path(__file__).resolve().parents[1]


def _submodule_pin() -> str | None:
    result = subprocess.run(
        ["git", "ls-tree", "HEAD", "workflows/pypsa-eur"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0 or not result.stdout.strip():
        return None
    # "160000 commit <sha>\tworkflows/pypsa-eur"
    fields = result.stdout.strip().split()
    return fields[2] if len(fields) >= 3 else None


def test_default_workflow_ref_matches_the_submodule_gitlink() -> None:
    pin = _submodule_pin()
    if pin is None:
        pytest.skip("no git checkout with the workflows/pypsa-eur gitlink")
    assert Settings().default_workflow_ref == pin


def test_default_workflow_repo_is_the_private_fork() -> None:
    assert Settings().default_workflow_repo == "https://github.com/lkslab/pypsa-eur"

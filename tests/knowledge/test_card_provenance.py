"""Every `path:symbol` provenance entry of the shipped carriers against the fork."""

import os
import subprocess
from pathlib import Path

import pytest

from knowledge import Knowledge, default_root
from pypsa_app.backend.workflows.profile import get_profile
from tests.support.provenance import Entry, provenance_entries, unresolved

REPO_ROOT = Path(__file__).resolve().parents[2]
FORK_ROOT = REPO_ROOT / "workflows" / "pypsa-eur"

# Resolver details, not regressions: a comma list, a `def get(...)` signature and
# a symbol the fork spells differently.
KNOWN_UNRESOLVED = {
    ("carriers/demand/land-transport-demand", "where[1].provenance"),
    ("carriers/demand/demand-scenarios-and-growth", "out_of_box.provenance"),
    ("carriers/generation_conversion/beccs", "levers[9].provenance"),
}


def _fork(tmp_path: Path) -> Path:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "config").mkdir()
    (tmp_path / "scripts" / "mod.py").write_text(
        "import x\n\n\ndef add_thing(n, flag=1):\n    return x.run(mode='fast')\n\n"
        "class Maker:\n    pass\n\nNAME = 'solve_network_step'\n"
    )
    (tmp_path / "config" / "config.default.yaml").write_text(
        "sector:\n  allam_cycle_gas: true\n"
    )
    return tmp_path


def _entry(path: str, symbol: str) -> Entry:
    return Entry("carriers/demand/c", "levers[0].provenance", path, symbol)


@pytest.mark.parametrize(
    ("path", "symbol"),
    [
        ("scripts/mod.py", "add_thing"),
        ("scripts/mod.py", "Maker"),
        ("scripts/mod.py", "flag"),
        ("scripts/mod.py", "mode"),
        ("scripts/mod.py", "solve_network_step"),
        ("config/config.default.yaml", "allam_cycle_gas"),
        ("config/config.default.yaml", "sector.allam_cycle_gas"),
    ],
)
def test_resolves(tmp_path: Path, path: str, symbol: str) -> None:
    assert unresolved([_entry(path, symbol)], _fork(tmp_path)) == []


@pytest.mark.parametrize(
    ("path", "symbol"),
    [("scripts/gone.py", "add_thing"), ("scripts/mod.py", "nothing_here")],
)
def test_reports_missing_path_and_symbol(
    tmp_path: Path, path: str, symbol: str
) -> None:
    entry = _entry(path, symbol)
    assert unresolved([entry], _fork(tmp_path)) == [entry]


def test_report_names_card_and_field() -> None:
    entry = _entry("a.py", "f")
    assert "carriers/demand/c" in str(entry)
    assert "levers[0].provenance" in str(entry)


def test_parsing_skips_bare_parts_and_data_paths(tmp_path: Path) -> None:
    from tests.support.provenance import parse

    parts = parse("note without colon; data/x.csv:col; scripts/mod.py:add_thing")
    assert parts == [("scripts/mod.py", "add_thing")]


def _fork_skip_reason() -> str | None:
    profile = get_profile("pypsa-eur")
    assert profile is not None
    if not (FORK_ROOT / "Snakefile").exists():
        return f"no fork checkout at {FORK_ROOT}; run make deps"
    head = subprocess.run(
        ["git", "-C", str(FORK_ROOT), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    if head != profile.pinned_ref:
        return f"fork HEAD {head[:8]} differs from pinned_ref {profile.pinned_ref[:8]}"
    return None


@pytest.mark.fork
def test_provenance_resolves_in_the_fork() -> None:
    reason = _fork_skip_reason()
    if reason is not None:
        if os.environ.get("REQUIRE_FORK_TESTS") == "1":
            pytest.fail(reason)
        pytest.skip(reason)
    handle = Knowledge.open(default_root(), "pypsa-eur")
    assert handle is not None
    bad = unresolved(provenance_entries(handle), FORK_ROOT)
    found = {(e.card, e.field) for e in bad}

    new = [str(e) for e in bad if (e.card, e.field) not in KNOWN_UNRESOLVED]
    assert not new, "unresolved provenance:\n" + "\n".join(new)
    healed = sorted(KNOWN_UNRESOLVED - found)
    assert not healed, (
        f"pinned entries now resolve, drop from KNOWN_UNRESOLVED: {healed}"
    )

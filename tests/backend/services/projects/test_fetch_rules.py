"""The fetch outcome rules, as a table over `decide_fetch`."""

from __future__ import annotations

import pytest

from pypsa_app.backend.services.projects.file_state import FileState
from pypsa_app.backend.services.projects.fill import Settle, decide_fetch
from pypsa_app.backend.workdir.manifest import ManifestEntry
from runner.mirrorfiles import FetchOutcome

ENTRY = ManifestEntry(
    path="a.nc", kind="file", size=7, mtime=0.0, hash="h", link_target=None, source="s"
)
HASHLESS = ENTRY.model_copy(update={"hash": None})


def _outcome(**kw: object) -> FetchOutcome:
    return FetchOutcome(**{"path": "a.nc", "digest": "d", "expected": "d", **kw})


def _live(run_id: str) -> FileState:
    return FileState("a.nc", "live", size=7, source="s", run_id=run_id)


@pytest.mark.parametrize(
    ("entry", "outcome", "before", "after", "expected"),
    [
        (ENTRY, _outcome(), None, None, Settle("d", "d", mismatch=False)),
        (ENTRY, _outcome(expected="x"), None, None, Settle("d", "x", mismatch=True)),
        (ENTRY, _outcome(expected="x"), "r1", None, _live("r1")),
        (ENTRY, _outcome(expected="x"), None, "r2", _live("r2")),
        (
            ENTRY,
            _outcome(stored=False),
            None,
            None,
            FileState("a.nc", "remote", size=7, source="s"),
        ),
        (ENTRY, _outcome(stored=False), None, "r2", _live("r2")),
        (
            HASHLESS,
            _outcome(expected=None),
            None,
            None,
            Settle("d", None, mismatch=False),
        ),
    ],
    ids=[
        "match",
        "mismatch-idle",
        "mismatch-live-before",
        "mismatch-live-after",
        "unstored-idle",
        "unstored-live",
        "hashless",
    ],
)
def test_decide_fetch(entry, outcome, before, after, expected):
    assert decide_fetch(entry, outcome, before, lambda: after) == expected


def _boom() -> str | None:
    raise AssertionError("running_id must not be called")


@pytest.mark.parametrize(
    "outcome", [None, _outcome(digest=None)], ids=["no-outcome", "no-digest"]
)
def test_missing_never_looks_up_the_run(outcome):
    assert decide_fetch(ENTRY, outcome, "r1", _boom) == FileState(
        "a.nc", "missing", source="s"
    )

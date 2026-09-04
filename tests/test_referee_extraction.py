"""check_extraction: do a bundle's extraction scripts run, and do they
emit what they declared?

Scripts run as subprocesses of `sys.executable` against tmp_path workdirs,
so these are tiny hand-written scripts, not real extraction code.
run_extraction only forwards --network/--outdir, it never inspects the
network itself.
"""

from pathlib import Path

import pytest

from pypsa_app.backend.referee import extraction as extraction_mod
from pypsa_app.backend.referee.bundle import (
    Bundle,
    Extraction,
    ExtractionCitation,
    ExtractionOutput,
    Iteration,
    Trigger,
    VersionAnchor,
)
from pypsa_app.backend.referee.extraction import check_extraction_static, run_extraction
from pypsa_app.backend.referee.verdict import Verdict

PASS_SCRIPT = """\
import argparse
import csv
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--network", required=True)
parser.add_argument("--outdir", required=True)
args = parser.parse_args()

outdir = Path(args.outdir)
outdir.mkdir(parents=True, exist_ok=True)
with (outdir / "result.csv").open("w", newline="") as fh:
    writer = csv.writer(fh)
    writer.writerow(["carrier", "capacity"])
    writer.writerow(["onwind", "4.0"])
"""

WRONG_COLUMNS_SCRIPT = """\
import argparse
import csv
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--network", required=True)
parser.add_argument("--outdir", required=True)
args = parser.parse_args()

outdir = Path(args.outdir)
outdir.mkdir(parents=True, exist_ok=True)
with (outdir / "result.csv").open("w", newline="") as fh:
    writer = csv.writer(fh)
    writer.writerow(["carrier"])
    writer.writerow(["onwind"])
"""

EMPTY_OUTPUT_SCRIPT = """\
import argparse
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--network", required=True)
parser.add_argument("--outdir", required=True)
args = parser.parse_args()

outdir = Path(args.outdir)
outdir.mkdir(parents=True, exist_ok=True)
(outdir / "result.csv").write_text("")
"""

HEADERLESS_CSV_SCRIPT = """\
import argparse
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--network", required=True)
parser.add_argument("--outdir", required=True)
args = parser.parse_args()

outdir = Path(args.outdir)
outdir.mkdir(parents=True, exist_ok=True)
(outdir / "result.csv").write_text("\\n")
"""

INVALID_JSON_SCRIPT = """\
import argparse
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--network", required=True)
parser.add_argument("--outdir", required=True)
args = parser.parse_args()

outdir = Path(args.outdir)
outdir.mkdir(parents=True, exist_ok=True)
(outdir / "result.json").write_text("{not valid json")
"""

NOOP_SCRIPT = """\
import argparse

parser = argparse.ArgumentParser()
parser.add_argument("--network", required=True)
parser.add_argument("--outdir", required=True)
parser.parse_args()
"""

FAIL_SCRIPT = """\
import sys
print("boom", file=sys.stderr)
sys.exit(1)
"""

SLEEP_SCRIPT = """\
import time
time.sleep(5)
"""


def _bundle(entries: list[Extraction]) -> Bundle:
    return Bundle(
        schema_version="1",
        problem="test",
        model="pypsa-eur",
        version_anchor=VersionAnchor(ref="abc123", date="2026-01-01"),
        iterations=[
            Iteration(id=1, trigger=Trigger(kind="initial"), extraction=entries)
        ],
    )


def _entry(script: str, outputs: list[ExtractionOutput] | None = None) -> Extraction:
    return Extraction(
        script=script,
        outputs=outputs or [],
        justified_by=ExtractionCitation(book="extraction", metric="capacity"),
    )


def _codes(verdict: Verdict, level: str) -> list[str]:
    return [f.code for f in verdict.findings if f.level == level]


def _write_script(workdir: Path, name: str, body: str) -> None:
    (workdir / name).write_text(body)


# --- check_extraction_static -------------------------------------------------


def test_static_passes_with_existing_script_and_citation(tmp_path: Path) -> None:
    _write_script(tmp_path, "extract.py", PASS_SCRIPT)
    bundle = _bundle([_entry("extract.py")])

    verdict = check_extraction_static(bundle, tmp_path)

    assert "citation" in _codes(verdict, "pass")
    assert not verdict.failed


def test_static_fails_script_missing(tmp_path: Path) -> None:
    bundle = _bundle([_entry("missing.py")])

    verdict = check_extraction_static(bundle, tmp_path)

    assert "script-missing" in _codes(verdict, "fail")


def test_static_fails_script_path_when_escaping_workdir(tmp_path: Path) -> None:
    bundle = _bundle([_entry("../x.py")])

    verdict = check_extraction_static(bundle, tmp_path)

    assert "script-path" in _codes(verdict, "fail")


def test_static_fails_script_path_when_absolute(tmp_path: Path) -> None:
    bundle = _bundle([_entry("/etc/passwd")])

    verdict = check_extraction_static(bundle, tmp_path)

    assert "script-path" in _codes(verdict, "fail")


def test_static_skips_iteration_without_extraction(tmp_path: Path) -> None:
    bundle = _bundle([])

    verdict = check_extraction_static(bundle, tmp_path)

    assert len(verdict.findings) == 1
    assert verdict.findings[0].code == "no-extraction"
    assert verdict.findings[0].level == "skip"


# --- run_extraction -----------------------------------------------------------


def test_run_extraction_ok_script_and_output(tmp_path: Path) -> None:
    _write_script(tmp_path, "extract.py", PASS_SCRIPT)
    output = ExtractionOutput(path="result.csv", contract="columns: carrier, capacity")
    entry = _entry("extract.py", outputs=[output])
    bundle = _bundle([entry])

    verdict = run_extraction(
        bundle, tmp_path, tmp_path / "network.nc", tmp_path / "out"
    )

    assert "script-ran" in _codes(verdict, "pass")
    assert "output" in _codes(verdict, "pass")
    assert not verdict.failed


def test_run_extraction_missing_output(tmp_path: Path) -> None:
    _write_script(tmp_path, "noop.py", NOOP_SCRIPT)
    output = ExtractionOutput(path="result.csv", contract="")
    entry = _entry("noop.py", outputs=[output])
    bundle = _bundle([entry])

    verdict = run_extraction(
        bundle, tmp_path, tmp_path / "network.nc", tmp_path / "out"
    )

    assert "output-missing" in _codes(verdict, "fail")


def test_run_extraction_empty_output(tmp_path: Path) -> None:
    _write_script(tmp_path, "empty.py", EMPTY_OUTPUT_SCRIPT)
    output = ExtractionOutput(path="result.csv", contract="")
    entry = _entry("empty.py", outputs=[output])
    bundle = _bundle([entry])

    verdict = run_extraction(
        bundle, tmp_path, tmp_path / "network.nc", tmp_path / "out"
    )

    assert "output-empty" in _codes(verdict, "fail")


def test_run_extraction_headerless_csv_is_unparseable(tmp_path: Path) -> None:
    _write_script(tmp_path, "headerless.py", HEADERLESS_CSV_SCRIPT)
    entry = _entry(
        "headerless.py", outputs=[ExtractionOutput(path="result.csv", contract="")]
    )
    bundle = _bundle([entry])

    verdict = run_extraction(
        bundle, tmp_path, tmp_path / "network.nc", tmp_path / "out"
    )

    assert "output-unparseable" in _codes(verdict, "fail")


def test_run_extraction_invalid_json_is_unparseable(tmp_path: Path) -> None:
    _write_script(tmp_path, "invalid.py", INVALID_JSON_SCRIPT)
    entry = _entry(
        "invalid.py", outputs=[ExtractionOutput(path="result.json", contract="")]
    )
    bundle = _bundle([entry])

    verdict = run_extraction(
        bundle, tmp_path, tmp_path / "network.nc", tmp_path / "out"
    )

    assert "output-unparseable" in _codes(verdict, "fail")


def test_run_extraction_contract_columns_mismatch(tmp_path: Path) -> None:
    _write_script(tmp_path, "wrong.py", WRONG_COLUMNS_SCRIPT)
    output = ExtractionOutput(path="result.csv", contract="columns: carrier, capacity")
    entry = _entry("wrong.py", outputs=[output])
    bundle = _bundle([entry])

    verdict = run_extraction(
        bundle, tmp_path, tmp_path / "network.nc", tmp_path / "out"
    )

    fail = next(f for f in verdict.findings if f.code == "contract-columns")
    assert "capacity" in fail.msg


def test_run_extraction_script_failed_carries_stderr_tail(tmp_path: Path) -> None:
    _write_script(tmp_path, "fail.py", FAIL_SCRIPT)
    entry = _entry("fail.py")
    bundle = _bundle([entry])

    verdict = run_extraction(
        bundle, tmp_path, tmp_path / "network.nc", tmp_path / "out"
    )

    fail = next(f for f in verdict.findings if f.code == "script-failed")
    assert "boom" in fail.msg


def test_run_extraction_script_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(extraction_mod, "EXTRACTION_TIMEOUT_S", 0.2)
    _write_script(tmp_path, "sleep.py", SLEEP_SCRIPT)
    entry = _entry("sleep.py")
    bundle = _bundle([entry])

    verdict = run_extraction(
        bundle, tmp_path, tmp_path / "network.nc", tmp_path / "out"
    )

    assert "script-timeout" in _codes(verdict, "fail")


def test_run_extraction_skips_iteration_without_extraction(tmp_path: Path) -> None:
    bundle = _bundle([])

    verdict = run_extraction(
        bundle, tmp_path, tmp_path / "network.nc", tmp_path / "out"
    )

    assert len(verdict.findings) == 1
    assert verdict.findings[0].code == "no-extraction"
    assert verdict.findings[0].level == "skip"

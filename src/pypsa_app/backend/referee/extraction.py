"""The extraction check: do a bundle's extraction scripts run, and do they
emit what they declared?

Ported from zygon's referee/check_extraction.py, split into the two halves
the app's harness needs at different times: `check_extraction_static` runs
pre-dispatch (script exists, citation shape), `run_extraction` runs
post-run (the script actually executes and its declared outputs parse).
Both scope to the bundle's newest iteration, zygon's own default. Script
paths in the bundle are workdir-relative; `_resolve_script` rejects an
absolute path or one that escapes the workdir after resolution.

Not ported: the CLI/--json surface, the ZYGON_PYTHON interpreter override
(scripts always run under `sys.executable`, the app's own interpreter),
and metric resolution against the extraction/metrics book (it does not
exist yet -- a citation only needs book and metric present, same
deferral zygon itself carries).
"""

import csv
import json
import subprocess
import sys
from pathlib import Path

from pypsa_app.backend.referee.bundle import Bundle, Extraction, Iteration
from pypsa_app.backend.referee.verdict import Verdict

EXTRACTION_TIMEOUT_S = 600


def _newest_iteration(bundle: Bundle) -> Iteration:
    return max(bundle.iterations, key=lambda iteration: iteration.id)


def _resolve_script(script: str, workdir: Path) -> Path | None:
    """The script's absolute path, or None when it is absolute in the
    bundle or escapes the workdir after resolution."""
    raw = Path(script)
    if raw.is_absolute():
        return None
    workdir_resolved = workdir.resolve()
    resolved = (workdir_resolved / raw).resolve()
    if resolved != workdir_resolved and workdir_resolved not in resolved.parents:
        return None
    return resolved


def check_extraction_static(bundle: Bundle, workdir: Path) -> Verdict:
    """Pre-dispatch: do the declared scripts exist and carry a citation
    shape? Pure: bundle + workdir in, verdict out."""
    verdict = Verdict(checker="extraction")
    iteration = _newest_iteration(bundle)
    entries = iteration.extraction
    if not entries:
        verdict.skip(
            "no-extraction", f"iteration {iteration.id} declares no extraction"
        )
        return verdict

    for entry in entries:
        label = entry.script
        script = _resolve_script(entry.script, workdir)
        if script is None:
            verdict.fail(
                "script-path",
                f"{label}: path must be workdir-relative and not escape it",
            )
            continue
        if not script.is_file():
            verdict.fail("script-missing", f"{label}: not found under workdir")
            continue

        jb = entry.justified_by
        if not (jb.book and jb.metric):
            verdict.fail(
                "citation-missing", f"{label}: extraction must cite book + metric"
            )
        else:
            verdict.ok("citation", f"{label}: metric citation resolves")

    return verdict


def _check_output(path: Path, contract: str, verdict: Verdict, label: str) -> None:
    """One declared output, validated by basename in the script's outdir."""
    if not path.is_file():
        verdict.fail(
            "output-missing", f"{label}: declared output {path.name} was not written"
        )
        return
    if path.stat().st_size == 0:
        verdict.fail("output-empty", f"{label}: {path.name} is empty")
        return
    try:
        if path.suffix == ".csv":
            with path.open() as fh:
                header = next(csv.reader(fh), None)
            if not header:
                verdict.fail(
                    "output-unparseable", f"{label}: {path.name} has no header row"
                )
                return
            if contract and "columns:" in contract:
                wanted = {
                    column.strip()
                    for column in contract.split("columns:", 1)[1].split(",")
                    if column.strip()
                }
                missing = wanted - set(header)
                if missing:
                    verdict.fail(
                        "contract-columns",
                        f"{label}: {path.name} missing declared columns "
                        f"{sorted(missing)} (has {header})",
                    )
                    return
        elif path.suffix == ".json":
            json.loads(path.read_text())
    except Exception as e:  # noqa: BLE001
        verdict.fail(
            "output-unparseable", f"{label}: {path.name}: {type(e).__name__}: {e}"
        )
        return
    verdict.ok("output", f"{label}: {path.name} present and parses")


def run_extraction(
    bundle: Bundle, workdir: Path, network_path: Path, outdir: Path
) -> Verdict:
    """Post-run: execute the newest iteration's extraction scripts against
    the run's network and validate their declared outputs. Pure: bundle +
    workdir + network path + outdir in, verdict out."""
    verdict = Verdict(checker="extraction")
    iteration = _newest_iteration(bundle)
    entries: list[Extraction] = iteration.extraction
    if not entries:
        verdict.skip(
            "no-extraction", f"iteration {iteration.id} declares no extraction"
        )
        return verdict

    outdir.mkdir(parents=True, exist_ok=True)

    for entry in entries:
        label = entry.script
        script = _resolve_script(entry.script, workdir)
        if script is None:
            verdict.fail(
                "script-path",
                f"{label}: path must be workdir-relative and not escape it",
            )
            continue
        if not script.is_file():
            verdict.fail("script-missing", f"{label}: not found under workdir")
            continue

        try:
            proc = subprocess.run(  # noqa: S603
                [
                    sys.executable,
                    str(script),
                    "--network",
                    str(network_path),
                    "--outdir",
                    str(outdir),
                ],
                capture_output=True,
                text=True,
                timeout=EXTRACTION_TIMEOUT_S,
                cwd=workdir,
                check=False,
            )
        except subprocess.TimeoutExpired:
            verdict.fail("script-timeout", f"{label}: exceeded {EXTRACTION_TIMEOUT_S}s")
            continue

        if proc.returncode != 0:
            tail = "\n".join((proc.stderr or proc.stdout or "").splitlines()[-10:])
            verdict.fail("script-failed", f"{label}: exit {proc.returncode}:\n{tail}")
            continue
        verdict.ok("script-ran", f"{label}: completed against {network_path.name}")

        for out in entry.outputs:
            _check_output(outdir / Path(out.path).name, out.contract, verdict, label)

    return verdict

"""Self-contained IPython cell driver for report cell execution.

Stdlib + IPython + optional matplotlib only, no app imports: this script
ships as sandbox-runnable code, driven by `agent.cell_run.run_cells` through
the generic `stream_script` seam, never imported by the app itself.

Reads a JSON payload from argv[1]: `{"cells": [{"index", "hash", "code"}, ...],
"networks": {name: record_path}}`. Runs each cell in one persistent
`InteractiveShell`, writing `{"event": "started", "index", "hash"}` to stdout
before each cell and one NDJSON line per finished cell after it:
`{"index", "hash", "ok", "outputs": [<Jupyter output objects>]}`. Stops after
the first cell whose `ok` is false. Always exits 0: a cell's own failure is
reported in its line, not the process exit code.

The NDJSON stream owns fd 1: at startup the driver dups the original fd 1
aside as `protocol_fd` and points fd 1 at fd 2, so anything a cell writes
straight to the raw file descriptor (a subprocess it launches, a C
extension, `os.write(1, ...)`) lands in the stderr tail instead of splicing
raw bytes into the middle of an NDJSON line. `capture_output` only swaps the
Python-level `sys.stdout`/`sys.stderr` objects, so a cell's `print()` is
unaffected by the dup2 - it's still captured as that cell's `stream` output.
"""

import atexit
import base64
import io
import json
import os
import shutil
import sys
import tempfile
import traceback
from pathlib import Path
from typing import Any, cast

# Must run before IPython (or matplotlib) pulls in a GUI backend that needs a
# display this headless driver never has.
os.environ.setdefault("MPLBACKEND", "Agg")

# IPython otherwise creates $HOME/.ipython/profile_default itself the moment
# a shell is instantiated - shared and writable across every user under
# `unsafe-process`. Pointing IPYTHONDIR at a throwaway per-run directory
# before IPython is imported keeps that write off the invoking user's real
# home entirely, the same rationale as disabling history in `_build_shell`.
os.environ["IPYTHONDIR"] = tempfile.mkdtemp(prefix="pypsa-app-ipython-")

from IPython.core.displayhook import DisplayHook
from IPython.core.interactiveshell import InteractiveShell
from IPython.utils.capture import capture_output
from traitlets.config import Config

# Removed here, rather than left for the OS's own tmp reaper: this driver is
# a fresh process per run under `unsafe-process`, so a long-lived agent
# container would otherwise leak one IPYTHONDIR per run indefinitely.
atexit.register(shutil.rmtree, os.environ["IPYTHONDIR"], ignore_errors=True)


class _QuietDisplayHook(DisplayHook):
    """Fills `ExecutionResult.result` without IPython's own text/prompt
    printing. `write_format_data` runs inside `capture_output`'s window, so it
    stashes the formatted mime bundle here instead of publishing it; the
    driver reads it back as the cell's `execute_result` output rather than
    re-formatting the value after the capture window has already closed
    (formatting can itself print, and that second run wouldn't be captured)."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)  # type: ignore[no-untyped-call]
        self.captured_format_data: tuple[dict[str, Any], dict[str, Any]] | None = None

    def write_output_prompt(self) -> None:
        return None

    def write_format_data(
        self,
        format_dict: dict[str, Any],
        md_dict: dict[str, Any] | None = None,
    ) -> None:
        self.captured_format_data = (format_dict, md_dict or {})


class _QuietShell(InteractiveShell):
    """An `InteractiveShell` that never prints its own text: every output
    this driver reports is built explicitly from `run_cell`'s result, not
    IPython's own stdout writes (the `Out[n]:` prompt, a colored traceback)."""

    displayhook_class = _QuietDisplayHook

    def showtraceback(
        self,
        *args: Any,  # noqa: ARG002 InteractiveShell interface, unused when quiet
        **kwargs: Any,  # noqa: ARG002 same
    ) -> None:
        return None

    def showsyntaxerror(
        self,
        *args: Any,  # noqa: ARG002 InteractiveShell interface, unused when quiet
        **kwargs: Any,  # noqa: ARG002 same
    ) -> None:
        # Mirrors showtraceback above: a syntax/indentation error still builds
        # `result.error_before_exec` (run_cell does that regardless), this
        # only suppresses the ANSI-coloured traceback print that would
        # otherwise land in the cell's stream output.
        return None


def _build_shell() -> _QuietShell:
    """One process-lifetime `_QuietShell`, history persistence disabled.

    The default `HistoryManager` writes every cell's code to a
    `history.sqlite` under `$HOME/.ipython/`, shared across users under
    `unsafe-process`. Disabling it through config (rather than a hist_file
    path) means `HistoryManager.init_db` never opens a database at all.
    """
    config = Config()
    config.HistoryManager.enabled = False
    return _QuietShell.instance(config=config)


def _b64_bundle(data: dict[str, Any]) -> dict[str, Any]:
    """Base64-encode any raw bytes values so the mime bundle JSON-serializes."""
    return {
        mime: base64.b64encode(value).decode("ascii")
        if isinstance(value, bytes)
        else value
        for mime, value in data.items()
    }


def _figure_outputs() -> list[dict[str, Any]]:
    """Every open matplotlib figure, as a `display_data` PNG, closed after.

    Only once a cell imported pyplot itself: `plt.get_fignums()` tracks
    pyplot-managed figures only, and importing it unasked costs a
    non-plotting run up to two seconds.
    """
    if "matplotlib.pyplot" not in sys.modules:
        return []
    import matplotlib.pyplot as plt  # noqa: PLC0415 already imported by a cell

    outputs = []
    for num in plt.get_fignums():
        fig = plt.figure(num)
        buf = io.BytesIO()
        fig.savefig(buf, format="png")
        outputs.append(
            {
                "output_type": "display_data",
                "data": {"image/png": base64.b64encode(buf.getvalue()).decode("ascii")},
                "metadata": {},
            }
        )
        plt.close(fig)
    return outputs


def _run_cell(shell: _QuietShell, code: str) -> tuple[list[dict[str, Any]], bool]:
    hook = cast("_QuietDisplayHook", shell.displayhook)
    hook.captured_format_data = None
    with capture_output(display=True) as captured:
        result = shell.run_cell(code, store_history=True)  # type: ignore[no-untyped-call]

    outputs: list[dict[str, Any]] = []
    if captured.stdout:
        outputs.append(
            {"output_type": "stream", "name": "stdout", "text": captured.stdout}
        )
    if captured.stderr:
        outputs.append(
            {"output_type": "stream", "name": "stderr", "text": captured.stderr}
        )

    outputs.extend(
        {
            "output_type": "display_data",
            "data": _b64_bundle(rich.data),
            "metadata": rich.metadata,
        }
        for rich in captured.outputs
    )

    if hook.captured_format_data is not None:
        data, metadata = hook.captured_format_data
        outputs.append(
            {
                "output_type": "execute_result",
                "data": _b64_bundle(data),
                "metadata": metadata,
            }
        )

    error = result.error_in_exec or result.error_before_exec
    if error is not None:
        outputs.append(
            {
                "output_type": "error",
                "ename": type(error).__name__,
                "evalue": str(error),
                "traceback": traceback.format_exception(
                    type(error), error, error.__traceback__
                ),
            }
        )

    outputs.extend(_figure_outputs())
    return outputs, result.success


def _write_full(fd: int, data: bytes) -> None:
    """`os.write(fd, data)`, retried until every byte lands.

    A signal-interrupted write can return short (PEP 475 only retries an
    `EINTR` that wrote nothing at all), which would otherwise splice an
    NDJSON line in two.
    """
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        view = view[written:]


def main() -> int:
    # Reserve the real fd 1 for the NDJSON protocol before anything else runs,
    # then point fd 1 itself at fd 2: a cell writing straight to the raw file
    # descriptor 1 (a subprocess it launches, a C extension, `os.write(1,
    # ...)`) now lands in the stderr tail instead of corrupting the protocol
    # stream. Python-level `sys.stdout` writes (a cell's `print()`) are
    # unaffected - `capture_output` swaps that object, never fd 1 itself.
    protocol_fd = os.dup(1)
    os.dup2(2, 1)

    payload = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    shell = _build_shell()
    shell.user_ns["networks"] = payload.get("networks", {})

    for cell in payload["cells"]:
        started = {"event": "started", "index": cell["index"], "hash": cell["hash"]}
        _write_full(protocol_fd, (json.dumps(started) + "\n").encode("utf-8"))
        outputs, ok = _run_cell(shell, cell["code"])
        line = {
            "index": cell["index"],
            "hash": cell["hash"],
            "ok": ok,
            "outputs": outputs,
        }
        _write_full(protocol_fd, (json.dumps(line) + "\n").encode("utf-8"))
        if not ok:
            break
    return 0


if __name__ == "__main__":
    sys.exit(main())

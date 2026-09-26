"""Self-contained IPython cell driver for report cell execution.

Stdlib + IPython + optional matplotlib only, no app imports: this script
ships as sandbox-runnable code, driven by `agent.cell_run.run_cells` through
the generic `stream_script` seam, never imported by the app itself.

Reads a JSON payload from argv[1]: `{"cells": [{"index", "hash", "code"}, ...],
"networks": {name: record_path}}`. Runs each cell in one persistent
`InteractiveShell`, writing one NDJSON line per finished cell to stdout:
`{"index", "hash", "ok", "outputs": [<Jupyter output objects>]}`. Stops after
the first cell whose `ok` is false. Always exits 0: a cell's own failure is
reported in its line, not the process exit code.
"""

import base64
import io
import json
import os
import sys
import traceback
from pathlib import Path
from typing import Any

# Must run before IPython (or matplotlib) pulls in a GUI backend that needs a
# display this headless driver never has.
os.environ.setdefault("MPLBACKEND", "Agg")

from IPython.core.displayhook import DisplayHook
from IPython.core.interactiveshell import InteractiveShell
from IPython.utils.capture import capture_output


class _QuietDisplayHook(DisplayHook):
    """Fills `ExecutionResult.result` without IPython's own text/prompt
    printing: the driver formats that value into its own `execute_result`
    output instead, so a cell's auto-printed expression never leaks into its
    `stream` output."""

    def write_output_prompt(self) -> None:
        return None

    def write_format_data(
        self,
        format_dict: dict[str, Any],  # noqa: ARG002 DisplayHook interface, unused when quiet
        md_dict: dict[str, Any] | None = None,  # noqa: ARG002 same
    ) -> None:
        return None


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


def _b64_bundle(data: dict[str, Any]) -> dict[str, Any]:
    """Base64-encode any raw bytes values so the mime bundle JSON-serializes."""
    return {
        mime: base64.b64encode(value).decode("ascii")
        if isinstance(value, bytes)
        else value
        for mime, value in data.items()
    }


def _figure_outputs() -> list[dict[str, Any]]:
    """Every open matplotlib figure, as a `display_data` PNG, closed after."""
    try:
        import matplotlib.pyplot as plt  # noqa: PLC0415 optional dependency, guarded here
    except ImportError:
        return []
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


def _run_cell(shell: InteractiveShell, code: str) -> tuple[list[dict[str, Any]], bool]:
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

    # display_formatter is only None before InteractiveShell finishes its own
    # init, never true for a shell this driver has already run a cell on.
    if result.result is not None and shell.display_formatter is not None:
        data, metadata = shell.display_formatter.format(  # type: ignore[no-untyped-call]
            result.result
        )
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


def main() -> int:
    payload = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    shell = _QuietShell.instance()
    shell.user_ns["networks"] = payload.get("networks", {})

    for cell in payload["cells"]:
        outputs, ok = _run_cell(shell, cell["code"])
        line = {
            "index": cell["index"],
            "hash": cell["hash"],
            "ok": ok,
            "outputs": outputs,
        }
        sys.stdout.write(json.dumps(line) + "\n")
        sys.stdout.flush()
        if not ok:
            break
    return 0


if __name__ == "__main__":
    sys.exit(main())

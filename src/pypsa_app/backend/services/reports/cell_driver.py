"""Self-contained IPython cell driver for report cell execution.

Stdlib, IPython and optional matplotlib only, no app imports. `cell_run.run_cells`
replaces the `CELLS_JSON` line and runs it through `stream_script`.

Each cell runs in one persistent `InteractiveShell`, with a `started` NDJSON line
before it and a result line after. Stops after the first failed cell and always
exits 0.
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
from typing import Any, cast

# set before a GUI backend can be picked, there is no display
os.environ.setdefault("MPLBACKEND", "Agg")

# keeps IPython's profile write off the real $HOME
os.environ["IPYTHONDIR"] = tempfile.mkdtemp(prefix="pypsa-app-ipython-")

from IPython.core.displayhook import DisplayHook
from IPython.core.interactiveshell import InteractiveShell
from IPython.utils.capture import capture_output
from traitlets.config import Config

# one IPYTHONDIR per run would otherwise leak in a long-lived container
atexit.register(shutil.rmtree, os.environ["IPYTHONDIR"], ignore_errors=True)

# Replaced wholesale by `run_cells` with the run's cells as a JSON string literal.
CELLS_JSON = "@@CELLS_JSON@@"


class _QuietDisplayHook(DisplayHook):
    """Stashes the formatted mime bundle instead of printing it."""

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
    """An `InteractiveShell` that never prints its own prompt or traceback."""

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
        return None


def _build_shell() -> _QuietShell:
    """One process-lifetime `_QuietShell`, with history disabled."""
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
    """Every open matplotlib figure as a `display_data` PNG."""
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
    """`os.write(fd, data)`, retried past short writes that would split a line."""
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        view = view[written:]


def main() -> int:
    # raw fd 1 writes from a cell land in stderr, not in the NDJSON stream
    protocol_fd = os.dup(1)
    os.dup2(2, 1)

    cells = json.loads(CELLS_JSON)
    shell = _build_shell()

    for cell in cells:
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

"""The app and the agent service never import the microVM stack.

Only the exec-host process loads `microsandbox`, checked by subprocess for lazy imports.
"""

import os
import subprocess
import sys

import pytest

FORBIDDEN = ("microsandbox", "runner.vmlifecycle")


@pytest.mark.parametrize("module", ["pypsa_app.backend.main", "agent.main"])
def test_entrypoint_does_not_import_the_microvm_stack(module: str) -> None:
    code = (
        f"import importlib, sys\n"
        f"importlib.import_module({module!r})\n"
        f"bad = [m for m in {FORBIDDEN!r} if m in sys.modules]\n"
        f"sys.exit(','.join(bad) if bad else 0)\n"
    )
    env = {
        key: os.environ[key]
        for key in ("PATH", "HOME", "PREFECT_HOME")
        if key in os.environ
    }
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert result.returncode == 0, result.stderr[-2000:]

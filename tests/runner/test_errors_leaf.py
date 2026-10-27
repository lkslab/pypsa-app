"""`runner.errors` is a leaf: importing it loads no other runner module."""

import json
import subprocess
import sys


def test_errors_imports_nothing_from_runner() -> None:
    code = (
        "import json, sys, runner.errors;"
        "print(json.dumps(sorted(m for m in sys.modules"
        " if m == 'runner' or m.startswith('runner.'))))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert json.loads(out.stdout) == ["runner", "runner.errors"]

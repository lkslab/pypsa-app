"""`FakeStoreApi` shared with a subprocess through a state file, no sockets.

The wrapper runs the site step as `<python> -m pypsa_app_snapshot ...` in its own
process. `launcher` writes a stand-in interpreter that runs that module with the
fake installed as the urllib opener, loading its state from a file first and
saving it after, so the test reads what the subprocess did and flips `refuse`.
"""

from __future__ import annotations

import pickle
import shlex
import sys
import urllib.request
from pathlib import Path
from typing import Any

from tests.support.fakes.storeapi import FakeStoreApi

REPO = Path(__file__).resolve().parents[3]


class RefusableApi(FakeStoreApi):
    """A store whose snapshots route answers 503 while `refuse` is set."""

    refuse = False

    def _publish_snapshot(self, req: Any, history: Any, body: Any) -> Any:
        if self.refuse:
            return self._reply(req, 503)
        return super()._publish_snapshot(req, history, body)


def save(api: FakeStoreApi, path: Path) -> None:
    state = {k: v for k, v in vars(api).items() if k != "parent"}
    path.write_bytes(pickle.dumps(state))


def load(path: Path, token: str = "run-token") -> RefusableApi:
    api = RefusableApi(token=token, part_size=8)
    if path.exists():
        vars(api).update(pickle.loads(path.read_bytes()))
    return api


def launcher(directory: Path, state: Path) -> Path:
    """An executable standing in for the pixi environment's Python."""
    script = directory / "fakepython"
    script.write_text(
        "#!/bin/bash\n"
        f'export PYTHONPATH="${{PYTHONPATH:+$PYTHONPATH:}}{REPO}"\n'
        f"exec {shlex.quote(sys.executable)} -m tests.support.fakes.storestate "
        f'{shlex.quote(str(state))} "$@"\n'
    )
    script.chmod(0o755)
    return script


def main(argv: list[str]) -> int:
    state = Path(argv[0])
    assert argv[1:3] == ["-m", "pypsa_app_snapshot"], argv
    from pypsa_app_snapshot.__main__ import main as site_main

    api = load(state)
    urllib.request.install_opener(urllib.request.build_opener(api))
    try:
        return site_main(argv[3:])
    finally:
        save(api, state)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

"""Where the `pixi` binary is, for the processes the app starts itself.

The `pixi_path` setting is a bare name by default, resolved through the
app's own PATH. A process started by a desktop launcher often carries a PATH
without pixi's install dir, and the dry run then dies with a bare
`[Errno 2] No such file or directory` that reads like a workflow error.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

__all__ = ["HOME_PIXI", "PixiNotFoundError", "resolve_pixi"]

# pixi's own installer puts the binary here.
HOME_PIXI = Path.home() / ".pixi" / "bin" / "pixi"


class PixiNotFoundError(RuntimeError):
    """No pixi binary where `pixi_path` says, on PATH, or at HOME_PIXI."""


def resolve_pixi(path: str) -> str:
    """The pixi binary to spawn for the `pixi_path` setting `path`.

    A path with a directory part is used as given. A bare name found on PATH
    stays the bare name; one that is not falls back to `HOME_PIXI` when that
    exists. Otherwise raises `PixiNotFoundError` naming the PATH searched.
    """
    if os.sep in path or "/" in path:
        return path
    if shutil.which(path):
        return path
    if HOME_PIXI.is_file() and os.access(HOME_PIXI, os.X_OK):
        return str(HOME_PIXI)
    msg = (
        f"pixi not found: {path!r} is not on PATH "
        f"({os.environ.get('PATH', '')}) and {HOME_PIXI} does not exist; "
        "install pixi or set the pixi_path setting to its full path"
    )
    raise PixiNotFoundError(msg)

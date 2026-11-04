"""Exporting a network record back to a netCDF file on demand."""

from __future__ import annotations

import re
import tempfile
from pathlib import Path, PurePosixPath

from starlette.background import BackgroundTask
from starlette.responses import FileResponse

from recordstats import load_network

# Non-ASCII (headers are latin-1), plus quotes and slashes that break the filename.
_UNSAFE_FILENAME_CHARS = re.compile(r'[^\x20-\x7e]|["\\/]')


def export_filename(record_rel: str) -> str:
    """The record's stem, made ASCII- and header-safe, plus ``.nc``.

    Falls back to ``network`` when nothing survives the strip, so the header
    is never empty, malformed, or unencodable.
    """
    stem = PurePosixPath(record_rel).stem
    cleaned = _UNSAFE_FILENAME_CHARS.sub("", stem).strip()
    return f"{cleaned or 'network'}.nc"


def export_netcdf(record_dir: Path, *, scratch_dir: Path) -> Path:
    """Build the record's network and write it to a fresh ``.nc`` file in `scratch_dir`.

    Built fresh on every call. The caller owns the file and must unlink it.
    """
    network = load_network(record_dir)
    scratch_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        suffix=".nc", dir=scratch_dir, delete=False
    ) as tmp:
        tmp_path = Path(tmp.name)
    try:
        network.export_to_netcdf(tmp_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return tmp_path


def export_response(record_dir: Path, path: str, *, scratch_dir: Path) -> FileResponse:
    """The record at `path` built fresh and returned as a netCDF download."""
    tmp_path = export_netcdf(record_dir, scratch_dir=scratch_dir)
    try:
        return FileResponse(
            tmp_path,
            media_type="application/x-netcdf",
            background=BackgroundTask(tmp_path.unlink, missing_ok=True),
            # Not `filename=`, which mangles names with spaces.
            headers={
                "Content-Disposition": f'attachment; filename="{export_filename(path)}"'
            },
        )
    except Exception:
        # The BackgroundTask owns the cleanup once registered.
        tmp_path.unlink(missing_ok=True)
        raise

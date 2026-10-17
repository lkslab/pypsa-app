"""Exporting a network record back to a netCDF file on demand."""

from __future__ import annotations

import re
import tempfile
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from starlette.background import BackgroundTask
from starlette.responses import FileResponse

from pypsa_app.backend.kernel.record import build_network
from pypsa_app.backend.services.networks.store import require_network

if TYPE_CHECKING:
    from pypsa_app.backend.models import Project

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


def export_netcdf(record_dir: Path) -> Path:
    """Build the record's network and write it to a fresh temp ``.nc`` file.

    Built fresh on every call. The caller owns the file and must unlink it.
    """
    network = build_network(record_dir)
    with tempfile.NamedTemporaryFile(suffix=".nc", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        network.export_to_netcdf(tmp_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return tmp_path


def export_response(project: Project, path: str) -> FileResponse:
    """The record at `path` built fresh and returned as a netCDF download.

    The temp file is unlinked once the response has streamed, or here when the
    response cannot be built.
    """
    tmp_path = export_netcdf(require_network(project, path))
    try:
        return FileResponse(
            tmp_path,
            media_type="application/x-netcdf",
            background=BackgroundTask(tmp_path.unlink, missing_ok=True),
            # Not `filename=`, which emits `filename*=` for names with spaces.
            headers={
                "Content-Disposition": f'attachment; filename="{export_filename(path)}"'
            },
        )
    except Exception:
        # Once the BackgroundTask above is registered, it owns the cleanup.
        tmp_path.unlink(missing_ok=True)
        raise

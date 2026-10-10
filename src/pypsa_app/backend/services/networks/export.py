"""Exporting a network record back to a netCDF file on demand."""

from __future__ import annotations

import re
import tempfile
from pathlib import Path, PurePosixPath

from pypsa_app.backend.kernel.record import build_network

# Anything outside printable ASCII (so headers, which starlette encodes as
# latin-1, never choke on it), plus quotes and slashes that would break out
# of the quoted filename or a path segment.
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

"""Report-document builders and the exec payload shared by the report tests."""

from __future__ import annotations

import hashlib

EXEC = {
    "python": "python3",
    "timeout": 30,
    "output_cap": 4096,
    "default_repo_url": "http://repo",
    "dryrun_timeout": 300,
    "report_run_timeout": 600,
}


def fence(code: str) -> str:
    """One python cell fence."""
    return f"```{{python}}\n{code}\n```"


def doc(*bodies: str) -> str:
    """A report document of one fenced cell per body."""
    return "\n\n".join(fence(b) for b in bodies)


def cell_hash(code: str) -> str:
    """The cell hash: sha256 of the code minus one trailing newline."""
    return hashlib.sha256(code.removesuffix("\n").encode()).hexdigest()

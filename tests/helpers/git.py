"""Run a real git command with a throwaway test identity, and build the small
repos the workdir and bundle tests execute against."""

from __future__ import annotations

import hashlib
import subprocess
from typing import TYPE_CHECKING

from pypsa_app.backend.services.projects.workdir import exclude_app_dir

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path


def git(*args: str, cwd: Path) -> str:
    """Run ``git *args`` in ``cwd`` under a fixed test identity, return stdout."""
    result = subprocess.run(
        ["git", "-c", "user.email=test@test", "-c", "user.name=test", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


# The workflow's Snakefile in the fixture repos.
MODEL_SNAKEFILE = "rule all:\n    shell: 'true'\n"


def init_repo(path: Path, files: Mapping[str, str]) -> Path:
    """A fresh repo at ``path`` on branch ``main`` with ``files`` committed.

    Keys are repo-relative paths; parent dirs are created. The one commit is
    what a provisioned project pins, so a test can compare the tree against
    it byte for byte.
    """
    path.mkdir(parents=True, exist_ok=True)
    git("init", "-b", "main", cwd=path)
    for rel, content in files.items():
        target = path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    git("add", "-A", cwd=path)
    git("commit", "-q", "-m", "init", cwd=path)
    return path


def clone_into(repo: Path, dest: Path) -> str:
    """Clone ``repo`` into ``dest`` the way the workspace service does (an
    init plus fetch, since the app dir may already sit there, and the app
    dir excluded from git status); returns HEAD."""
    dest.mkdir(parents=True, exist_ok=True)
    git("init", "-q", cwd=dest)
    git("remote", "add", "origin", str(repo), cwd=dest)
    git("fetch", "-q", "origin", "main", cwd=dest)
    git("checkout", "-q", "--detach", "FETCH_HEAD", cwd=dest)
    exclude_app_dir(dest)
    return git("rev-parse", "HEAD", cwd=dest)


def mark_checkout(path: Path) -> None:
    """Leave what a clone leaves, as far as `is_checkout` cares: `.git/HEAD`."""
    (path / ".git").mkdir(parents=True, exist_ok=True)
    (path / ".git" / "HEAD").touch()


def tree_digest(root: Path, skip: tuple[str, ...] = ()) -> str:
    """One hash over every file under ``root`` (path and bytes), ``.git`` and
    the top-level names in ``skip`` left out: proves a tree is byte-identical."""
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if rel.parts[0] in (".git", *skip) or not path.is_file():
            continue
        digest.update(rel.as_posix().encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()

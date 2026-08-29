"""Read-only git access to a project's workflow clone.

The one module in pypsa-app that shells out to git. It reads a project's
workflow clone to build the diff story: what a run changed, how the effective
config deviates from the pinned commit, per-turn snapshots.

Read-only means it never mutates the working tree, the real index, or HEAD.
The only writes it makes are object-db writes (a tree built through a throwaway
index) and refs under refs/pypsa-app/ that keep those trees gc-alive.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Literal, NamedTuple

from pypsa_app.backend.services.project_workdir import project_dir

if TYPE_CHECKING:
    import uuid


_Status = Literal["added", "modified", "deleted", "renamed"]

# snakedispatch control files, mirrored from src/snakedispatch/backends/local.py
# as an own constant so this module never imports the runs-extra package.
CONTROL_FILES: tuple[str, ...] = (
    ".run.sh",
    ".pid",
    ".exitcode",
    ".stdout.log",
    "snkmt.db",
)

# Identity for the few git commands that insist on one, harmless for the rest.
_IDENTITY = ("-c", "user.email=pypsa-app@localhost", "-c", "user.name=pypsa-app")

_STATUS_MAP: dict[str, _Status] = {"A": "added", "M": "modified", "D": "deleted"}


class GitReadError(Exception):
    """A git invocation failed. The message carries git's stderr."""


class ChangedFile(NamedTuple):
    """One entry in a tree-to-tree diff.

    additions/deletions are None for binary files. old_path is set only for
    renames and holds the pre-rename path.
    """

    path: str
    status: _Status
    additions: int | None
    deletions: int | None
    old_path: str | None


def workflow_dir(project_id: uuid.UUID) -> Path:
    """The workflow clone directory inside a project's workdir."""
    return project_dir(project_id) / "workflow"


def has_workflow_clone(project_id: uuid.UUID) -> bool:
    """True when the project has a workflow git clone."""
    return (workflow_dir(project_id) / ".git").exists()


def head_sha(project_id: uuid.UUID) -> str | None:
    """HEAD commit SHA of the clone, or None when there is no clone."""
    if not has_workflow_clone(project_id):
        return None
    return _git(project_id, "rev-parse", "HEAD").stdout.strip()


def commit_tree_of(project_id: uuid.UUID, committish: str) -> str:
    """Tree SHA of a commit or tree, so callers pass either interchangeably."""
    return _git(project_id, "rev-parse", f"{committish}^{{tree}}").stdout.strip()


def snapshot_tree(project_id: uuid.UUID) -> str:
    """Tree SHA of the current working tree, built through a throwaway index.

    The repo's .gitignore is honoured, so results/resources/.snakemake never
    enter the tree. Control files and top-level symlinks (the shared-dir links)
    are dropped. Untracked non-ignored files become tree entries and later show
    up as added-file patches.
    """
    wd = workflow_dir(project_id)
    index_dir = tempfile.mkdtemp(prefix="pypsa-app-git-")
    try:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(index_dir) / "index")}
        _git(project_id, "add", "-A", env=env)
        drop = list(CONTROL_FILES)
        drop += [entry.name for entry in wd.iterdir() if entry.is_symlink()]
        if drop:
            _git(
                project_id,
                "rm",
                "--cached",
                "--ignore-unmatch",
                "-q",
                "--",
                *drop,
                env=env,
            )
        return _git(project_id, "write-tree", env=env).stdout.strip()
    finally:
        shutil.rmtree(index_dir, ignore_errors=True)


def diff_summary(
    project_id: uuid.UUID, from_tree: str, to_tree: str
) -> list[ChangedFile]:
    """Changed files between two trees, rename-detected, sorted by path."""
    name_status = _git(
        project_id, "diff", "-M", "--name-status", "-z", from_tree, to_tree
    ).stdout
    numstat = _git(
        project_id, "diff", "-M", "--numstat", "-z", from_tree, to_tree
    ).stdout
    counts = _parse_numstat(numstat)
    changes = []
    for status, old_path, path in _parse_name_status(name_status):
        additions, deletions = counts.get(path, (0, 0))
        changes.append(ChangedFile(path, status, additions, deletions, old_path))
    return sorted(changes, key=lambda change: change.path)


def file_patch(project_id: uuid.UUID, from_tree: str, to_tree: str, path: str) -> str:
    """Unified git patch for one path, with diff --git/---/+++ headers.

    Empty string when the path is unchanged between the two trees.
    """
    return _git(project_id, "diff", from_tree, to_tree, "--", path).stdout


def show_file(project_id: uuid.UUID, committish: str, path: str) -> str | None:
    """File content at a commit or tree, or None when the path is absent."""
    result = _git(project_id, "show", f"{committish}:{path}", check=False)
    if result.returncode != 0:
        return None
    return result.stdout


def anchor_ref(project_id: uuid.UUID, name: str, obj_sha: str) -> None:
    """Point refs/pypsa-app/{name} at an object to keep it gc-alive.

    The ref lives inside the clone's .git, so deleting the project (rmtree)
    cleans it up.
    """
    _git(project_id, "update-ref", f"refs/pypsa-app/{name}", obj_sha)


def _git(
    project_id: uuid.UUID,
    *args: str,
    env: dict[str, str] | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Run a git command in the project's clone, raising GitReadError on failure."""
    result = subprocess.run(  # noqa: S603
        ["git", *_IDENTITY, *args],  # noqa: S607
        cwd=workflow_dir(project_id),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if check and result.returncode != 0:
        message = result.stderr.strip() or f"git {args[0] if args else ''} failed"
        raise GitReadError(message)
    return result


def _parse_name_status(
    data: str,
) -> list[tuple[_Status, str | None, str]]:
    """Parse `diff --name-status -z` into (status, old_path, path) records."""
    tokens = data.split("\0")
    records: list[tuple[_Status, str | None, str]] = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token == "":
            i += 1
            continue
        if token[0] == "R":
            records.append(("renamed", tokens[i + 1], tokens[i + 2]))
            i += 3
        else:
            status = _STATUS_MAP.get(token[0], "modified")
            records.append((status, None, tokens[i + 1]))
            i += 2
    return records


def _parse_numstat(data: str) -> dict[str, tuple[int | None, int | None]]:
    """Parse `diff --numstat -z` into {path: (additions, deletions)}.

    A `-` count means a binary file and maps to None. Rename records carry the
    counts token followed by two NUL-separated paths; the new path is keyed.
    """
    tokens = data.split("\0")
    counts: dict[str, tuple[int | None, int | None]] = {}
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token == "":
            i += 1
            continue
        adds_s, dels_s, path_part = token.split("\t")
        if path_part == "":
            path = tokens[i + 2]
            i += 3
        else:
            path = path_part
            i += 1
        adds = None if adds_s == "-" else int(adds_s)
        dels = None if dels_s == "-" else int(dels_s)
        counts[path] = (adds, dels)
    return counts

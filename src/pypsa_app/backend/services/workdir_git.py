"""Read-only git access to a project's workflow clone.

The one module in pypsa-app that shells out to git. The project workdir is the
clone, so every command here runs in `project_dir(project)`. It reads that
tree to build the diff story: what a run changed, how the effective config
deviates from the pinned commit, per-turn snapshots.

Read-only means it never mutates the working tree, the real index, or HEAD of a
repo it was handed. The only writes it makes there are object-db writes (a tree
built through a throwaway index) and refs under refs/pypsa-app/ that keep those
trees gc-alive. `clone_repo` is the one exception, and it only ever creates a
fresh checkout of its own.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Literal, NamedTuple

from pypsa_app.backend.services.project_workdir import (
    has_workflow_clone,
    project_dir,
)

if TYPE_CHECKING:
    from pypsa_app.backend.models import Project


_Status = Literal["added", "modified", "deleted", "renamed"]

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


def head_sha(project: Project) -> str | None:
    """HEAD commit SHA of the clone, or None when there is no clone."""
    if not has_workflow_clone(project):
        return None
    return _git(project, "rev-parse", "HEAD").stdout.strip()


def commit_tree_of(project: Project, committish: str) -> str:
    """Tree SHA of a commit or tree, so callers pass either interchangeably."""
    return _git(project, "rev-parse", f"{committish}^{{tree}}").stdout.strip()


def snapshot_tree(project: Project) -> str:
    """Tree SHA of the current working tree, built through a throwaway index.

    The repo's .gitignore and .git/info/exclude are honoured, so
    results/resources/.snakemake and the app's own .pypsa-app/ never enter the
    tree. Top-level symlinks (the shared-dir links) are dropped. Untracked
    non-ignored files become tree entries and later show up as added-file
    patches.
    """
    wd = project_dir(project)
    index_dir = tempfile.mkdtemp(prefix="pypsa-app-git-")
    try:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(index_dir) / "index")}
        _git(project, "add", "-A", env=env)
        drop = [entry.name for entry in wd.iterdir() if entry.is_symlink()]
        if drop:
            _git(
                project,
                "rm",
                "--cached",
                "--ignore-unmatch",
                "-q",
                "--",
                *drop,
                env=env,
            )
        return _git(project, "write-tree", env=env).stdout.strip()
    finally:
        shutil.rmtree(index_dir, ignore_errors=True)


def diff_summary(project: Project, from_tree: str, to_tree: str) -> list[ChangedFile]:
    """Changed files between two trees, rename-detected, sorted by path."""
    name_status = _git(
        project, "diff", "-M", "--name-status", "-z", from_tree, to_tree
    ).stdout
    numstat = _git(project, "diff", "-M", "--numstat", "-z", from_tree, to_tree).stdout
    counts = _parse_numstat(numstat)
    changes = []
    for status, old_path, path in _parse_name_status(name_status):
        additions, deletions = counts.get(path, (0, 0))
        changes.append(ChangedFile(path, status, additions, deletions, old_path))
    return sorted(changes, key=lambda change: change.path)


def file_patch(project: Project, from_tree: str, to_tree: str, path: str) -> str:
    """Unified git patch for one path, with diff --git/---/+++ headers.

    Empty string when the path is unchanged between the two trees.
    """
    return _git(project, "diff", from_tree, to_tree, "--", path).stdout


def show_file(project: Project, committish: str, path: str) -> str | None:
    """File content at a commit or tree, or None when the path is absent."""
    result = _git(project, "show", f"{committish}:{path}", check=False)
    if result.returncode != 0:
        return None
    return result.stdout


def anchor_ref(project: Project, name: str, obj_sha: str) -> None:
    """Point refs/pypsa-app/{name} at an object to keep it gc-alive.

    The ref lives inside the clone's .git, so dropping a provisioned workdir
    (rmtree) cleans it up. A registered repo keeps its refs, which is what a
    user-owned checkout wants anyway.
    """
    _git(project, "update-ref", f"refs/pypsa-app/{name}", obj_sha)


def head_sha_at(path: Path) -> str | None:
    """HEAD commit SHA of a repo at a path, or None when it is not readable.

    Path-based because registration inspects a directory before any Project row
    exists to resolve it from. A path that is not a readable directory answers
    None rather than raising, so callers need not pre-check.
    """
    result = _git_at(path, "rev-parse", "HEAD", check=False)
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def origin_url(path: Path) -> str | None:
    """Fetch URL of `origin` in a repo at a path, or None when there is none."""
    result = _git_at(path, "remote", "get-url", "origin", check=False)
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def clone_repo(url: str, dest: Path, ref: str | None = None) -> None:
    """Clone url into dest, at ref when given, creating the parent directory.

    The one write this module makes outside a repo, here because nothing else in
    pypsa-app may shell out to git. Terminal prompts are disabled, so a private
    url fails instead of hanging a background flow on a credential prompt.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    branch = ("--branch", ref) if ref else ()
    _git_at(
        dest.parent,
        "clone",
        *branch,
        url,
        str(dest),
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    )


def _git(
    project: Project,
    *args: str,
    env: dict[str, str] | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Run a git command in the project's clone, raising GitReadError on failure."""
    return _git_at(project_dir(project), *args, env=env, check=check)


def _git_at(
    cwd: Path,
    *args: str,
    env: dict[str, str] | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Run a git command in a directory, raising GitReadError on failure.

    A cwd that does not exist (or is unreadable) is a failed invocation like any
    other rather than an OSError, so `check=False` callers get a return code.
    """
    try:
        result = subprocess.run(  # noqa: S603
            ["git", *_IDENTITY, *args],  # noqa: S607
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        if check:
            raise GitReadError(str(exc)) from exc
        return subprocess.CompletedProcess(
            args=["git", *args], returncode=128, stdout="", stderr=str(exc)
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

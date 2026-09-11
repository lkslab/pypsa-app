"""Read-only git access to a project's workflow clone.

The one module in pypsa-app that shells out to git. The project workdir is the
clone, so every command here runs in `project_dir(project)`. It reads that
tree to build the diff story: what a run changed, how the effective config
deviates from the pinned commit, per-turn snapshots.

Read-only means it never mutates the working tree, the real index, or HEAD of a
repo it was handed. The only writes are object-db writes (a throwaway-index
tree) and gc-keeping refs under refs/pypsa-app/. `clone_repo` is the one
exception, writing only to a fresh checkout of its own.
"""

from __future__ import annotations

import base64
import shutil
import tempfile
import urllib.parse
from pathlib import Path
from typing import TYPE_CHECKING, Literal, NamedTuple

from pypsa_app.backend.process.command import CLONE_TIMEOUT, run_git
from pypsa_app.backend.services.project_workdir import (
    has_workflow_clone,
    project_dir,
)
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from pypsa_app.backend.models import Project
    from pypsa_app.backend.process.command import CommandResult


_Status = Literal["added", "modified", "deleted", "renamed"]

_STATUS_MAP: dict[str, _Status] = {"A": "added", "M": "modified", "D": "deleted"}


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

    The index starts from HEAD rather than empty: `add -A` into an empty index
    skips every path an ignore rule matches, and pypsa-eur tracks dozens of
    files under ignored directories (data/*.csv, benchmarks/.gitkeep), which
    would then diff as deleted on every turn. Seeded from HEAD, the ignore
    rules apply only to untracked files, as they do in a real checkout.
    """
    wd = project_dir(project)
    index_dir = tempfile.mkdtemp(prefix="pypsa-app-git-")
    try:
        env = {"GIT_INDEX_FILE": str(Path(index_dir) / "index")}
        _git(project, "read-tree", "HEAD", env=env)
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
    exists to resolve it from.
    """
    result = run_git(["rev-parse", "HEAD"], cwd=path, check=False)
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def origin_url(path: Path) -> str | None:
    """Fetch URL of `origin` in a repo at a path, or None when there is none."""
    result = run_git(["remote", "get-url", "origin"], cwd=path, check=False)
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def clone_auth_env(url: str) -> dict[str, str]:
    """Git env carrying a read token for `url`, scoped to the default repo alone.

    Empty unless settings.workflow_repo_token is set and url matches
    settings.default_workflow_repo exactly (scheme, netloc and path, a
    trailing ".git" ignored on either side) - never merely the same host. The
    workflow url is user input in server mode, so a host-only match would let
    any user clone a different private repo on that host and have the app
    authenticate it with the same token; the token is only ever needed for
    the default-repo fallback. The token itself never appears in argv, in
    .git/config, or in a log line. It travels only in the process env, as an
    http.<url>/.extraheader git config override
    (GIT_CONFIG_COUNT/GIT_CONFIG_KEY_0/GIT_CONFIG_VALUE_0), carrying a Basic
    Authorization header built from "x-access-token:<token>".
    """
    token = settings.workflow_repo_token
    if not token:
        return {}
    parsed = urllib.parse.urlparse(url)
    default_parsed = urllib.parse.urlparse(settings.default_workflow_repo)
    if (parsed.scheme, parsed.netloc, parsed.path.removesuffix(".git")) != (
        default_parsed.scheme,
        default_parsed.netloc,
        default_parsed.path.removesuffix(".git"),
    ):
        return {}
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": f"http.{parsed.scheme}://{parsed.netloc}/.extraheader",
        "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}",
    }


def clone_repo(url: str, dest: Path, ref: str | None = None) -> None:
    """Clone url into dest, at ref when given, creating the parent directory.

    ref may be a branch, tag, or commit sha: cloned at the default branch first,
    then fetched and checked out detached, since a plain `--branch` clone only
    accepts a branch or tag, never a sha. Terminal prompts are disabled
    (`run_git`'s standing behavior), so a private url fails instead of hanging a
    background flow on a credential prompt. A read token for the default
    workflow repo, if configured, rides along in the env for the clone and
    fetch (`clone_auth_env`), never in argv or on disk.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    env = clone_auth_env(url)
    run_git(["clone", url, str(dest)], cwd=dest.parent, timeout=CLONE_TIMEOUT, env=env)
    if ref is not None:
        run_git(["fetch", "origin", ref], cwd=dest, timeout=CLONE_TIMEOUT, env=env)
        run_git(["checkout", "--detach", "FETCH_HEAD"], cwd=dest, timeout=CLONE_TIMEOUT)


def _git(
    project: Project,
    *args: str,
    env: dict[str, str] | None = None,
    check: bool = True,
) -> CommandResult:
    """Run a git command in the project's clone, raising GitError on failure."""
    return run_git(args, cwd=project_dir(project), env=env, check=check)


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

"""Read-only git access to a project's workflow clone.

The one module in pypsa-app that shells out to git. The project workdir is the
clone, so every command here runs in `project_dir(project)`. It reads that
tree to build the diff story: what a run changed, how the effective config
deviates from the pinned commit, per-turn snapshots.

Read-only means it never mutates the working tree, the real index, or HEAD of a
repo it was handed. The only writes are object-db writes (a throwaway-index
tree, patched blobs) and gc-keeping refs under refs/pypsa-app/. Two
exceptions: `clone_repo` writes only to a fresh checkout of its own, and
`restore_worktree_file` puts one pinned file back into the working tree on
behalf of `services/agent/overlay.py`, the one module that stitches files
onto a provisioned checkout and takes them off again.
"""

from __future__ import annotations

import base64
import re
import shutil
import tempfile
import urllib.parse
from pathlib import Path
from typing import TYPE_CHECKING, Literal, NamedTuple

from pypsa_app.backend.process.command import CLONE_TIMEOUT, GitError, run_git
from pypsa_app.backend.services.projects.workdir import (
    has_workflow,
    project_dir,
)
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workflow_catalog import entry_for_url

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
    if not has_workflow(project):
        return None
    return _git(project, "rev-parse", "HEAD").stdout.strip()


def current_branch(project: Project) -> str | None:
    """The clone's current branch name, or None when detached or absent.

    `--abbrev-ref HEAD` reads back the literal `HEAD` on a detached checkout,
    which is not a branch name, so that value maps to None too.
    """
    if not has_workflow(project):
        return None
    branch = _git(project, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    return branch if branch and branch != "HEAD" else None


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


def blob_exists(project: Project, committish: str, path: str) -> bool:
    """Whether a path exists at a commit or tree."""
    result = _git(project, "cat-file", "-e", f"{committish}:{path}", check=False)
    return result.returncode == 0


def blob_sha(project: Project, committish: str, path: str) -> str | None:
    """The blob id of a path at a commit or tree, None when absent."""
    result = _git(
        project, "rev-parse", "--verify", "-q", f"{committish}:{path}", check=False
    )
    return result.stdout.strip() if result.returncode == 0 else None


def worktree_blob_sha(project: Project, path: str) -> str | None:
    """The blob id the working-tree file at `path` would hash to, None when
    the file is absent. Equal to `blob_sha` at the pin when the file is
    pristine, byte for byte."""
    if not (project_dir(project) / path).is_file():
        return None
    return _git(project, "hash-object", "--", path).stdout.strip()


class PatchFailure(NamedTuple):
    """Which patch did not apply to the pinned tree, and git's own reason."""

    patch: Path
    message: str


def patched_files(
    project: Project, committish: str, patches: list[Path]
) -> tuple[dict[str, str], PatchFailure | None]:
    """The text of every file `patches` touch, after applying them in order
    to the tree at `committish`, through a throwaway index.

    Object-db writes only: the working tree, the real index and HEAD stay
    untouched, and patches from several sources chain on the index, so a
    file two of them edit comes out consistent. On the first patch that
    does not apply the result names it and carries no files.
    """
    index_dir = tempfile.mkdtemp(prefix="pypsa-app-git-")
    try:
        env = {"GIT_INDEX_FILE": str(Path(index_dir) / "index")}
        _git(project, "read-tree", committish, env=env)
        touched: list[str] = []
        for patch in patches:
            check = _git(
                project,
                "apply",
                "--cached",
                "--check",
                str(patch),
                env=env,
                check=False,
            )
            if check.returncode != 0:
                detail = (check.stderr or check.stdout).strip()
                return {}, PatchFailure(patch, detail)
            _git(project, "apply", "--cached", str(patch), env=env)
            touched.extend(patch_targets(patch.read_text(errors="replace")))
        files: dict[str, str] = {}
        for path in dict.fromkeys(touched):
            files[path] = _git(project, "cat-file", "-p", f":{path}", env=env).stdout
        return files, None
    finally:
        shutil.rmtree(index_dir, ignore_errors=True)


_PATCH_TARGET_RE = re.compile(r"^\+\+\+ (?:b/)?(\S+)", re.MULTILINE)


def patch_targets(text: str) -> list[str]:
    """The files a unified diff writes, from its `+++` headers, in order."""
    return [t for t in _PATCH_TARGET_RE.findall(text) if t != "/dev/null"]


def restore_worktree_file(project: Project, committish: str, path: str) -> None:
    """Put the file at `path` back as it is at `committish`, byte for byte.

    The one working-tree write in this module, for the overlay service to
    take a stitched-over file off a provisioned checkout. Index and HEAD
    stay untouched.
    """
    _git(project, "restore", f"--source={committish}", "--worktree", "--", path)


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
    """Git env carrying a read token for `url`, scoped to its catalog entry alone.

    Empty unless `url` matches a catalog entry exactly (scheme, netloc, path, a
    trailing ".git" ignored) that names a token setting and that setting is
    set. Matching stops at the exact url, not just the host, since the
    workflow url is user input and a host-only match would let any user borrow
    the token for a different private repo on that host. A bring-your-own url
    never matches a catalog entry, so it never gets a token either. The token
    never reaches argv, .git/config, or a log. It rides the process env as an
    http.<url>/.extraheader override (GIT_CONFIG_*), a Basic auth header built
    from "x-access-token:<token>".
    """
    entry = entry_for_url(url)
    if entry is None or entry.token_setting is None:
        return {}
    token = getattr(settings, entry.token_setting)
    if not token:
        return {}
    parsed = urllib.parse.urlparse(url)
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": f"http.{parsed.scheme}://{parsed.netloc}/.extraheader",
        "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}",
    }


def _default_branch(dest: Path, url: str, env: dict[str, str]) -> str:
    """The remote's default branch name, read off its HEAD symref.

    `git ls-remote --symref` works over the dumb-http transport the
    integration gitserver uses (it just serves the plain `HEAD` file over
    HTTP), unlike `git remote set-head --auto`, whose auto-detection leans on
    a capability only the smart protocol advertises.
    """
    result = run_git(
        ["ls-remote", "--symref", url, "HEAD"], cwd=dest, timeout=CLONE_TIMEOUT, env=env
    )
    for line in result.stdout.splitlines():
        if line.startswith("ref:"):
            # The line reads `ref: <symref> HEAD`, symref a refs/heads/ path.
            return line.split()[1].removeprefix("refs/heads/")
    msg = f"could not resolve the default branch of {url}"
    raise GitError(msg)


def clone_repo(url: str, dest: Path, ref: str | None = None) -> None:
    """Populate dest from url at ref, creating the parent directory.

    Uses `git init` plus fetch instead of `git clone`, since a provisioned
    project's `.pypsa-app/` container may already exist under dest and `git
    clone` refuses a non-empty destination. Only the fetched objects and refs
    land under `dest/.git`, so a pre-existing `.pypsa-app/` is left untouched.

    ref may be a branch, tag, or commit sha, fetched by name and checked out
    detached, since a plain `--branch` clone only accepts a branch or tag.
    When ref is None, `_default_branch` resolves the remote's default branch
    first. Terminal prompts stay disabled (`run_git`'s standing behavior), so
    a private url fails instead of hanging on a credential prompt, and the
    default-repo token rides every network call through the env
    (`clone_auth_env`), never argv or disk.

    On failure, `dest/.git` is removed before re-raising, so a retry never
    finds a stale `.git` and treats the clone as already under way. A
    pre-existing `.pypsa-app/` is left untouched by this cleanup.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.mkdir(exist_ok=True)
    env = clone_auth_env(url)
    try:
        run_git(["init"], cwd=dest, timeout=CLONE_TIMEOUT)
        run_git(["remote", "add", "origin", url], cwd=dest, timeout=CLONE_TIMEOUT)
        target_ref = ref if ref is not None else _default_branch(dest, url, env)
        run_git(
            ["fetch", "origin", target_ref], cwd=dest, timeout=CLONE_TIMEOUT, env=env
        )
        run_git(["checkout", "--detach", "FETCH_HEAD"], cwd=dest, timeout=CLONE_TIMEOUT)
    except Exception:
        shutil.rmtree(dest / ".git", ignore_errors=True)
        raise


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

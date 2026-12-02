"""The workdir's git state as one bundle, and its restoration from one."""

from __future__ import annotations

import hashlib
import subprocess
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path


class GitError(Exception):
    """A git command the snapshot depends on failed."""


def git(
    workdir: Path, *args: str, check: bool = True
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=workdir,
        capture_output=True,
        text=True,
        check=False,
    )
    if check and proc.returncode:
        msg = f"git {' '.join(args)}: {proc.stderr.strip()}"
        raise GitError(msg)
    return proc


def refs_digest(workdir: Path) -> str | None:
    """The sha256 of the bundled refs (HEAD, its branch, `refs/pypsa-app/*`), None
    without a repository or commit."""
    if not (workdir / ".git").exists():
        return None
    head = git(workdir, "rev-parse", "-q", "--verify", "HEAD", check=False)
    if head.returncode or not head.stdout.strip():
        return None
    branch = git(workdir, "symbolic-ref", "-q", "HEAD", check=False).stdout.strip()
    anchors = git(
        workdir, "for-each-ref", "--format=%(objectname) %(refname)", "refs/pypsa-app/"
    ).stdout
    text = f"HEAD {head.stdout.strip()}\nbranch {branch}\n{anchors}"
    return hashlib.sha256(text.encode()).hexdigest()


def create_bundle(workdir: Path, dest: Path) -> None:
    """Bundle HEAD, its branch and the `refs/pypsa-app/*` anchors into `dest`."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp")
    # The branch rides along so a restore can put HEAD back on it.
    branch = git(workdir, "symbolic-ref", "-q", "HEAD", check=False).stdout.strip()
    git(
        workdir,
        "bundle",
        "create",
        str(tmp),
        "HEAD",
        *([branch] if branch else []),
        "--glob=refs/pypsa-app/*",
    )
    tmp.replace(dest)


def origin_url(workdir: Path) -> str | None:
    if not (workdir / ".git").exists():
        return None
    proc = git(workdir, "config", "--get", "remote.origin.url", check=False)
    return proc.stdout.strip() or None


def _bundle_heads(bundle: Path) -> dict[str, str]:
    out = git(bundle.parent, "bundle", "list-heads", str(bundle)).stdout
    return {ref: sha for sha, ref in (line.split(" ", 1) for line in out.splitlines())}


def restore(
    workdir: Path,
    bundle: Path,
    origin: str | None,
    pinned_ref: str | None,
) -> set[str]:
    """Rebuild the repository from `bundle` and return the paths HEAD tracks."""
    if not (workdir / ".git").exists():
        git(workdir, "init", "-q")
    # HEAD too, as a detached HEAD names no ref.
    git(
        workdir,
        "fetch",
        "-q",
        "--update-head-ok",
        str(bundle),
        "+refs/*:refs/*",
        "HEAD",
    )
    heads = _bundle_heads(bundle)
    have = git(workdir, "for-each-ref", "--format=%(refname)").stdout.split()
    for ref in have:
        if ref not in heads:
            git(workdir, "update-ref", "-d", ref)
    head = heads.get("HEAD")
    if head is None:
        return set()
    branches = sorted(
        r for r, sha in heads.items() if sha == head and r.startswith("refs/heads/")
    )
    preferred = [
        b for b in branches if pinned_ref in (b, b.removeprefix("refs/heads/"))
    ]
    if branch := next(iter(preferred or branches), None):
        git(workdir, "symbolic-ref", "HEAD", branch)
    else:
        git(workdir, "update-ref", "--no-deref", "HEAD", head)
    git(workdir, "reset", "-q", "--soft", head)
    if origin:
        if git(workdir, "remote", "get-url", "origin", check=False).returncode:
            git(workdir, "remote", "add", "origin", origin)
        else:
            git(workdir, "remote", "set-url", "origin", origin)
    git(workdir, "read-tree", "HEAD")
    names = git(workdir, "ls-files", "-z").stdout
    return {n for n in names.split("\0") if n}

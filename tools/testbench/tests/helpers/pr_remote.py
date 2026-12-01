"""A local bare "remote" with `refs/pull/7/head`, for pr target tests."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

_ISOLATED = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}


@dataclass
class PrRemote:
    """`url` is the bare remote; `shas` the two commits (first, second)."""

    url: str
    work: Path
    pr: int
    shas: list[str]

    def git(self, *args: str) -> str:
        return git(self.work, *args)

    def commit(self, name: str, text: str) -> str:
        (self.work / name).write_text(text)
        self.git("add", name)
        self.git("commit", "-m", f"add {name}")
        return self.git("rev-parse", "HEAD")

    def move_pr(self, sha: str) -> None:
        """Point `refs/pull/<pr>/head` of the remote at `sha`."""
        self.git("push", "--force", self.url, f"{sha}:refs/pull/{self.pr}/head")


def git(cwd: Path, *args: str) -> str:
    out = subprocess.run(
        [
            "git",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "init.defaultBranch=main",
            *args,
        ],
        cwd=cwd,
        env={**os.environ, **_ISOLATED},
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.strip()


def make_pr_remote(root: Path, pr: int = 7) -> PrRemote:
    """Two commits in a work repo; the second is pushed as the PR head."""
    bare = root / "remote.git"
    work = root / "work"
    bare.mkdir(parents=True)
    work.mkdir()
    git(bare, "init", "--bare")
    git(work, "init")
    remote = PrRemote(url=str(bare), work=work, pr=pr, shas=[])
    remote.shas.append(remote.commit("a.txt", "one\n"))
    remote.shas.append(remote.commit("b.txt", "two\n"))
    remote.move_pr(remote.shas[1])
    return remote

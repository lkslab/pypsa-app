"""PR target resolution against a local bare remote."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest
from pydantic import SecretStr

from testbench.config import BenchConfig
from testbench.pr_target import PrTargetError, add_worktree, fetch_head, remove

if TYPE_CHECKING:
    from pathlib import Path

    from tests.helpers.pr_remote import PrRemote

TOKEN = "s3cret-token"
REF = "refs/testbench/b1"


@pytest.fixture
def config(tmp_path: Path, pr_remote: PrRemote) -> BenchConfig:
    return BenchConfig(
        data_dir=tmp_path / "data",
        repo_url=pr_remote.url,
        repo_token=SecretStr(TOKEN),
    )


def test_fetch_head_returns_sha(config: BenchConfig, pr_remote: PrRemote) -> None:
    assert fetch_head(config, 7, REF) == pr_remote.shas[1]


def test_worktree_has_sha_contents(config: BenchConfig, pr_remote: PrRemote) -> None:
    sha = fetch_head(config, 7, REF)
    path = add_worktree(config, 7, sha)
    assert path.name == f"pr7-{sha[:7]}"
    assert (path / "b.txt").read_text() == "two\n"
    # a leftover at the same path is replaced
    (path / "junk").write_text("x")
    again = add_worktree(config, 7, sha)
    assert again == path
    assert not (path / "junk").exists()


def test_refetch_after_ref_moves(config: BenchConfig, pr_remote: PrRemote) -> None:
    assert fetch_head(config, 7, REF) == pr_remote.shas[1]
    new = pr_remote.commit("c.txt", "three\n")
    pr_remote.move_pr(new)
    assert fetch_head(config, 7, "refs/testbench/b2") == new
    pr_remote.move_pr(pr_remote.shas[0])  # force-push backwards
    assert fetch_head(config, 7, REF) == pr_remote.shas[0]


def test_remove_keeps_bare_clone(config: BenchConfig) -> None:
    sha = fetch_head(config, 7, REF)
    path = add_worktree(config, 7, sha)
    remove(config, path, REF)
    bare = config.data_dir / "pr" / "repo.git"
    assert not path.exists()
    assert bare.is_dir()
    refs = subprocess.run(
        ["git", "for-each-ref", REF],
        cwd=bare,
        capture_output=True,
        text=True,
        check=True,
    )
    assert refs.stdout == ""


def test_missing_pr_raises(config: BenchConfig) -> None:
    with pytest.raises(PrTargetError) as err:
        fetch_head(config, 999, REF)
    assert err.value.stderr
    assert TOKEN not in err.value.stderr


def test_token_never_in_argv(
    config: BenchConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = subprocess.run
    calls: list[tuple[list[str], dict[str, str]]] = []

    def recorder(argv: list[str], *a: object, **kw: object) -> object:
        env = kw.get("env")
        assert isinstance(env, dict)
        calls.append((list(argv), env))
        return real(argv, *a, **kw)  # type: ignore[call-overload]

    monkeypatch.setattr(subprocess, "run", recorder)
    sha = fetch_head(config, 7, REF)
    remove(config, add_worktree(config, 7, sha), REF)
    assert calls
    assert all(TOKEN not in part for argv, _ in calls for part in argv)
    fetch = next((argv, env) for argv, env in calls if "fetch" in argv)
    assert fetch[1]["TESTBENCH_REPO_TOKEN"] == TOKEN
    assert fetch[1]["GIT_TERMINAL_PROMPT"] == "0"
    assert "credential.helper=" in fetch[0]


def test_fetch_head_without_url_or_token_raises_up_front(
    tmp_path: Path, pr_remote: PrRemote
) -> None:
    for config in (
        BenchConfig(data_dir=tmp_path / "d1", repo_token=SecretStr("x")),
        BenchConfig(data_dir=tmp_path / "d2", repo_url=pr_remote.url),
    ):
        with pytest.raises(PrTargetError, match="TESTBENCH_REPO"):
            fetch_head(config, 7, REF)
        assert not (config.data_dir / "pr").exists()


def test_remove_without_worktree_still_drops_ref(
    config: BenchConfig, tmp_path: Path
) -> None:
    fetch_head(config, 7, REF)
    remove(config, tmp_path / "never-added", REF)
    bare = config.data_dir / "pr" / "repo.git"
    refs = subprocess.run(
        ["git", "for-each-ref", REF],
        cwd=bare,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert refs == ""

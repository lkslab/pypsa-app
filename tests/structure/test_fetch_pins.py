"""`scripts/fetch_pins.py` against local bare repos standing in for the remotes."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from pypsa_app.backend.workflows.profile import load_profiles
from tests.support.scripts import load_script

REPO_ROOT = Path(__file__).resolve().parents[2]
fetch_pins = load_script(REPO_ROOT / "scripts" / "fetch_pins.py")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def make_remote(tmp_path: Path, name: str) -> tuple[Path, str]:
    """A bare repo with two commits, and the first commit's sha."""
    work = tmp_path / f"{name}-work"
    work.mkdir()
    git(work, "init", "-q")
    git(work, "config", "user.email", "t@example.com")
    git(work, "config", "user.name", "t")
    (work / "a.txt").write_text("one\n")
    git(work, "add", "a.txt")
    git(work, "commit", "-qm", "one")
    sha = git(work, "rev-parse", "HEAD")
    (work / "a.txt").write_text("two\n")
    git(work, "commit", "-qam", "two")
    bare = tmp_path / f"{name}.git"
    git(tmp_path, "clone", "-q", "--bare", str(work), str(bare))
    git(bare, "config", "uploadpack.allowAnySHA1InWant", "true")
    return bare, sha


@pytest.fixture
def root(tmp_path: Path) -> Path:
    root = tmp_path / "root"
    root.mkdir()
    return root


def write_pins(root: Path, *pins: tuple[str, str, str]) -> None:
    body = "".join(
        f'[[pin]]\npath = "{p}"\nurl = "{u}"\nsha = "{s}"\n\n' for p, u, s in pins
    )
    (root / "pins.toml").write_text(body)


def run(root: Path, *argv: str) -> int:
    return fetch_pins.main(["--root", str(root), *argv])


def test_fresh_fetch_lands_detached_at_the_sha(tmp_path: Path, root: Path) -> None:
    bare, sha = make_remote(tmp_path, "kb")
    write_pins(root, ("deps/kb", bare.as_uri(), sha))
    assert run(root) == 0
    dest = root / "deps" / "kb"
    assert git(dest, "rev-parse", "HEAD") == sha
    assert (
        subprocess.run(
            ["git", "symbolic-ref", "-q", "HEAD"], cwd=dest, check=False
        ).returncode
        == 1
    )
    assert (dest / "a.txt").read_text() == "one\n"


def test_second_run_is_a_noop(
    tmp_path: Path, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bare, sha = make_remote(tmp_path, "kb")
    write_pins(root, ("kb", bare.as_uri(), sha))
    assert run(root) == 0
    calls: list[list[str]] = []
    real = subprocess.run

    def spy(cmd: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return real(cmd, **kw)

    monkeypatch.setattr(fetch_pins.subprocess, "run", spy)
    assert run(root) == 0
    assert not [c for c in calls if "fetch" in c or "checkout" in c]


def test_dirty_path_is_refused_and_left_untouched(
    tmp_path: Path, root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bare, sha = make_remote(tmp_path, "kb")
    write_pins(root, ("kb", bare.as_uri(), sha))
    assert run(root) == 0
    dest = root / "kb"
    newer = git(bare, "rev-parse", "HEAD")
    write_pins(root, ("kb", bare.as_uri(), newer))
    (dest / "a.txt").write_text("local edit\n")
    assert run(root) == 1
    assert "kb: has local changes" in capsys.readouterr().err
    assert git(dest, "rev-parse", "HEAD") == sha
    assert (dest / "a.txt").read_text() == "local edit\n"


def test_non_git_directory_is_refused(tmp_path: Path, root: Path) -> None:
    bare, sha = make_remote(tmp_path, "kb")
    write_pins(root, ("kb", bare.as_uri(), sha))
    (root / "kb").mkdir()
    (root / "kb" / "keep.txt").write_text("mine\n")
    assert run(root) == 1
    assert (root / "kb" / "keep.txt").read_text() == "mine\n"
    assert not (root / "kb" / ".git").exists()


def test_moves_a_clean_checkout_to_a_new_sha(tmp_path: Path, root: Path) -> None:
    bare, sha = make_remote(tmp_path, "kb")
    write_pins(root, ("kb", bare.as_uri(), sha))
    assert run(root) == 0
    newer = git(bare, "rev-parse", "HEAD")
    write_pins(root, ("kb", bare.as_uri(), newer))
    assert run(root) == 0
    assert git(root / "kb", "rev-parse", "HEAD") == newer


def test_only_skips_the_other_pins(tmp_path: Path, root: Path) -> None:
    kb, kb_sha = make_remote(tmp_path, "kb")
    fork, fork_sha = make_remote(tmp_path, "fork")
    write_pins(root, ("kb", kb.as_uri(), kb_sha), ("fork", fork.as_uri(), fork_sha))
    assert run(root, "--only", "kb") == 0
    assert git(root / "kb", "rev-parse", "HEAD") == kb_sha
    assert not (root / "fork").exists()


def test_unknown_only_path_is_an_error(tmp_path: Path, root: Path) -> None:
    bare, sha = make_remote(tmp_path, "kb")
    write_pins(root, ("kb", bare.as_uri(), sha))
    with pytest.raises(SystemExit):
        run(root, "--only", "nope")


def test_reference_needs_no_remote(tmp_path: Path, root: Path) -> None:
    bare, sha = make_remote(tmp_path, "kb")
    local = tmp_path / "local-clone"
    git(tmp_path, "clone", "-q", str(bare), str(local))
    missing = (tmp_path / "does-not-exist.git").as_uri()
    write_pins(root, ("kb", missing, sha))
    assert run(root, "--reference", f"kb={local}") == 0
    assert git(root / "kb", "rev-parse", "HEAD") == sha
    assert git(root / "kb", "remote", "get-url", "origin") == missing


def test_profile_pin_matches_the_loaded_profile() -> None:
    pins = {p.path: p for p in fetch_pins.read_pins(REPO_ROOT)}
    profile = load_profiles(
        REPO_ROOT / "src" / "pypsa_app" / "backend" / "workflows" / "profiles"
    )["pypsa-eur"]
    fork = pins["workflows/pypsa-eur"]
    assert fork.url == profile.repo_url
    assert fork.sha == profile.pinned_ref


def test_token_travels_in_the_env_not_argv(
    tmp_path: Path, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bare, sha = make_remote(tmp_path, "kb")
    write_pins(root, ("kb", bare.as_uri(), sha))
    token = "ghs_secret_token_value"
    monkeypatch.setenv("GH_TOKEN", token)
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.quotepath")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "false")
    calls: list[tuple[list[str], dict[str, str]]] = []
    real = subprocess.run

    def spy(cmd: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        calls.append((cmd, dict(kw["env"])))  # type: ignore[arg-type]
        return real(cmd, **kw)

    monkeypatch.setattr(fetch_pins.subprocess, "run", spy)
    assert run(root) == 0
    assert calls
    for cmd, env in calls:
        assert not any(token in arg for arg in cmd)
        assert env["GIT_CONFIG_COUNT"] == "2"
        assert env["GIT_CONFIG_KEY_0"] == "core.quotepath"
        assert env["GIT_CONFIG_KEY_1"] == "http.https://github.com/.extraheader"
    assert token not in (root / "kb" / ".git" / "config").read_text()


def test_a_full_clone_stays_full(tmp_path: Path, root: Path) -> None:
    bare, sha = make_remote(tmp_path, "kb")
    git(tmp_path, "clone", "-q", str(bare), str(root / "kb"))
    git(root / "kb", "checkout", "-q", "--detach", sha)
    work = tmp_path / "kb-work"
    (work / "a.txt").write_text("three\n")
    git(work, "commit", "-qam", "three")
    newer = git(work, "rev-parse", "HEAD")
    git(work, "push", "-q", str(bare), "HEAD:refs/heads/next")
    write_pins(root, ("kb", bare.as_uri(), newer))
    assert run(root) == 0
    assert git(root / "kb", "rev-parse", "HEAD") == newer
    assert git(root / "kb", "rev-parse", "--is-shallow-repository") == "false"
    assert git(root / "kb", "rev-list", "--count", "HEAD") == "3"


def test_a_retry_after_a_failed_fetch_stays_shallow(tmp_path: Path, root: Path) -> None:
    bare, _sha = make_remote(tmp_path, "kb")
    newer = git(bare, "rev-parse", "HEAD")
    write_pins(root, ("kb", (tmp_path / "missing.git").as_uri(), newer))
    assert run(root) == 1
    write_pins(root, ("kb", bare.as_uri(), newer))
    assert run(root) == 0
    assert git(root / "kb", "rev-parse", "--is-shallow-repository") == "true"

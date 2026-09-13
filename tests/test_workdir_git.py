"""Read-only git module, contracted against real fixture repos.

Each test builds an origin repo, clones it into the project workdir itself, and
drives the module the way the routes do. Nothing here touches a real working
tree the module isn't allowed to mutate.
"""

import base64
import uuid
from pathlib import Path

import pytest

from pypsa_app.backend.models import Project
from pypsa_app.backend.process.command import GitError
from pypsa_app.backend.services import workdir_git
from pypsa_app.backend.services.project_workdir import (
    app_dir,
    has_workflow_clone,
    project_dir,
)
from pypsa_app.backend.services.workdir_git import (
    ChangedFile,
    anchor_ref,
    clone_auth_env,
    clone_repo,
    commit_tree_of,
    diff_summary,
    file_patch,
    head_sha,
    head_sha_at,
    origin_url,
    show_file,
    snapshot_tree,
)
from pypsa_app.backend.settings import settings
from snakedispatch.control import APP_DIR
from tests.helpers.git import git


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Project, Path]:
    """A project whose workdir is a clone of a small origin repo."""
    monkeypatch.setattr(settings, "projects_root", str(tmp_path / "projects"))
    origin = tmp_path / "origin"
    origin.mkdir()
    git("init", "-b", "main", cwd=origin)
    (origin / "Snakefile").write_text("rule all:\n    shell: 'echo hi'\n")
    (origin / "config.yaml").write_text("scenario: base\nyears:\n  - 2030\n")
    (origin / ".gitignore").write_text("results/\nresources/\n.snakemake/\n")
    git("add", ".", cwd=origin)
    git("commit", "-m", "init", cwd=origin)

    proj = Project(id=uuid.uuid4(), name="p")
    wd = project_dir(proj)
    wd.parent.mkdir(parents=True)
    git("clone", str(origin), str(wd), cwd=tmp_path)
    # What clone_workspace leaves behind, so the app dir never dirties the tree.
    (wd / ".git" / "info" / "exclude").write_text(".pypsa-app/\n")
    return proj, wd


def test_clone_detection_and_head(project: tuple[Project, Path]) -> None:
    proj, wd = project

    assert has_workflow_clone(proj) is True
    assert head_sha(proj) == git("rev-parse", "HEAD", cwd=wd)


def test_no_clone_project() -> None:
    proj = Project(id=uuid.uuid4(), name="p")

    assert has_workflow_clone(proj) is False
    assert head_sha(proj) is None


def test_snapshot_of_clean_clone_equals_head_tree(
    project: tuple[Project, Path],
) -> None:
    proj, _wd = project
    head_tree = commit_tree_of(proj, "HEAD")

    snap = snapshot_tree(proj)

    assert snap == head_tree
    assert diff_summary(proj, head_tree, snap) == []


def test_snapshot_keeps_tracked_files_that_an_ignore_rule_matches(
    project: tuple[Project, Path],
) -> None:
    """pypsa-eur tracks data/*.csv under an ignored data/, and so must the snapshot."""
    proj, wd = project
    (wd / "data").mkdir()
    (wd / "data" / "costs.csv").write_text("tech,cost\nwind,1\n")
    (wd / ".gitignore").write_text("results/\nresources/\n.snakemake/\n/data/*\n")
    git("add", "-f", "data/costs.csv", ".gitignore", cwd=wd)
    git("commit", "-m", "track a csv under an ignored dir", cwd=wd)
    head_tree = commit_tree_of(proj, "HEAD")

    assert snapshot_tree(proj) == head_tree

    # Still a working tree: an edit to that file shows, an untracked one there does not.
    (wd / "data" / "costs.csv").write_text("tech,cost\nwind,2\n")
    (wd / "data" / "scratch.csv").write_text("ignored\n")
    snap = snapshot_tree(proj)
    assert [(f.path, f.status) for f in diff_summary(proj, head_tree, snap)] == [
        ("data/costs.csv", "modified")
    ]


def test_modified_file_reports_counts_and_patch(
    project: tuple[Project, Path],
) -> None:
    proj, wd = project
    head_tree = commit_tree_of(proj, "HEAD")
    (wd / "config.yaml").write_text("scenario: high\nyears:\n  - 2030\n  - 2040\n")

    snap = snapshot_tree(proj)
    changes = diff_summary(proj, head_tree, snap)

    assert changes == [
        ChangedFile("config.yaml", "modified", additions=2, deletions=1, old_path=None)
    ]
    patch = file_patch(proj, head_tree, snap, "config.yaml")
    assert "diff --git" in patch
    assert "--- a/config.yaml" in patch
    assert "+++ b/config.yaml" in patch
    assert "@@" in patch


def test_added_untracked_file(project: tuple[Project, Path]) -> None:
    proj, wd = project
    head_tree = commit_tree_of(proj, "HEAD")
    (wd / "new.txt").write_text("hello\nworld\n")

    snap = snapshot_tree(proj)
    changes = diff_summary(proj, head_tree, snap)

    assert changes == [
        ChangedFile("new.txt", "added", additions=2, deletions=0, old_path=None)
    ]
    patch = file_patch(proj, head_tree, snap, "new.txt")
    assert "+hello" in patch
    assert "+world" in patch


def test_deleted_file(project: tuple[Project, Path]) -> None:
    proj, wd = project
    head_tree = commit_tree_of(proj, "HEAD")
    (wd / "Snakefile").unlink()

    snap = snapshot_tree(proj)
    changes = diff_summary(proj, head_tree, snap)

    assert changes == [
        ChangedFile("Snakefile", "deleted", additions=0, deletions=2, old_path=None)
    ]


def test_renamed_file(project: tuple[Project, Path]) -> None:
    proj, wd = project
    head_tree = commit_tree_of(proj, "HEAD")
    (wd / "Snakefile").rename(wd / "Snakefile.moved")

    snap = snapshot_tree(proj)
    changes = diff_summary(proj, head_tree, snap)

    assert changes == [
        ChangedFile("Snakefile.moved", "renamed", 0, 0, old_path="Snakefile")
    ]


def test_gitignored_file_stays_out_of_tree(
    project: tuple[Project, Path],
) -> None:
    proj, wd = project
    head_tree = commit_tree_of(proj, "HEAD")
    (wd / "results").mkdir()
    (wd / "results" / "net.nc").write_text("ignored output")

    snap = snapshot_tree(proj)

    assert snap == head_tree
    assert show_file(proj, snap, "results/net.nc") is None


def test_app_dir_and_top_level_symlink_stay_out(
    project: tuple[Project, Path],
) -> None:
    proj, wd = project
    head_tree = commit_tree_of(proj, "HEAD")
    control = app_dir(proj)
    control.mkdir()
    (control / ".proj").write_text("12345")
    (control / "snkmt.db").write_text("stale")
    (control / "project.json").write_text("{}")
    shared = wd.parent / "shared_cutouts"
    shared.mkdir()
    (wd / "cutouts").symlink_to(shared)

    snap = snapshot_tree(proj)

    assert snap == head_tree
    assert diff_summary(proj, head_tree, snap) == []


def test_file_patch_unchanged_returns_empty(
    project: tuple[Project, Path],
) -> None:
    proj, _wd = project
    head_tree = commit_tree_of(proj, "HEAD")

    snap = snapshot_tree(proj)

    assert file_patch(proj, head_tree, snap, "config.yaml") == ""


def test_show_file_at_pinned_sha_and_missing_path(
    project: tuple[Project, Path],
) -> None:
    proj, _wd = project

    content = show_file(proj, "HEAD", "config.yaml")
    assert content == "scenario: base\nyears:\n  - 2030\n"
    assert show_file(proj, "HEAD", "does/not/exist.txt") is None


def test_anchor_ref_keeps_snapshot_tree_alive_across_gc(
    project: tuple[Project, Path],
) -> None:
    proj, wd = project
    (wd / "config.yaml").write_text("scenario: gc-test\n")
    snap = snapshot_tree(proj)
    assert git("cat-file", "-t", snap, cwd=wd) == "tree"

    anchor_ref(proj, "snap-1", snap)
    git("gc", "--prune=now", cwd=wd)

    assert git("cat-file", "-t", snap, cwd=wd) == "tree"


def test_git_failure_surfaces_as_git_error(
    project: tuple[Project, Path],
) -> None:
    proj, _wd = project

    with pytest.raises(GitError):
        commit_tree_of(proj, "no-such-committish")


def test_the_clone_is_the_project_dir_itself(
    project: tuple[Project, Path],
) -> None:
    proj, wd = project

    assert wd == project_dir(proj)
    assert (project_dir(proj) / ".git").is_dir()
    assert not (project_dir(proj) / "workflow").exists()


def test_a_registered_project_reads_its_own_directory(
    project: tuple[Project, Path], tmp_path: Path
) -> None:
    # The same clone, reached through Project.path instead of the id-keyed dir.
    _proj, wd = project
    registered = Project(id=uuid.uuid4(), name="r", path=str(wd))

    assert has_workflow_clone(registered) is True
    assert head_sha(registered) == git("rev-parse", "HEAD", cwd=wd)
    assert project_dir(registered) == wd


# --- path-based helpers, for registration before a row exists -------------


def test_head_sha_at_reads_a_repo_by_path(project: tuple[Project, Path]) -> None:
    _proj, wd = project

    assert head_sha_at(wd) == git("rev-parse", "HEAD", cwd=wd)


def test_head_sha_at_is_none_for_a_non_repo(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()

    assert head_sha_at(plain) is None


def test_origin_url_reads_the_remote_by_path(
    project: tuple[Project, Path], tmp_path: Path
) -> None:
    _proj, wd = project

    assert origin_url(wd) == str(tmp_path / "origin")


def test_origin_url_is_none_without_a_remote(tmp_path: Path) -> None:
    solo = tmp_path / "solo"
    solo.mkdir()
    git("init", "-b", "main", cwd=solo)

    assert origin_url(solo) is None


# --- clone_repo -------------------------------------------------------------


def test_clone_repo_at_a_commit_sha_checks_out_detached(tmp_path: Path) -> None:
    origin = tmp_path / "origin"
    origin.mkdir()
    git("init", "-b", "main", cwd=origin)
    (origin / "a.txt").write_text("first\n")
    git("add", ".", cwd=origin)
    git("commit", "-m", "first", cwd=origin)
    first_sha = git("rev-parse", "HEAD", cwd=origin)
    (origin / "a.txt").write_text("second\n")
    git("add", ".", cwd=origin)
    git("commit", "-m", "second", cwd=origin)

    dest = tmp_path / "clone"
    clone_repo(str(origin), dest, first_sha)

    assert git("rev-parse", "HEAD", cwd=dest) == first_sha
    assert not (dest / ".git" / "HEAD").read_text().startswith("ref:")
    assert (dest / "a.txt").read_text() == "first\n"


def test_clone_repo_without_a_ref_stays_on_the_default_branch(
    tmp_path: Path,
) -> None:
    origin = tmp_path / "origin"
    origin.mkdir()
    git("init", "-b", "main", cwd=origin)
    (origin / "a.txt").write_text("hi\n")
    git("add", ".", cwd=origin)
    git("commit", "-m", "init", cwd=origin)

    dest = tmp_path / "clone"
    clone_repo(str(origin), dest)

    assert git("rev-parse", "HEAD", cwd=dest) == git("rev-parse", "HEAD", cwd=origin)


def test_clone_repo_into_a_dir_holding_only_the_app_dir_keeps_it(
    tmp_path: Path,
) -> None:
    """A provisioned project's app dir exists before its first clone (eager
    creation at project creation time), so `dest` already holds `.pypsa-app/`
    when `clone_repo` runs. init+fetch populates the repo in place around it
    rather than needing an empty-looking target the way `git clone` does, so
    the dir must survive untouched.
    """
    origin = tmp_path / "origin"
    origin.mkdir()
    git("init", "-b", "main", cwd=origin)
    (origin / "a.txt").write_text("hi\n")
    git("add", ".", cwd=origin)
    git("commit", "-m", "init", cwd=origin)

    dest = tmp_path / "clone"
    (dest / APP_DIR).mkdir(parents=True)
    (dest / APP_DIR / "project.json").write_text('{"project_id": "keep-me"}')

    clone_repo(str(origin), dest)

    assert (dest / "a.txt").read_text() == "hi\n"
    assert (dest / APP_DIR / "project.json").read_text() == '{"project_id": "keep-me"}'
    assert git("rev-parse", "HEAD", cwd=dest) == git("rev-parse", "HEAD", cwd=origin)


def test_clone_repo_cleans_up_git_dir_on_failure_and_keeps_app_dir(
    tmp_path: Path,
) -> None:
    """A failed fetch (here, a ref that doesn't exist on the remote) must not
    wedge the destination: a half-initialized `.git` with no commit would make
    `clone_workspace`'s `(dest / ".git").is_dir()` guard treat the clone as
    already under way forever, and a raw `git init` retry would then hit
    "remote origin already exists". `.pypsa-app/`, already sitting in `dest`
    before this first (failing) attempt, must survive untouched, and a second
    attempt into the same dir must succeed cleanly.
    """
    origin = tmp_path / "origin"
    origin.mkdir()
    git("init", "-b", "main", cwd=origin)
    (origin / "a.txt").write_text("hi\n")
    git("add", ".", cwd=origin)
    git("commit", "-m", "init", cwd=origin)

    dest = tmp_path / "clone"
    (dest / APP_DIR).mkdir(parents=True)
    (dest / APP_DIR / "project.json").write_text('{"project_id": "keep-me"}')

    with pytest.raises(GitError):
        clone_repo(str(origin), dest, "no-such-ref")

    assert not (dest / ".git").exists()
    assert (dest / APP_DIR / "project.json").read_text() == '{"project_id": "keep-me"}'

    clone_repo(str(origin), dest)

    assert (dest / "a.txt").read_text() == "hi\n"
    assert (dest / APP_DIR / "project.json").read_text() == '{"project_id": "keep-me"}'
    assert git("rev-parse", "HEAD", cwd=dest) == git("rev-parse", "HEAD", cwd=origin)


def test_clone_repo_on_a_local_path_origin_works_with_a_token_configured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The token env is inert for a url that isn't the default repo's host."""
    monkeypatch.setattr(settings, "workflow_repo_token", "secret-token")
    origin = tmp_path / "origin"
    origin.mkdir()
    git("init", "-b", "main", cwd=origin)
    (origin / "a.txt").write_text("hi\n")
    git("add", ".", cwd=origin)
    git("commit", "-m", "init", cwd=origin)

    dest = tmp_path / "clone"
    clone_repo(str(origin), dest)

    assert git("rev-parse", "HEAD", cwd=dest) == git("rev-parse", "HEAD", cwd=origin)


def test_clone_repo_passes_the_auth_env_to_run_git_for_a_matching_url(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        settings, "default_workflow_repo", "https://example.com/org/repo"
    )
    monkeypatch.setattr(settings, "workflow_repo_token", "secret-token")
    calls: list[tuple[tuple[str, ...], dict[str, str] | None]] = []

    def fake_run_git(
        args: list[str],
        *,
        cwd: Path,
        timeout: float | None = None,
        env: dict[str, str] | None = None,
        check: bool = True,
    ):
        calls.append((tuple(args), env))

        class _Result:
            stdout = ""

        return _Result()

    monkeypatch.setattr(workdir_git, "run_git", fake_run_git)
    dest = tmp_path / "clone"

    clone_repo("https://example.com/org/repo", dest, "abc123")

    expected_env = clone_auth_env("https://example.com/org/repo")
    assert expected_env
    assert calls[0] == (("init",), None)
    assert calls[1] == (
        ("remote", "add", "origin", "https://example.com/org/repo"),
        None,
    )
    assert calls[2] == (("fetch", "origin", "abc123"), expected_env)
    assert calls[3] == (("checkout", "--detach", "FETCH_HEAD"), None)


def test_clone_repo_passes_the_auth_env_to_the_default_branch_lookup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Without a ref, the default-branch lookup is itself a network call
    (`git ls-remote`) and must carry the same auth env as the fetch."""
    monkeypatch.setattr(
        settings, "default_workflow_repo", "https://example.com/org/repo"
    )
    monkeypatch.setattr(settings, "workflow_repo_token", "secret-token")
    calls: list[tuple[tuple[str, ...], dict[str, str] | None]] = []

    def fake_run_git(
        args: list[str],
        *,
        cwd: Path,
        timeout: float | None = None,
        env: dict[str, str] | None = None,
        check: bool = True,
    ):
        calls.append((tuple(args), env))

        class _Result:
            stdout = "ref: refs/heads/main\tHEAD\n" if args[0] == "ls-remote" else ""

        return _Result()

    monkeypatch.setattr(workdir_git, "run_git", fake_run_git)
    dest = tmp_path / "clone"

    clone_repo("https://example.com/org/repo", dest)

    expected_env = clone_auth_env("https://example.com/org/repo")
    assert expected_env
    assert calls[0] == (("init",), None)
    assert calls[1] == (
        ("remote", "add", "origin", "https://example.com/org/repo"),
        None,
    )
    assert calls[2] == (
        ("ls-remote", "--symref", "https://example.com/org/repo", "HEAD"),
        expected_env,
    )
    assert calls[3] == (("fetch", "origin", "main"), expected_env)
    assert calls[4] == (("checkout", "--detach", "FETCH_HEAD"), None)


# --- clone_auth_env ----------------------------------------------------------


def test_clone_auth_env_is_empty_without_a_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "workflow_repo_token", None)
    assert clone_auth_env(settings.default_workflow_repo) == {}


def test_clone_auth_env_is_empty_for_a_url_on_another_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "workflow_repo_token", "secret-token")
    assert clone_auth_env("https://example.com/other/repo") == {}


def test_clone_auth_env_is_empty_for_a_different_repo_on_the_same_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A same-host repo other than the default one must never see the token:
    the workflow url is user input in server mode, so a host-only match would
    let any user clone a different private repo with the app's own token."""
    monkeypatch.setattr(
        settings, "default_workflow_repo", "https://github.com/lkslab/pypsa-eur"
    )
    monkeypatch.setattr(settings, "workflow_repo_token", "secret-token")

    assert clone_auth_env("https://github.com/lkslab/other-repo") == {}
    assert clone_auth_env("https://github.com/someone-else/pypsa-eur") == {}


def test_clone_auth_env_is_scoped_to_the_default_repos_origin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        settings, "default_workflow_repo", "https://github.com/lkslab/pypsa-eur"
    )
    monkeypatch.setattr(settings, "workflow_repo_token", "secret-token")

    env = clone_auth_env("https://github.com/lkslab/pypsa-eur")

    assert env == {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
        "GIT_CONFIG_VALUE_0": (
            "Authorization: Basic "
            + base64.b64encode(b"x-access-token:secret-token").decode()
        ),
    }
    header_value = env["GIT_CONFIG_VALUE_0"].removeprefix("Authorization: Basic ")
    assert base64.b64decode(header_value).decode() == "x-access-token:secret-token"


def test_clone_auth_env_ignores_a_trailing_dot_git_on_either_side(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        settings, "default_workflow_repo", "https://github.com/lkslab/pypsa-eur"
    )
    monkeypatch.setattr(settings, "workflow_repo_token", "secret-token")

    with_suffix = clone_auth_env("https://github.com/lkslab/pypsa-eur.git")
    assert with_suffix
    assert with_suffix["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader"

    monkeypatch.setattr(
        settings, "default_workflow_repo", "https://github.com/lkslab/pypsa-eur.git"
    )
    without_suffix = clone_auth_env("https://github.com/lkslab/pypsa-eur")
    assert without_suffix

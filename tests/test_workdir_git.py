"""Read-only git module, contracted against real fixture repos.

Each test builds an origin repo, clones it into the project workdir itself, and
drives the module the way the routes do. Nothing here touches a real working
tree the module isn't allowed to mutate.
"""

import subprocess
import uuid
from pathlib import Path

import pytest

from pypsa_app.backend.services.project_workdir import (
    app_dir,
    has_workflow_clone,
    project_dir,
)
from pypsa_app.backend.services.workdir_git import (
    ChangedFile,
    GitReadError,
    anchor_ref,
    commit_tree_of,
    diff_summary,
    file_patch,
    head_sha,
    show_file,
    snapshot_tree,
)
from pypsa_app.backend.settings import settings


def _git(*args: str, cwd: Path) -> str:
    result = subprocess.run(
        ["git", "-c", "user.email=test@test", "-c", "user.name=test", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[uuid.UUID, Path]:
    """A project whose workdir is a clone of a small origin repo."""
    monkeypatch.setattr(settings, "projects_root", str(tmp_path / "projects"))
    origin = tmp_path / "origin"
    origin.mkdir()
    _git("init", "-b", "main", cwd=origin)
    (origin / "Snakefile").write_text("rule all:\n    shell: 'echo hi'\n")
    (origin / "config.yaml").write_text("scenario: base\nyears:\n  - 2030\n")
    (origin / ".gitignore").write_text("results/\nresources/\n.snakemake/\n")
    _git("add", ".", cwd=origin)
    _git("commit", "-m", "init", cwd=origin)

    pid = uuid.uuid4()
    wd = project_dir(pid)
    wd.parent.mkdir(parents=True)
    _git("clone", str(origin), str(wd), cwd=tmp_path)
    # What prepare_keyed leaves behind, so the app dir never dirties the tree.
    (wd / ".git" / "info" / "exclude").write_text(".pypsa-app/\n")
    return pid, wd


def test_clone_detection_and_head(project: tuple[uuid.UUID, Path]) -> None:
    pid, wd = project

    assert has_workflow_clone(pid) is True
    assert head_sha(pid) == _git("rev-parse", "HEAD", cwd=wd)


def test_no_clone_project() -> None:
    pid = uuid.uuid4()

    assert has_workflow_clone(pid) is False
    assert head_sha(pid) is None


def test_snapshot_of_clean_clone_equals_head_tree(
    project: tuple[uuid.UUID, Path],
) -> None:
    pid, _wd = project
    head_tree = commit_tree_of(pid, "HEAD")

    snap = snapshot_tree(pid)

    assert snap == head_tree
    assert diff_summary(pid, head_tree, snap) == []


def test_modified_file_reports_counts_and_patch(
    project: tuple[uuid.UUID, Path],
) -> None:
    pid, wd = project
    head_tree = commit_tree_of(pid, "HEAD")
    (wd / "config.yaml").write_text("scenario: high\nyears:\n  - 2030\n  - 2040\n")

    snap = snapshot_tree(pid)
    changes = diff_summary(pid, head_tree, snap)

    assert changes == [
        ChangedFile("config.yaml", "modified", additions=2, deletions=1, old_path=None)
    ]
    patch = file_patch(pid, head_tree, snap, "config.yaml")
    assert "diff --git" in patch
    assert "--- a/config.yaml" in patch
    assert "+++ b/config.yaml" in patch
    assert "@@" in patch


def test_added_untracked_file(project: tuple[uuid.UUID, Path]) -> None:
    pid, wd = project
    head_tree = commit_tree_of(pid, "HEAD")
    (wd / "new.txt").write_text("hello\nworld\n")

    snap = snapshot_tree(pid)
    changes = diff_summary(pid, head_tree, snap)

    assert changes == [
        ChangedFile("new.txt", "added", additions=2, deletions=0, old_path=None)
    ]
    patch = file_patch(pid, head_tree, snap, "new.txt")
    assert "+hello" in patch
    assert "+world" in patch


def test_deleted_file(project: tuple[uuid.UUID, Path]) -> None:
    pid, wd = project
    head_tree = commit_tree_of(pid, "HEAD")
    (wd / "Snakefile").unlink()

    snap = snapshot_tree(pid)
    changes = diff_summary(pid, head_tree, snap)

    assert changes == [
        ChangedFile("Snakefile", "deleted", additions=0, deletions=2, old_path=None)
    ]


def test_renamed_file(project: tuple[uuid.UUID, Path]) -> None:
    pid, wd = project
    head_tree = commit_tree_of(pid, "HEAD")
    (wd / "Snakefile").rename(wd / "Snakefile.moved")

    snap = snapshot_tree(pid)
    changes = diff_summary(pid, head_tree, snap)

    assert changes == [
        ChangedFile("Snakefile.moved", "renamed", 0, 0, old_path="Snakefile")
    ]


def test_gitignored_file_stays_out_of_tree(
    project: tuple[uuid.UUID, Path],
) -> None:
    pid, wd = project
    head_tree = commit_tree_of(pid, "HEAD")
    (wd / "results").mkdir()
    (wd / "results" / "net.nc").write_text("ignored output")

    snap = snapshot_tree(pid)

    assert snap == head_tree
    assert show_file(pid, snap, "results/net.nc") is None


def test_app_dir_and_top_level_symlink_stay_out(
    project: tuple[uuid.UUID, Path],
) -> None:
    pid, wd = project
    head_tree = commit_tree_of(pid, "HEAD")
    control = app_dir(pid)
    control.mkdir()
    (control / ".pid").write_text("12345")
    (control / "snkmt.db").write_text("stale")
    (control / "project.json").write_text("{}")
    shared = wd.parent / "shared_cutouts"
    shared.mkdir()
    (wd / "cutouts").symlink_to(shared)

    snap = snapshot_tree(pid)

    assert snap == head_tree
    assert diff_summary(pid, head_tree, snap) == []


def test_file_patch_unchanged_returns_empty(
    project: tuple[uuid.UUID, Path],
) -> None:
    pid, _wd = project
    head_tree = commit_tree_of(pid, "HEAD")

    snap = snapshot_tree(pid)

    assert file_patch(pid, head_tree, snap, "config.yaml") == ""


def test_show_file_at_pinned_sha_and_missing_path(
    project: tuple[uuid.UUID, Path],
) -> None:
    pid, _wd = project

    content = show_file(pid, "HEAD", "config.yaml")
    assert content == "scenario: base\nyears:\n  - 2030\n"
    assert show_file(pid, "HEAD", "does/not/exist.txt") is None


def test_anchor_ref_keeps_snapshot_tree_alive_across_gc(
    project: tuple[uuid.UUID, Path],
) -> None:
    pid, wd = project
    (wd / "config.yaml").write_text("scenario: gc-test\n")
    snap = snapshot_tree(pid)
    assert _git("cat-file", "-t", snap, cwd=wd) == "tree"

    anchor_ref(pid, "snap-1", snap)
    _git("gc", "--prune=now", cwd=wd)

    assert _git("cat-file", "-t", snap, cwd=wd) == "tree"


def test_git_failure_surfaces_as_git_read_error(
    project: tuple[uuid.UUID, Path],
) -> None:
    pid, _wd = project

    with pytest.raises(GitReadError):
        commit_tree_of(pid, "no-such-committish")


def test_the_clone_is_the_project_dir_itself(
    project: tuple[uuid.UUID, Path],
) -> None:
    pid, wd = project

    assert wd == project_dir(pid)
    assert (project_dir(pid) / ".git").is_dir()
    assert not (project_dir(pid) / "workflow").exists()

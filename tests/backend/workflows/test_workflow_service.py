"""The workflow clone service: selection resolution, cloning, and status.

`resolve_clone` is the choke point every clone path routes through, built on the
registry and the default_model setting.
`workflow_status` reads the open clone job and the project's clone error when there
is no checkout on disk yet.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import ConflictError, UnprocessableError
from pypsa_app.backend.models import Project
from pypsa_app.backend.services.projects.workflow import (
    clone_workflow,
    workflow_status,
)
from pypsa_app.backend.workdir.paths import has_workflow, project_dir
from pypsa_app.backend.workflows.selection import (
    CloneTarget,
    default_workflow_url,
    normalize_repo_url,
    resolve_clone,
)
from knowledge import Registry
from tests.support.git import git, mark_checkout
from tests.support.jobs import run_clone
from tests.support.knowledge import FIXTURE_TREE
from tests.support.settings import settings_override

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

def _make_local_repo(tmp_path: Path, *, branch: str = "master") -> Path:
    """A tiny local git repo on ``branch``, usable as a clone source."""
    repo = tmp_path / "origin"
    repo.mkdir()
    git("init", "-b", branch, cwd=repo)
    (repo / "Snakefile").write_text("rule all:\n    shell: 'true'\n")
    git("add", "-A", cwd=repo)
    git("commit", "-m", "init", cwd=repo)
    return repo




@pytest.fixture
def fixture_registry() -> None:
    settings_override(knowledge_dir=str(FIXTURE_TREE), default_model="alpha")


@pytest.mark.usefixtures("fixture_registry")
def test_a_model_id_resolves_to_its_manifest_repository_and_pinned_ref() -> None:
    manifest = Registry.open(FIXTURE_TREE).manifest("alpha")

    assert resolve_clone(Project(), "alpha", None) == CloneTarget(
        manifest.workflow.repository, manifest.workflow.pinned_ref, "alpha"
    )


@pytest.mark.usefixtures("fixture_registry")
def test_a_model_id_with_an_explicit_ref_keeps_the_explicit_ref() -> None:
    target = resolve_clone(Project(), "alpha", "deadbeef")

    assert target.ref == "deadbeef"
    assert target.model_id == "alpha"


@pytest.mark.usefixtures("fixture_registry")
def test_a_raw_url_resolves_to_itself_and_binds_no_model() -> None:
    url = "https://example.com/study.git"

    assert resolve_clone(Project(), url, "deadbeef") == CloneTarget(
        url, "deadbeef", None
    )
    assert resolve_clone(Project(), url, None) == CloneTarget(url, None, None)


@pytest.mark.usefixtures("fixture_registry")
def test_a_raw_url_equal_to_a_manifest_repository_binds_no_model() -> None:
    url = Registry.open(FIXTURE_TREE).manifest("alpha").workflow.repository

    assert resolve_clone(Project(), url, None).model_id is None


@pytest.mark.usefixtures("fixture_registry")
def test_an_unknown_string_is_a_422_listing_the_registry_ids() -> None:
    with pytest.raises(UnprocessableError) as exc_info:
        resolve_clone(Project(), "nonsense-model", None)
    assert exc_info.value.status_code == 422
    assert "alpha" in exc_info.value.detail
    assert "http(s)" in exc_info.value.detail


@pytest.mark.usefixtures("fixture_registry")
def test_an_empty_request_resolves_the_default_model_of_an_unbound_project() -> None:
    assert resolve_clone(Project(), None, None).model_id == "alpha"
    assert resolve_clone(Project(), "", None).model_id == "alpha"


@pytest.mark.usefixtures("fixture_registry")
def test_an_empty_request_resolves_the_projects_own_model() -> None:
    settings_override(knowledge_dir=str(FIXTURE_TREE), default_model="alpha")
    project = Project(model_id="alpha")

    assert resolve_clone(project, None, None).model_id == "alpha"


@pytest.mark.usefixtures("fixture_registry")
def test_an_empty_retry_reuses_the_stored_ref_of_a_model_bound_project() -> None:
    project = Project(
        model_id="alpha",
        workflow_url="https://example.org/org/alpha.git",
        workflow_ref="dev",
    )

    assert resolve_clone(project, None, None).ref == "dev"


@pytest.mark.usefixtures("fixture_registry")
def test_another_model_after_the_first_clone_is_a_conflict_naming_the_bound() -> None:
    project = Project(model_id="alpha", workflow_url="https://example.org/org/alpha.git")

    with pytest.raises(ConflictError, match="alpha"):
        resolve_clone(project, "https://example.com/other.git", None)


@pytest.mark.usefixtures("fixture_registry")
def test_the_bound_model_again_after_the_first_clone_resolves() -> None:
    project = Project(model_id="alpha", workflow_url="https://example.org/org/alpha.git")

    assert resolve_clone(project, "alpha", None).model_id == "alpha"


def test_normalize_repo_url_ignores_git_suffix_slash_and_case() -> None:
    assert normalize_repo_url("https://GitHub.com/Org/Repo.git/") == (
        "https://github.com/org/repo"
    )
    assert normalize_repo_url("https://github.com/org/repo") == (
        "https://github.com/org/repo"
    )


def test_normalize_repo_url_maps_ssh_remotes_to_https() -> None:
    assert normalize_repo_url("git@github.com:Org/Repo.git") == (
        "https://github.com/org/repo"
    )
    assert normalize_repo_url("ssh://git@github.com/Org/Repo.git") == (
        "https://github.com/org/repo"
    )


def test_default_workflow_url_is_the_default_models_repository() -> None:
    settings_override(knowledge_dir=str(FIXTURE_TREE), default_model="alpha")

    assert default_workflow_url() == (
        Registry.open(FIXTURE_TREE).manifest("alpha").workflow.repository
    )


# --- clone_workflow ---------------------------------------------------------


def test_clone_workflow_clones_and_sets_url_and_sha(
    db: Session, tmp_path: Path
) -> None:
    repo = _make_local_repo(tmp_path)
    project = Project(name="p")
    db.add(project)
    db.commit()
    project_id = project.id

    sha = run_clone(project_id, str(repo), "master")

    assert git("rev-parse", "--verify", sha, cwd=repo)
    assert (project_dir(project) / ".git").is_dir()
    with new_session() as fresh:
        pinned = fresh.get(Project, project_id)
        assert pinned.workflow_url == str(repo)
        assert pinned.workflow_sha == sha


def test_clone_workflow_fills_an_empty_vm_mountpoint_git_dir(
    db: Session, tmp_path: Path
) -> None:
    """A microVM tool call before the first clone leaves an empty `.git`
    mountpoint behind, which is neither a checkout nor foreign content."""
    repo = _make_local_repo(tmp_path)
    project = Project(name="p")
    db.add(project)
    db.commit()
    (project_dir(project) / ".git").mkdir(parents=True)
    assert not has_workflow(project)

    sha = run_clone(project.id, str(repo), "master")

    assert git("rev-parse", "HEAD", cwd=project_dir(project)) == sha
    db.refresh(project)
    assert has_workflow(project)


def test_clone_workflow_on_a_populated_dir_is_a_no_op_returning_the_sha(
    db: Session, tmp_path: Path
) -> None:
    repo = _make_local_repo(tmp_path)
    project = Project(name="p")
    db.add(project)
    db.commit()
    project_id = project.id

    first = run_clone(project_id, str(repo), "master")
    # A second attempt reads the existing clone.
    again = clone_workflow(project_id)

    assert again == first
    with new_session() as fresh:
        pinned = fresh.get(Project, project_id)
        assert pinned.workflow_url == str(repo)
        assert pinned.workflow_sha == first


def test_clone_workflow_refuses_a_dir_with_a_stray_file(
    db: Session, tmp_path: Path
) -> None:
    repo = _make_local_repo(tmp_path)
    project = Project(name="p")
    db.add(project)
    db.commit()
    project_id = project.id

    dest = project_dir(project)
    dest.mkdir(parents=True)
    (dest / "leftover.txt").write_text("not a clone")

    with pytest.raises(ConflictError) as exc_info:
        run_clone(project_id, str(repo), "master")
    assert exc_info.value.status_code == 409


def test_clone_workflow_repairs_a_landed_checkout_with_no_recorded_sha(
    db: Session, tmp_path: Path
) -> None:
    """A `.git` dir that landed but never got written to the row (a worker
    crash between the clone and its own commit, or a pre-fix row) self-heals
    on the next call instead of staying `cloning`/`absent` forever."""
    repo = _make_local_repo(tmp_path)
    project = Project(name="p")
    db.add(project)
    db.commit()
    project_id = project.id

    dest = project_dir(project)
    dest.mkdir(parents=True)
    git("clone", str(repo), str(dest), cwd=tmp_path)
    expected_sha = git("rev-parse", "HEAD", cwd=dest)
    assert project.workflow_url is None
    assert project.workflow_sha is None

    sha = run_clone(project_id, str(repo), "master")

    assert sha == expected_sha
    with new_session() as fresh:
        pinned = fresh.get(Project, project_id)
        assert pinned.workflow_url == str(repo)
        assert pinned.workflow_sha == expected_sha


# --- workflow_status ---------------------------------------------------------


async def test_workflow_status_is_ready_with_branch_for_a_branch_checkout(
    db: Session, tmp_path: Path
) -> None:
    """`clone_workflow` itself always checks out detached (`git.clone_repo`'s
    own contract), so a live branch only shows up on a checkout built the way
    registration adopts one: a plain `git clone`, left on its branch."""
    repo = _make_local_repo(tmp_path, branch="feature")
    project = Project(name="p", path=str(tmp_path / "checkout"))
    db.add(project)
    db.commit()
    git("clone", str(repo), str(project_dir(project)), cwd=tmp_path)
    # `ready` gates a provisioned project on the row's own sha, but a
    # registered project (`path` set) is ready off the checkout alone; set
    # the sha anyway since registration itself always tries to record one.
    project.workflow_sha = git("rev-parse", "HEAD", cwd=project_dir(project))
    db.commit()

    info = await workflow_status(db, project)

    assert info.status == "ready"
    assert info.branch == "feature"


async def test_workflow_status_is_ready_for_a_registered_project_with_an_unborn_head(
    db: Session, tmp_path: Path
) -> None:
    """Registration records `workflow_sha` from whatever HEAD it found, which
    is `None` for a bare `git init` dir with no commits yet. A registered
    project must still read `ready` off the checkout alone, or the UI would
    offer a clone that the route refuses for an already-registered path."""
    project = Project(name="p", path=str(tmp_path / "checkout"))
    db.add(project)
    db.commit()
    dest = project_dir(project)
    dest.mkdir(parents=True)
    git("init", "-b", "main", cwd=dest)
    assert project.workflow_sha is None

    info = await workflow_status(db, project)

    assert info.status == "ready"
    assert info.branch is None


async def test_workflow_status_branch_is_none_for_a_detached_checkout(
    db: Session, tmp_path: Path
) -> None:
    repo = _make_local_repo(tmp_path)
    project = Project(name="p")
    db.add(project)
    db.commit()
    project_id = project.id
    sha = run_clone(project_id, str(repo), "master")
    git("checkout", "--detach", sha, cwd=project_dir(project))
    # clone_workflow wrote the sha through its own session; this test's
    # object needs a refresh to see it before the `ready` gate reads it.
    db.refresh(project)

    info = await workflow_status(db, project)

    assert info.status == "ready"
    assert info.branch is None


def _open_clone(db: Session, project: Project) -> None:
    jobs.enqueue(db, "clone", project.id, group_key=f"project:{project.id}")
    db.commit()


def _failed_clone(db: Session, project: Project, error: str) -> None:
    project.workflow_error = error
    db.commit()


async def test_workflow_status_is_absent_with_nothing(db: Session) -> None:
    project = Project(name="p")
    db.add(project)
    db.commit()

    info = await workflow_status(db, project)

    assert info.status == "absent"


async def test_workflow_status_is_cloning_while_the_clone_job_is_open(
    db: Session,
) -> None:
    project = Project(name="p")
    db.add(project)
    db.commit()
    _open_clone(db, project)

    info = await workflow_status(db, project)

    assert info.status == "cloning"


async def test_workflow_status_with_a_git_dir_but_no_sha_and_an_open_job_is_cloning(
    db: Session,
) -> None:
    """A `.git` dir lands before the clone's sha is written, so a project caught in that
    window falls through to the open job rather than reading `ready`.
    """
    project = Project(name="p")
    db.add(project)
    db.commit()
    dest = project_dir(project)
    dest.mkdir(parents=True)
    git("init", "-b", "main", cwd=dest)
    assert project.workflow_sha is None
    _open_clone(db, project)

    info = await workflow_status(db, project)

    assert info.status == "cloning"


def test_a_provisioned_checkout_without_a_sha_is_not_ready(db: Session) -> None:
    """Mid-clone, `git init` has landed but the sha is not recorded yet."""
    project = Project(name="p")
    db.add(project)
    db.commit()
    mark_checkout(project_dir(project))

    assert not has_workflow(project)

    project.workflow_sha = "a" * 40
    assert has_workflow(project)


def test_a_registered_checkout_without_a_sha_is_ready(
    db: Session, tmp_path: Path
) -> None:
    """Registration records no sha for an unborn HEAD, and never clones."""
    root = tmp_path / "registered"
    mark_checkout(root)
    project = Project(name="p", path=str(root))
    db.add(project)
    db.commit()

    assert project.workflow_sha is None
    assert has_workflow(project)


async def test_workflow_status_is_failed_from_the_column(db: Session) -> None:
    project = Project(name="p")
    db.add(project)
    db.commit()
    _failed_clone(db, project, "repository not found")

    info = await workflow_status(db, project)

    assert info.status == "failed"
    assert info.error == "repository not found"


async def test_workflow_status_ready_wins_over_an_open_job(db: Session) -> None:
    project = Project(name="p", workflow_sha="a" * 40)
    db.add(project)
    db.commit()
    mark_checkout(project_dir(project))
    _open_clone(db, project)

    info = await workflow_status(db, project)

    assert info.status == "ready"

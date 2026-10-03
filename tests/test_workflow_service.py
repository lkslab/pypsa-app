"""The workflow clone service: selection resolution, cloning, and status.

`resolve_workflow_selection` is the choke point every clone path routes
through, built on the workflow catalog and the default_workflow setting.
`clone_workflow` and `workflow_status` are exercised against the Prefect test
harness, since status reads the latest tagged flow run when there is no
checkout on disk yet.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from prefect import flow
from prefect.client.orchestration import get_client

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Project
from pypsa_app.backend.services.agent.workflow_configs import project_workflow_configs
from pypsa_app.backend.services.projects.workdir import (
    WorkflowNotReadyError,
    has_workflow,
    project_dir,
)
from pypsa_app.backend.services.projects.workflow import (
    WORKFLOW_CLONE_TAG,
    WorkflowRequestError,
    clone_workflow,
    default_workflow_url,
    project_tag,
    resolve_workflow_selection,
    workflow_status,
)
from pypsa_app.backend.services.projects.workflow import settings as workflow_settings
from pypsa_app.backend.settings import Settings, settings
from pypsa_app.backend.workflow_catalog import CATALOG
from tests.helpers.git import git, mark_checkout

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from sqlalchemy.orm import Session

pytestmark = pytest.mark.prefect

PYPSA_EUR = CATALOG["pypsa-eur"]


@pytest.fixture
def db(app_factory) -> Iterator[Session]:
    app_factory()
    with new_session() as session:
        yield session


def _make_local_repo(tmp_path: Path, *, branch: str = "master") -> Path:
    """A tiny local git repo on ``branch``, usable as a clone source."""
    repo = tmp_path / "origin"
    repo.mkdir()
    git("init", "-b", branch, cwd=repo)
    (repo / "Snakefile").write_text("rule all:\n    shell: 'true'\n")
    git("add", "-A", cwd=repo)
    git("commit", "-m", "init", cwd=repo)
    return repo


# --- resolve_workflow_selection --------------------------------------------


@pytest.fixture
def pypsa_eur_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(workflow_settings, "pypsa_eur_workflow_token", "tok")


def test_a_model_id_resolves_to_its_catalog_url_and_pinned_ref(
    pypsa_eur_token: None,
) -> None:
    assert resolve_workflow_selection("pypsa-eur", None) == (
        PYPSA_EUR.repo_url,
        PYPSA_EUR.pinned_ref,
    )


def test_a_model_id_with_an_explicit_ref_keeps_the_explicit_ref(
    pypsa_eur_token: None,
) -> None:
    assert resolve_workflow_selection("pypsa-eur", "deadbeef") == (
        PYPSA_EUR.repo_url,
        "deadbeef",
    )


def test_a_private_model_without_its_token_is_a_422_naming_the_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without the read token the private repo answers 401 and git falls to
    whatever credential helper the host has, so refuse up front instead."""
    monkeypatch.setattr(workflow_settings, "pypsa_eur_workflow_token", None)
    with pytest.raises(WorkflowRequestError) as exc_info:
        resolve_workflow_selection("pypsa-eur", None)
    assert exc_info.value.status_code == 422
    assert "PYPSA_EUR_WORKFLOW_TOKEN" in exc_info.value.detail
    assert "url" in exc_info.value.detail


def test_a_raw_url_passes_through_with_the_callers_ref() -> None:
    url = "https://example.com/study.git"
    assert resolve_workflow_selection(url, "deadbeef") == (url, "deadbeef")


def test_a_raw_url_with_no_ref_gets_no_ref_when_not_the_default() -> None:
    url = "https://example.com/study.git"
    assert resolve_workflow_selection(url, None) == (url, None)


def test_an_unknown_string_is_a_422_naming_pypsa_eur() -> None:
    with pytest.raises(WorkflowRequestError) as exc_info:
        resolve_workflow_selection("nonsense-model", None)
    assert exc_info.value.status_code == 422
    assert "pypsa-eur" in exc_info.value.detail
    assert "http(s)" in exc_info.value.detail


def test_omitted_workflow_resolves_the_default_catalog_id(
    monkeypatch: pytest.MonkeyPatch, pypsa_eur_token: None
) -> None:
    monkeypatch.setattr(settings, "default_workflow", "pypsa-eur")
    assert resolve_workflow_selection(None, None) == (
        PYPSA_EUR.repo_url,
        PYPSA_EUR.pinned_ref,
    )


def test_omitted_workflow_resolves_a_default_url_with_its_default_ref(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "default_workflow", "https://example.com/default.git")
    monkeypatch.setattr(settings, "default_workflow_ref", "cafebabe")
    assert resolve_workflow_selection(None, None) == (
        "https://example.com/default.git",
        "cafebabe",
    )


def test_default_workflow_url_matches_the_resolver(pypsa_eur_token: None) -> None:
    assert default_workflow_url() == resolve_workflow_selection(None, None)[0]


def test_default_workflow_url_needs_no_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """Read on every turn for display, so an unset token must not break turns."""
    monkeypatch.setattr(workflow_settings, "default_workflow", "pypsa-eur")
    monkeypatch.setattr(workflow_settings, "pypsa_eur_workflow_token", None)
    assert default_workflow_url() == PYPSA_EUR.repo_url


def test_settings_validator_rejects_a_default_workflow_that_is_neither() -> None:
    with pytest.raises(ValueError, match="nonsense"):
        Settings(default_workflow="nonsense")


# --- clone_workflow ---------------------------------------------------------


def test_clone_workflow_clones_and_sets_url_and_sha(
    db: Session, tmp_path: Path
) -> None:
    repo = _make_local_repo(tmp_path)
    project = Project(name="p")
    db.add(project)
    db.commit()
    project_id = project.id

    sha = clone_workflow(project_id, str(repo), "master")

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

    sha = clone_workflow(project.id, str(repo), "master")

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

    first = clone_workflow(project_id, str(repo), "master")
    # A second attempt, even with a divergent url, reads the existing clone.
    again = clone_workflow(project_id, "https://example.com/other", None)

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

    with pytest.raises(WorkflowRequestError) as exc_info:
        clone_workflow(project_id, str(repo), "master")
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

    sha = clone_workflow(project_id, str(repo), "master")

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

    info = await workflow_status(project)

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

    info = await workflow_status(project)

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
    sha = clone_workflow(project_id, str(repo), "master")
    git("checkout", "--detach", sha, cwd=project_dir(project))
    # clone_workflow wrote the sha through its own session; this test's
    # object needs a refresh to see it before the `ready` gate reads it.
    db.refresh(project)

    info = await workflow_status(project)

    assert info.status == "ready"
    assert info.branch is None


async def test_workflow_status_is_absent_with_no_flow_run(db: Session) -> None:
    project = Project(name="p")
    db.add(project)
    db.commit()

    info = await workflow_status(project)

    assert info.status == "absent"


@flow
def _noop_clone() -> None:  # pragma: no cover, never actually run
    pass


async def test_workflow_status_is_cloning_with_a_scheduled_tagged_run(
    db: Session,
) -> None:
    """A freshly created flow run defaults to a non-terminal state (PENDING in
    the app's own vocabulary), the same shape a just-queued clone is in."""
    project = Project(name="p")
    db.add(project)
    db.commit()

    async with get_client() as client:
        await client.create_flow_run(
            _noop_clone, tags=[WORKFLOW_CLONE_TAG, project_tag(project.id)]
        )

    info = await workflow_status(project)

    assert info.status == "cloning"


async def test_workflow_status_with_a_git_dir_but_no_sha_reads_the_tagged_run(
    db: Session, tmp_path: Path
) -> None:
    """A `.git` dir lands (`git init`) well before the clone's fetch
    finishes and its sha is written, so a project caught in that window
    must fall through to the tagged flow run rather than reading `ready`
    off the half-materialized checkout."""
    project = Project(name="p")
    db.add(project)
    db.commit()
    dest = project_dir(project)
    dest.mkdir(parents=True)
    git("init", "-b", "main", cwd=dest)
    assert project.workflow_sha is None

    async with get_client() as client:
        await client.create_flow_run(
            _noop_clone, tags=[WORKFLOW_CLONE_TAG, project_tag(project.id)]
        )

    info = await workflow_status(project)

    assert info.status == "cloning"


def test_a_provisioned_checkout_without_a_sha_is_not_ready(db: Session) -> None:
    """Mid-clone, `git init` has landed but the sha is not recorded yet."""
    project = Project(name="p")
    db.add(project)
    db.commit()
    mark_checkout(project_dir(project))

    assert not has_workflow(project)
    with pytest.raises(WorkflowNotReadyError):
        project_workflow_configs(project)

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


async def test_workflow_status_is_failed_for_a_completed_run_whose_result_errors(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mapping from a completed run's own error-shaped result, isolated
    from actually running and persisting a flow. The tagged lookup is real,
    only the terminal task-status read is stubbed."""
    from pypsa_app.backend.schemas.task import TaskStatusResponse
    from pypsa_app.backend.tasks import dispatch as dispatch_module

    project = Project(name="p")
    db.add(project)
    db.commit()

    async with get_client() as client:
        await client.create_flow_run(
            _noop_clone, tags=[WORKFLOW_CLONE_TAG, project_tag(project.id)]
        )

    async def _fake_status(task_id: str, _flow_run: object) -> TaskStatusResponse:
        return TaskStatusResponse(
            task_id=task_id,
            state="SUCCESS",
            result={"status": "error", "error": "repository not found"},
        )

    monkeypatch.setattr(dispatch_module, "status_from_flow_run", _fake_status)

    info = await workflow_status(project)

    assert info.status == "failed"
    assert info.error == "repository not found"

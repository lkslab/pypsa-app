"""The workflow-selection resolver: the choke point every workspace-pinning
path routes through, built on the workflow catalog and the default_workflow
setting.
"""

from collections.abc import Iterator

import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend.database import new_session
from pypsa_app.backend.services.projects.workspace import (
    WorkspaceRequestError,
    default_workflow_url,
    pin_workspace_workflow,
    resolve_workflow_selection,
)
from pypsa_app.backend.settings import Settings, settings
from pypsa_app.backend.workflow_catalog import CATALOG
from tests.helpers.users import add_project, add_user

PYPSA_EUR = CATALOG["pypsa-eur"]


@pytest.fixture
def db(app_factory) -> Iterator[Session]:
    app_factory()
    with new_session() as session:
        yield session


def test_a_model_id_resolves_to_its_catalog_url_and_pinned_ref() -> None:
    assert resolve_workflow_selection("pypsa-eur", None) == (
        PYPSA_EUR.repo_url,
        PYPSA_EUR.pinned_ref,
    )


def test_a_model_id_with_an_explicit_ref_keeps_the_explicit_ref() -> None:
    assert resolve_workflow_selection("pypsa-eur", "deadbeef") == (
        PYPSA_EUR.repo_url,
        "deadbeef",
    )


def test_a_raw_url_passes_through_with_the_callers_ref() -> None:
    url = "https://example.com/study.git"
    assert resolve_workflow_selection(url, "deadbeef") == (url, "deadbeef")


def test_a_raw_url_with_no_ref_gets_no_ref_when_not_the_default() -> None:
    url = "https://example.com/study.git"
    assert resolve_workflow_selection(url, None) == (url, None)


def test_an_unknown_string_is_a_422_naming_pypsa_eur() -> None:
    with pytest.raises(WorkspaceRequestError) as exc_info:
        resolve_workflow_selection("nonsense-model", None)
    assert exc_info.value.status_code == 422
    assert "pypsa-eur" in exc_info.value.detail
    assert "http(s)" in exc_info.value.detail


def test_omitted_workflow_resolves_the_default_catalog_id(
    monkeypatch: pytest.MonkeyPatch,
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


def test_default_workflow_url_matches_the_resolver() -> None:
    assert default_workflow_url() == resolve_workflow_selection(None, None)[0]


def test_pin_workspace_workflow_accepts_a_model_id_resolving_to_the_pinned_url(
    db: Session,
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    project.workflow_url = PYPSA_EUR.repo_url
    db.commit()

    url, ref = pin_workspace_workflow(db, project, "pypsa-eur", None)

    assert url == PYPSA_EUR.repo_url
    assert ref is None


def test_pin_workspace_workflow_409s_a_different_resolved_url(db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    project.workflow_url = PYPSA_EUR.repo_url
    db.commit()

    with pytest.raises(WorkspaceRequestError) as exc_info:
        pin_workspace_workflow(db, project, "https://example.com/other.git", None)
    assert exc_info.value.status_code == 409
    assert "already pinned to a different workflow" in exc_info.value.detail


def test_settings_validator_rejects_a_default_workflow_that_is_neither() -> None:
    with pytest.raises(ValueError, match="nonsense"):
        Settings(default_workflow="nonsense")

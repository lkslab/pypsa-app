"""Which workflow repo and ref a request or the instance default resolves to."""

from __future__ import annotations

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.validation import is_http_git_url
from pypsa_app.backend.workflows.profile import (
    WorkflowProfile,
    get_profile,
    profile_for_url,
    supported_ids,
)


def resolve_workflow_selection(
    workflow: str | None, ref: str | None
) -> tuple[str, str | None]:
    """The (url, ref) a `workflow`/`ref` request pair resolves to.

    The one choke point every clone path routes through. `default_workflow_ref`
    only applies to a URL that came from the default substitution. Anything
    unresolvable raises `UnprocessableError`.
    """
    selection = workflow
    from_default = False
    if not selection:
        selection = settings.default_workflow
        from_default = True

    profile = get_profile(selection)
    if profile is not None:
        return profile.repo_url, ref if ref is not None else profile.pinned_ref

    if is_http_git_url(selection):
        if ref is not None:
            return selection, ref
        return selection, settings.default_workflow_ref if from_default else None

    msg = (
        f"unknown workflow {selection!r}: expected one of {supported_ids()} "
        "or an http(s) git URL"
    )
    raise UnprocessableError(msg)


def default_workflow_url() -> str:
    """The url `settings.default_workflow` resolves to."""
    return resolve_workflow_selection(None, None)[0]


def profile_for_project_url(url: str | None) -> WorkflowProfile | None:
    """The profile for a project's `workflow_url`, else the default workflow's."""
    return profile_for_url(url or default_workflow_url())

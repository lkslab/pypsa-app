"""Which workflow repo, ref and registry model a clone request resolves to."""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

from knowledge import Registry
from pypsa_app.backend.errors import ConflictError, UnprocessableError
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.validation import is_http_git_url

if TYPE_CHECKING:
    from pypsa_app.backend.models import Project


class CloneTarget(NamedTuple):
    """What a clone request resolved to: the repo, its ref and the model bound."""

    url: str
    ref: str | None
    model_id: str | None


def normalize_repo_url(url: str) -> str:
    """`url` without a trailing slash or `.git`, lower-cased, for comparing remotes.

    SSH remotes (`git@host:owner/repo`, `ssh://git@host/owner/repo`) map to their
    https form, so a checkout cloned over SSH still matches its manifest.
    """
    out = url.strip().rstrip("/").removesuffix(".git").rstrip("/").lower()
    scheme, sep, rest = out.partition("://")
    if sep and scheme in {"ssh", "git"}:
        host, _, path = rest.partition("/")
    elif not sep and ":" in out:
        host, _, path = out.partition(":")
    else:
        return out
    return f"https://{host.rpartition('@')[2]}/{path}"


def model_for_repo_url(url: str | None, registry: Registry | None = None) -> str | None:
    """The id of the manifest whose workflow repository is `url`, else `None`."""
    if not url:
        return None
    registry = registry or Registry.open(settings.knowledge_path)
    wanted = normalize_repo_url(url)
    for model_id in registry.ids():
        if normalize_repo_url(registry.manifest(model_id).workflow.repository) == wanted:
            return model_id
    return None


def unknown_model_message(selection: str, registry: Registry) -> str:
    """The 422 text for a selection that is neither a registry id nor a URL."""
    return (
        f"unknown workflow {selection!r}: expected a registry model id "
        f"({', '.join(registry.ids()) or 'none'}) or an http(s) git URL"
    )


def resolve_clone(project: Project, workflow: str | None, ref: str | None) -> CloneTarget:
    """The `CloneTarget` a `workflow`/`ref` request on `project` resolves to.

    `workflow` is a registry id, an http(s) URL or empty (the project's model, else
    `default_model`). A different id or URL once cloned raises `ConflictError`,
    anything unresolvable `UnprocessableError`.
    """
    registry = Registry.open(settings.knowledge_path)
    cloned = project.workflow_url is not None
    selection = workflow or None

    if selection is None:
        if cloned and ref is None:
            ref = project.workflow_ref
        if project.model_id is not None:
            selection = project.model_id
        elif not cloned:
            selection = settings.default_model
        else:
            assert project.workflow_url is not None  # noqa: S101
            selection = project.workflow_url

    if selection in registry.ids():
        if cloned and selection != project.model_id:
            raise ConflictError(_bound_message(project))
        workflow_block = registry.manifest(selection).workflow
        return CloneTarget(
            workflow_block.repository,
            ref if ref is not None else workflow_block.pinned_ref,
            selection,
        )

    if is_http_git_url(selection):
        if cloned and selection != project.workflow_url:
            raise ConflictError(_bound_message(project))
        return CloneTarget(selection, ref, project.model_id if cloned else None)

    raise UnprocessableError(unknown_model_message(selection, registry))


def _bound_message(project: Project) -> str:
    if project.model_id is not None:
        return f"project is bound to model {project.model_id!r} and cannot change it"
    return f"project is bound to workflow {project.workflow_url!r} and cannot change it"


def default_workflow_url() -> str:
    """The repository of the `default_model`'s manifest."""
    registry = Registry.open(settings.knowledge_path)
    return registry.manifest(settings.default_model).workflow.repository

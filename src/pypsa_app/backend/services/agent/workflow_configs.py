"""Config files a workflow clone actually ships, so the assistant knows what it can run.

`list_baseline_variants` reads the knowledge base's shipped fixtures, not a
project's own clone, so it never sees a real config like
`config/test/config.validator.yaml`. This is a pure glob over the clone's
workdir instead, ported to no state beyond the filesystem it's handed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.services.projects.workdir import (
    WorkspaceNotReadyError,
    has_workflow_clone,
    project_dir,
)

if TYPE_CHECKING:
    from pathlib import Path

    from pypsa_app.backend.models import Project

_NESTED_GLOBS = ("**/*.yaml", "**/*.yml")
_ROOT_GLOBS = ("config*.yaml", "config*.yml")


def _is_hidden(rel: Path) -> bool:
    return any(part.startswith(".") for part in rel.parts)


def list_workflow_configs(workdir: Path) -> list[str]:
    """Sorted, de-duplicated POSIX-relative paths of the clone's config YAMLs.

    Every `*.yaml`/`*.yml` under a top-level `config/` directory, recursively,
    plus root-level `config*.yaml`/`config*.yml`. A dot-prefixed segment
    anywhere in the path (`.git`, `.snakemake`, `.pypsa-app`) is excluded.
    Every match comes from globbing under `workdir`, so a result can never
    point outside it or carry a `..` segment.
    """
    root = workdir.resolve()
    found: set[str] = set()

    config_dir = root / "config"
    if config_dir.is_dir():
        for pattern in _NESTED_GLOBS:
            for path in config_dir.glob(pattern):
                rel = path.relative_to(root)
                if path.is_file() and not _is_hidden(rel):
                    found.add(rel.as_posix())

    for pattern in _ROOT_GLOBS:
        for path in root.glob(pattern):
            rel = path.relative_to(root)
            if path.is_file() and not _is_hidden(rel):
                found.add(rel.as_posix())

    return sorted(found)


def project_workflow_configs(project: Project) -> list[str]:
    """The project's own workflow clone's config files, refusing when there
    is none yet.

    Refuses with `WorkspaceNotReadyError`, the same identity every other
    workdir write refuses with before the checkout exists, rather than a
    second error for the same condition.
    """
    if not has_workflow_clone(project):
        msg = "workspace not ready"
        raise WorkspaceNotReadyError(msg)
    return list_workflow_configs(project_dir(project))

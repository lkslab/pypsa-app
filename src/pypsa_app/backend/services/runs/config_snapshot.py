"""Capture the config file a run launched with, as a text snapshot.

Fetched once at creation and never refreshed. Failures return None so a snapshot
can never break the run creation path.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING
from urllib.parse import urlparse

import httpx

from pypsa_app.backend.kernel.workdir import (
    bundle_run_key,
    project_dir,
    resolve_workdir_file,
)
from pypsa_app.backend.utils.validation import InvalidPathError

if TYPE_CHECKING:
    from pypsa_app.backend.models import Project

logger = logging.getLogger(__name__)

_TIMEOUT = 5.0
_GITHUB_HOSTS = frozenset({"github.com", "www.github.com"})


# ponytail: GitHub raw only, shallow-clone fallback if non-GitHub workflows appear
def fetch_config_snapshot(
    workflow_url: str, configfile: str | None, ref: str | None
) -> str | None:
    """Fetch the run's config file from GitHub raw, or None on any failure.

    Non-GitHub hosts and missing configfiles return None without a request.
    """
    if not configfile:
        return None

    parsed = urlparse(workflow_url)
    if parsed.hostname not in _GITHUB_HOSTS:
        return None

    try:
        owner, repo = parsed.path.strip("/").split("/")[:2]
    except ValueError:
        return None
    repo = repo.removesuffix(".git")

    raw_url = (
        f"https://raw.githubusercontent.com/{owner}/{repo}/{ref or 'HEAD'}/{configfile}"
    )
    try:
        response = httpx.get(raw_url, timeout=_TIMEOUT, follow_redirects=True)
        response.raise_for_status()
    except httpx.HTTPError:
        logger.warning("Config snapshot fetch failed for %s", raw_url, exc_info=True)
        return None
    return response.text


def run_config_snapshot(
    project: Project,
    workflow_url: str,
    configfile: str | None,
    ref: str | None,
) -> str | None:
    """Snapshot the config the run launches with, preferring the local tree.

    A bundle run's configfile lives in the project's app dir (a study's
    submission folder), which the workdir keeps out of sight: it is read from
    there. Otherwise, if the configfile exists in the project's checkout, that
    is the tree that actually runs, so snapshot it; else fall back to the
    remote fetch. Any failure returns None and never breaks run creation.
    """
    if configfile and bundle_run_key(configfile) is not None:
        try:
            return (project_dir(project) / configfile).read_text()
        except OSError:
            logger.warning(
                "Config snapshot: the submission's %s is unreadable", configfile
            )
            return None
    if configfile:
        try:
            local = resolve_workdir_file(project, configfile)
            return local.read_text()
        except (InvalidPathError, OSError):
            pass
    return fetch_config_snapshot(workflow_url, configfile, ref)

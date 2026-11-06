"""`.nvmrc` and the Dockerfile's node base image pin the same major."""

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_nvmrc_matches_dockerfile_node_major():
    nvmrc = (REPO_ROOT / ".nvmrc").read_text().strip()
    match = re.search(
        r"^FROM node:(\d+)-slim@sha256:",
        (REPO_ROOT / "Dockerfile").read_text(),
        re.MULTILINE,
    )
    assert match, (
        "Dockerfile has no digest-pinned `FROM node:<major>-slim@sha256:` line"
    )
    assert nvmrc == match.group(1), (
        f".nvmrc pins node {nvmrc} but Dockerfile pins node {match.group(1)}; "
        "change both files together"
    )

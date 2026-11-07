"""`.python-version` and the Dockerfile's python base images pin the same minor."""

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_python_version_matches_dockerfile_python_tags():
    pin = (REPO_ROOT / ".python-version").read_text().strip()
    pin = ".".join(pin.split(".")[:2])
    tags = re.findall(
        r"^FROM python:(\d+\.\d+)-slim@sha256:",
        (REPO_ROOT / "Dockerfile").read_text(),
        re.MULTILINE,
    )
    assert tags, (
        "Dockerfile has no digest-pinned `FROM python:<major.minor>-slim@sha256:` line"
    )
    for tag in tags:
        assert tag == pin, (
            f".python-version pins python {pin} but Dockerfile pins python {tag}; "
            "change both files together"
        )

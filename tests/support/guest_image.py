"""The guest image the `kvm` suite boots; stdlib only, read by the root conftest."""

import os
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]


def default_guest_image() -> str:
    """`GUEST_TEST_IMAGE`, or the tarball `make guest-image` produces."""
    return os.environ.get("GUEST_TEST_IMAGE") or str(
        _REPO_ROOT / "data-exec" / "guest-image" / "guest.tar"
    )


def is_path_like(image: str) -> bool:
    """True for a filesystem path (a tarball); false for a registry reference.

    A reference like ``ghcr.io/example/guest:latest`` never exists as a
    local file and needs none, unlike the tarball path `make guest-image`
    produces.
    """
    return image.endswith(".tar") or Path(image).is_absolute()

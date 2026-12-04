"""Shared guest-stat xattr planting, skipping where Darwin has no `os.setxattr`."""

from __future__ import annotations

import errno
import os
import struct
from typing import TYPE_CHECKING

import pytest

from runner.plugin.pypsa_app_snapshot.guest_stat import GUEST_STAT_XATTR

if TYPE_CHECKING:
    from pathlib import Path


def plant_guest_stat(path: Path, *, uid: int, gid: int, mode: int) -> None:
    """Write a real guest-stat xattr onto `path`, skipping where unsupported.

    Skips outright on a platform with no `os.setxattr` (Darwin), and on a
    Linux filesystem that refuses xattrs (`OSError(ENOTSUP)`).
    """
    plant_raw_guest_stat(path, struct.pack("<5I", 1, uid, gid, mode, 0))


def plant_raw_guest_stat(path: Path, raw: bytes) -> None:
    """Write ``raw`` as the guest-stat xattr on `path`, skipping where unsupported."""
    if not hasattr(os, "setxattr"):
        pytest.skip("platform has no os.setxattr (non-Linux)")
    try:
        os.setxattr(path, GUEST_STAT_XATTR, raw, follow_symlinks=False)
    except OSError as exc:
        if exc.errno == errno.ENOTSUP:
            pytest.skip("filesystem does not support xattrs")
        raise

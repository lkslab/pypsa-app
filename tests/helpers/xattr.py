"""Shared guest-stat xattr planting for tests exercising pseudo-symlinks.

The microVM file layer records a guest-created symlink (or any other guest
stat override) as a regular file carrying `user.msb.override_stat`
(`pypsa_app.backend.workdir.guest_stat`). Planting one for real needs a real
xattr, which Darwin (the dev host) has no `os.setxattr` for at all, so both
`tests/test_guest_stat.py` and `tests/test_workdir_tree.py` skip the
same way through this one helper instead of each carrying its own copy.
"""

from __future__ import annotations

import errno
import os
import struct
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.workdir.guest_stat import GUEST_STAT_XATTR

if TYPE_CHECKING:
    from pathlib import Path


def plant_guest_stat(path: Path, *, uid: int, gid: int, mode: int) -> None:
    """Write a real guest-stat xattr onto `path`, skipping where unsupported.

    Skips outright on a platform with no `os.setxattr` (Darwin), and on a
    Linux filesystem that refuses xattrs (`OSError(ENOTSUP)`).
    """
    plant_raw_guest_stat(path, struct.pack("<5I", 1, uid, gid, mode, 0))


def plant_raw_guest_stat(path: Path, raw: bytes) -> None:
    """Write ``raw`` as the guest-stat xattr on `path`, skipping where unsupported.

    The payload is not checked, so a test can plant a shape the decoder refuses.
    """
    if not hasattr(os, "setxattr"):
        pytest.skip("platform has no os.setxattr (non-Linux)")
    try:
        os.setxattr(path, GUEST_STAT_XATTR, raw, follow_symlinks=False)
    except OSError as exc:
        if exc.errno == errno.ENOTSUP:
            pytest.skip("filesystem does not support xattrs")
        raise

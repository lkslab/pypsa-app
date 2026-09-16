"""Decode guest-written pseudo-symlinks left behind by a run microVM.

The microVM file layer records a guest-created symlink as a regular file
carrying an xattr (`user.msb.override_stat`) instead of a real symlink, with
the link target as the file's text. `project_workdir` follows these the same
way it follows a real symlink; this module owns only the decoding.
"""

from __future__ import annotations

import os
import stat
import struct
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

GUEST_STAT_XATTR = "user.msb.override_stat"

_STRUCT = struct.Struct("<5I")
_VERSION = 1
_MAX_TARGET_BYTES = 4096


@dataclass(frozen=True)
class GuestStat:
    """The guest-reported ownership and mode for one path."""

    uid: int
    gid: int
    mode: int


def _decode_guest_stat(raw: bytes) -> GuestStat | None:
    """Decode a raw xattr payload. `None` for any shape this version doesn't know.

    Factored out of `read_guest_stat` as its own seam: this is pure bytes-in,
    dataclass-out, so it can be tested without a real xattr (and so on Darwin,
    which has no `os.getxattr` at all).
    """
    if len(raw) != _STRUCT.size:
        return None
    version, uid, gid, mode, _reserved = _STRUCT.unpack(raw)
    if version != _VERSION:
        return None
    return GuestStat(uid=uid, gid=gid, mode=mode)


def read_guest_stat(path: Path) -> GuestStat | None:
    """The guest-reported stat recorded on `path`, or `None` when it carries none.

    `os.getxattr` exists only on Linux (production; the microVM host); the
    Darwin dev host has no such attribute on `os` at all, so this returns
    `None` unconditionally off Linux rather than raising `AttributeError`.
    Any other failure to read it (no such xattr, unsupported filesystem) also
    returns `None` rather than raising.
    """
    if sys.platform != "linux":
        return None
    try:
        raw = os.getxattr(path, GUEST_STAT_XATTR, follow_symlinks=False)
    except OSError:
        return None
    return _decode_guest_stat(raw)


def guest_symlink_target(path: Path) -> str | None:
    """The pseudo-symlink target text recorded at `path`, or `None` when it
    isn't one: not a regular file (a real symlink is a real symlink, and a
    missing path has no guest stat), or a guest stat whose mode isn't a link.
    """
    try:
        leaf_stat = path.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(leaf_stat.st_mode):
        return None
    guest_stat = read_guest_stat(path)
    if guest_stat is None or not stat.S_ISLNK(guest_stat.mode):
        return None
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    return raw[:_MAX_TARGET_BYTES].decode("utf-8", errors="replace").strip()

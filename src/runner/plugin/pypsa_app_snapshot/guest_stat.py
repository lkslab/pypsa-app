"""Decode guest-written pseudo-symlinks, regular files carrying the
`user.msb.override_stat` xattr."""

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
# A pseudo-symlink is a file holding its target, so it is never larger than this.
MAX_TARGET_BYTES = 4096


@dataclass(frozen=True)
class GuestStat:
    """The guest-supplied ownership and mode for one path."""

    uid: int
    gid: int
    mode: int


def _decode_guest_stat(raw: bytes) -> GuestStat | None:
    """Decode a raw xattr payload, `None` for any shape this version doesn't know."""
    if len(raw) != _STRUCT.size:
        return None
    version, uid, gid, mode, _reserved = _STRUCT.unpack(raw)
    if version != _VERSION:
        return None
    return GuestStat(uid=uid, gid=gid, mode=mode)


def read_guest_stat(path: Path) -> GuestStat | None:
    """The guest-supplied stat recorded on `path`, `None` when it carries none or off
    Linux."""
    if sys.platform != "linux":
        return None
    try:
        raw = os.getxattr(path, GUEST_STAT_XATTR, follow_symlinks=False)
    except OSError:
        return None
    return _decode_guest_stat(raw)


def _decode_symlink_target(raw: bytes) -> str | None:
    """Decode a pseudo-symlink's file content to its target, `None` for text with a
    NUL."""
    text = raw[:MAX_TARGET_BYTES].decode("utf-8", errors="replace").strip()
    return None if "\x00" in text else text


def guest_symlink_target(path: Path) -> str | None:
    """The pseudo-symlink target recorded at `path`, `None` when it is not one or cannot
    decode."""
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
    return _decode_symlink_target(raw)

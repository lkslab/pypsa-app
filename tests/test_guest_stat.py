"""Decoding of guest-written pseudo-symlinks (`user.msb.override_stat`).

Every test plants a real xattr, which Darwin (the dev host) has no
`os.setxattr` for at all. They skip cleanly there and on any Linux filesystem
that rejects the xattr (`OSError(ENOTSUP)`), and only really run in CI.
"""

from __future__ import annotations

import struct
from typing import TYPE_CHECKING

from pypsa_app.backend.workdir.guest_stat import (
    GuestStat,
    guest_symlink_target,
    read_guest_stat,
)
from tests.helpers.xattr import plant_guest_stat as _plant_guest_stat
from tests.helpers.xattr import plant_raw_guest_stat

if TYPE_CHECKING:
    from pathlib import Path

# The recorded guest value from the task spec, version=1, uid=1000, gid=1000,
# mode=0o120777 (S_IFLNK | 0o777), reserved=0.
_RECORDED_SYMLINK_VALUE = bytes.fromhex("01000000e8030000e8030000ffa1000000000000")


# --- the byte shapes read_guest_stat accepts and refuses ---------------------


def test_read_guest_stat_decodes_the_recorded_symlink_value(tmp_path: Path) -> None:
    path = tmp_path / "pseudo-link"
    path.write_text("../elsewhere")
    plant_raw_guest_stat(path, _RECORDED_SYMLINK_VALUE)

    assert read_guest_stat(path) == GuestStat(uid=1000, gid=1000, mode=0o120777)


def test_read_guest_stat_rejects_a_future_version(tmp_path: Path) -> None:
    path = tmp_path / "pseudo-link"
    path.write_text("../elsewhere")
    plant_raw_guest_stat(path, struct.pack("<5I", 2, 1000, 1000, 0o120777, 0))

    assert read_guest_stat(path) is None


def test_read_guest_stat_rejects_the_wrong_length(tmp_path: Path) -> None:
    path = tmp_path / "pseudo-link"
    path.write_text("../elsewhere")
    plant_raw_guest_stat(path, struct.pack("<3I", 1, 1000, 1000))

    assert read_guest_stat(path) is None


def test_guest_symlink_target_rejects_an_embedded_nul_byte(tmp_path: Path) -> None:
    """`Path(...).resolve()` raises `ValueError: embedded null character` on
    a string carrying a NUL, so a guest-controlled target text must never
    reach path resolution with one still inside it.
    """
    path = tmp_path / "pseudo-link"
    path.write_bytes(b"foo\x00bar")
    _plant_guest_stat(path, uid=1000, gid=1000, mode=0o120777)

    assert guest_symlink_target(path) is None


def test_guest_symlink_target_strips_and_decodes_plain_text(tmp_path: Path) -> None:
    path = tmp_path / "pseudo-link"
    path.write_bytes(b"results/net.nc\n")
    _plant_guest_stat(path, uid=1000, gid=1000, mode=0o120777)

    assert guest_symlink_target(path) == "results/net.nc"


# --- read_guest_stat, needs a real xattr ------------------------------------


def test_read_guest_stat_decodes_a_planted_symlink_value(tmp_path: Path) -> None:
    path = tmp_path / "pseudo-link"
    path.write_text("../elsewhere")
    _plant_guest_stat(path, uid=1000, gid=1000, mode=0o120777)

    assert read_guest_stat(path) == GuestStat(uid=1000, gid=1000, mode=0o120777)


def test_read_guest_stat_is_none_without_an_xattr(tmp_path: Path) -> None:
    path = tmp_path / "plain-file"
    path.write_text("just a file")

    assert read_guest_stat(path) is None


def test_read_guest_stat_is_none_for_a_missing_path(tmp_path: Path) -> None:
    assert read_guest_stat(tmp_path / "nope") is None


# --- guest_symlink_target ----------------------------------------------------


def test_guest_symlink_target_returns_the_text_for_a_symlink_mode_file(
    tmp_path: Path,
) -> None:
    path = tmp_path / "pseudo-link"
    path.write_text("results/net.nc\n")
    _plant_guest_stat(path, uid=1000, gid=1000, mode=0o120777)

    assert guest_symlink_target(path) == "results/net.nc"


def test_guest_symlink_target_is_none_for_a_regular_mode_xattr(
    tmp_path: Path,
) -> None:
    path = tmp_path / "real-file"
    path.write_text("just data")
    _plant_guest_stat(path, uid=1000, gid=1000, mode=0o100644)

    assert guest_symlink_target(path) is None


def test_guest_symlink_target_is_none_for_a_real_symlink(tmp_path: Path) -> None:
    target = tmp_path / "target.txt"
    target.write_text("hi")
    link = tmp_path / "real-link"
    link.symlink_to(target)

    assert guest_symlink_target(link) is None


def test_guest_symlink_target_is_none_for_a_missing_path(tmp_path: Path) -> None:
    assert guest_symlink_target(tmp_path / "nope") is None


def test_guest_symlink_target_is_none_without_any_xattr(tmp_path: Path) -> None:
    path = tmp_path / "plain-file"
    path.write_text("just a file")

    assert guest_symlink_target(path) is None

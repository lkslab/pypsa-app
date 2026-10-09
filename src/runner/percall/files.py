"""Race-safe file opening for per-call execution and the tools around it."""

import os
import stat
from pathlib import Path
from typing import BinaryIO


class FileChangedError(OSError):
    """The file at a checked path changed identity before it could be opened."""


def open_verified(resolved: Path) -> BinaryIO:
    """Open an already-resolved path for reading, so a symlink swapped in
    after the path check is refused instead of followed.

    lstat first (a final-component swap that already happened shows up as a
    non-regular file), open with `O_NOFOLLOW` (a swap landing between the
    lstat and the open fails with ELOOP), then confirm via fstat that the
    opened file is the very inode the lstat saw, which also catches an
    intermediate directory swapped for a symlink in that same window. An
    intermediate-directory swap that fully lands before the lstat is out of
    this helper's reach.
    """
    st = resolved.lstat()
    if not stat.S_ISREG(st.st_mode):
        msg = "not a regular file"
        raise FileChangedError(msg)
    fd = os.open(resolved, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        opened = os.fstat(fd)
    except BaseException:
        os.close(fd)
        raise
    if (opened.st_dev, opened.st_ino) != (st.st_dev, st.st_ino):
        os.close(fd)
        msg = "the file changed while being opened"
        raise FileChangedError(msg)
    return os.fdopen(fd, "rb")

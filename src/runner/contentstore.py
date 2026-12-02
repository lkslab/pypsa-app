"""Content-addressed file store: objects keyed by the SHA-256 of their bytes."""

from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import os
import re
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO, Protocol, Self

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import TracebackType

DIGEST_PATTERN = r"[0-9a-f]{64}"
_DIGEST = re.compile(DIGEST_PATTERN)
_CHUNK = 1 << 20


def stream_digest(
    handle: BinaryIO, sink: Callable[[bytes], object] | None = None
) -> str:
    """SHA-256 hex digest of `handle`, read in chunks, each one also fed to `sink`."""
    h = hashlib.sha256()
    while chunk := handle.read(_CHUNK):
        h.update(chunk)
        if sink is not None:
            sink(chunk)
    return h.hexdigest()


def is_digest(text: str) -> bool:
    """Whether `text` is a lowercase hex SHA-256."""
    return _DIGEST.fullmatch(text) is not None


def _check(digest: str) -> None:
    if not is_digest(digest):
        msg = f"not a sha256 digest: {digest!r}"
        raise ValueError(msg)


class Fill:
    """An in-flight fetch of one object: holds the `.partial` lock until closed."""

    def __init__(self, marker: Path, fd: int) -> None:
        self._marker = marker
        self._fd: int | None = fd

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        """Remove the marker and release the lock. Safe to call twice."""
        if self._fd is None:
            return
        fd, self._fd = self._fd, None
        # Unlink before unlocking so a waiter never locks an orphaned inode
        # that a later begin() would not see.
        with contextlib.suppress(FileNotFoundError):
            self._marker.unlink()
        os.close(fd)


class Busy:
    """The answer of a non-waiting `begin` when another holder has the claim."""


BUSY = Busy()


class Store(Protocol):
    """Files held by content hash."""

    def has(self, digest: str) -> bool: ...

    @property
    def shared(self) -> bool:
        """Whether a shared tier sits behind the local one, so a claim can pull."""
        ...

    def holds(self, digest: str) -> bool:
        """Whether the local tier holds the object, so a link to it can be made now."""
        ...

    def put(self, src: Path, *, move: bool = False, expect: str | None = None) -> str:
        """Store `src` and return its digest. `move` drops the source.

        With `expect`, a file that hashes to another digest is not stored, and the
        digest it did hash to is returned.
        """
        ...

    def open(self, digest: str) -> BinaryIO: ...

    def local_path(self, digest: str) -> Path: ...

    def tmp_dir(self) -> Path:
        """Scratch dir on the objects' filesystem, so `os.replace` stays atomic."""
        ...

    def size(self, digest: str) -> int | None: ...

    def begin(self, digest: str, *, wait: bool = True) -> Fill | Busy | None:
        """Claim the fetch of `digest`, waiting out another holder.

        None when the object exists once the claim is free. With `wait=False`, `BUSY`
        instead of blocking on another holder.
        """
        ...


class DirectoryStore:
    """`Store` under `<root>/objects/<aa>/<sha256>`, objects immutable (0444)."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def tmp_dir(self) -> Path:
        """Scratch dir on the objects' filesystem, so `os.replace` stays atomic."""
        return self.root / "tmp"

    def local_path(self, digest: str) -> Path:
        _check(digest)
        return self.root / "objects" / digest[:2] / digest

    def has(self, digest: str) -> bool:
        return self.local_path(digest).is_file()

    @property
    def shared(self) -> bool:
        return False

    def holds(self, digest: str) -> bool:
        return self.has(digest)

    def size(self, digest: str) -> int | None:
        try:
            return self.local_path(digest).stat().st_size
        except FileNotFoundError:
            return None

    def open(self, digest: str) -> BinaryIO:
        return self.local_path(digest).open("rb")

    def _put_move(self, src: Path, expect: str | None) -> str | None:
        """Rename `src` into place; None when it must be copied (EXDEV)."""
        with src.open("rb") as f:
            digest = stream_digest(f)
            os.fsync(f.fileno())
        if expect is not None and digest != expect:
            return digest
        final = self.local_path(digest)
        if final.is_file():
            src.unlink()
            return digest
        final.parent.mkdir(parents=True, exist_ok=True)
        src.chmod(0o444)
        try:
            src.replace(final)
        except OSError as e:
            if e.errno != errno.EXDEV:
                raise
            return None
        return digest

    def put(self, src: Path, *, move: bool = False, expect: str | None = None) -> str:
        if move and (digest := self._put_move(src, expect)) is not None:
            return digest
        objects = self.root / "objects"
        objects.mkdir(parents=True, exist_ok=True)
        # The shard dir is only known once the hash is, so stream into a temp
        # name under objects/ (same filesystem) and replace into place.
        fd, tmp_name = tempfile.mkstemp(dir=objects, prefix=".put-", suffix=".tmp")
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as out, src.open("rb") as f:
                digest = stream_digest(f, out.write)
                out.flush()
                os.fsync(out.fileno())
            final = self.local_path(digest)
            if expect is not None and digest != expect:
                tmp.unlink()
                return digest
            if final.is_file():
                tmp.unlink()
            else:
                final.parent.mkdir(parents=True, exist_ok=True)
                tmp.chmod(0o444)
                tmp.replace(final)
        except BaseException:
            with contextlib.suppress(FileNotFoundError):
                tmp.unlink()
            raise
        if move:
            src.unlink()
        return digest

    def begin(self, digest: str, *, wait: bool = True) -> Fill | Busy | None:
        final = self.local_path(digest)
        marker = final.parent / f"{digest}.partial"
        marker.parent.mkdir(parents=True, exist_ok=True)
        while True:
            if final.is_file():
                return None
            fd = os.open(marker, os.O_RDWR | os.O_CREAT, 0o644)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
            except BlockingIOError:
                os.close(fd)
                return BUSY
            # The holder unlinks the marker on close, so a marker
            # no longer at the path is an orphan to retry.
            try:
                same = os.path.samestat(os.fstat(fd), marker.stat())
            except FileNotFoundError:
                same = False
            if not same:
                os.close(fd)
                continue
            if final.is_file():
                with contextlib.suppress(FileNotFoundError):
                    marker.unlink()
                os.close(fd)
                return None
            return Fill(marker, fd)

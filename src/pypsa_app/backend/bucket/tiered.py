"""The content store over a local directory with the shared bucket behind it."""

from __future__ import annotations

import contextlib
import logging
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

from runner.contentstore import Busy, DirectoryStore, Fill

if TYPE_CHECKING:
    from pypsa_app.backend.bucket.client import Bucket

logger = logging.getLogger(__name__)


class TieredStore:
    """`Store` reading through to the bucket and writing only to the local tier."""

    def __init__(self, local: DirectoryStore, bucket: Bucket) -> None:
        self.local = local
        self.bucket = bucket

    @property
    def shared(self) -> bool:
        return True

    def has(self, digest: str) -> bool:
        return self.local.has(digest) or self.bucket.head_blob(digest) is not None

    def holds(self, digest: str) -> bool:
        return self.local.has(digest)

    def size(self, digest: str) -> int | None:
        size = self.local.size(digest)
        return size if size is not None else self.bucket.head_blob(digest)

    def put(self, src: Path, *, move: bool = False, expect: str | None = None) -> str:
        return self.local.put(src, move=move, expect=expect)

    def tmp_dir(self) -> Path:
        return self.local.tmp_dir()

    def begin(self, digest: str, *, wait: bool = True) -> Fill | Busy | None:
        """Claim `digest` locally, pulling it from the bucket under the claim.

        None when it is local or was pulled. The `Fill` otherwise, for the mirror.
        """
        got = self.local.begin(digest, wait=wait)
        if not isinstance(got, Fill):
            return got
        try:
            if self.bucket.head_blob(digest) is None or not self._pull(digest):
                return got
        except BaseException:
            got.close()
            raise
        got.close()
        return None

    def _pull(self, digest: str) -> bool:
        scratch = self.local.tmp_dir()
        scratch.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=scratch, delete=False) as handle:
            dest = Path(handle.name)
        try:
            try:
                self.bucket.download(digest, dest)
            except FileNotFoundError:
                logger.warning(
                    "Bucket object %s is missing or has a missing part, ignoring it",
                    digest,
                )
                return False
            got = self.local.put(dest, move=True, expect=digest)
        finally:
            with contextlib.suppress(FileNotFoundError):
                dest.unlink()
        if got != digest:
            logger.warning("Bucket object %s hashes to %s, ignoring it", digest, got)
            return False
        return True

    def _materialize(self, digest: str) -> None:
        if self.local.has(digest):
            return
        got = self.begin(digest)
        if isinstance(got, Fill):
            got.close()

    def local_path(self, digest: str) -> Path:
        self._materialize(digest)
        return self.local.local_path(digest)

    def open(self, digest: str) -> BinaryIO:
        self._materialize(digest)
        return self.local.open(digest)

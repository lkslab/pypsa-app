"""What the mirror's `index` lists and what `fetch` takes and answers."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

__all__ = ["FetchOutcome", "FetchRequest", "MirrorEntry"]


class MirrorEntry(BaseModel):
    """One path of a backend's mirror, as `index` sees it."""

    path: str
    kind: Literal["file", "dir", "symlink"]
    size: int | None
    mtime: float
    hash: str | None
    link_target: str | None


class FetchRequest(BaseModel):
    """A path to bring to the hub, with its known hash and size."""

    path: str
    hash: str | None
    size: int


class FetchOutcome(BaseModel):
    """What `fetch` made of one request.

    A `digest` of `None` means the path is gone from the mirror. A mismatch is
    `digest != expected` while both are set.
    """

    path: str
    digest: str | None
    expected: str | None
    stored: bool = True

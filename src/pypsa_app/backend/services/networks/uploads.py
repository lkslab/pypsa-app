"""Temp paths for an incoming network file before it is imported."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from pathlib import Path


def make_temp_path(user_id: uuid.UUID | str, suffix: str) -> Path:
    """Allocate a user-scoped temp path for an incoming network file.

    Keeps ``suffix`` so that pypsa, which dispatches on the file name, reads the
    temp copy with the same reader it would have used on the original.
    """
    user_dir = settings.networks_path / str(user_id)
    user_dir.mkdir(parents=True, exist_ok=True)
    return user_dir / f"_upload_{uuid.uuid4().hex}{suffix.lower()}"

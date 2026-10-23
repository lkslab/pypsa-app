"""Every dataset test runs against a store under its own data dir."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.helpers.settings import settings_override

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def _store_in_tmp(tmp_path: Path, _restore_installed_settings: None) -> None:
    settings_override(data_dir=str(tmp_path))

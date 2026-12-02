"""A workdir, a tier and the fake store API for the snapshot library tests."""

from __future__ import annotations

import urllib.request
from typing import TYPE_CHECKING

import pytest

from runner.plugin.pypsa_app_snapshot.client import HttpStore
from tests.support.fakes.storeapi import FakeStoreApi

if TYPE_CHECKING:
    from pathlib import Path

TOKEN = "run-token"
PROJECT = "11111111-1111-1111-1111-111111111111"


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> FakeStoreApi:
    """The fake store installed as the process-wide urllib opener, restored after."""
    fake = FakeStoreApi(token=TOKEN, part_size=8)
    monkeypatch.setattr(urllib.request, "_opener", None)
    urllib.request.install_opener(urllib.request.build_opener(fake))
    return fake


@pytest.fixture
def store(api: FakeStoreApi) -> HttpStore:
    return HttpStore(api.host, TOKEN, PROJECT)


@pytest.fixture
def tier(tmp_path: Path) -> Path:
    return tmp_path / "tier"


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    path = tmp_path / "work"
    path.mkdir()
    return path

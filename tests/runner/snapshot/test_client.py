"""What the HTTP store accepts from the server."""

from __future__ import annotations

import hashlib
import urllib.request
from typing import TYPE_CHECKING

import pytest

from runner.plugin.pypsa_app_snapshot import Producer, StoreError, publish

if TYPE_CHECKING:
    from pathlib import Path

    from runner.plugin.pypsa_app_snapshot import HttpStore
    from tests.support.fakes.storeapi import FakeStoreApi

GOOD = hashlib.sha256(b"x").hexdigest()


def _publish_one(workdir: Path, tier: Path, store: HttpStore) -> None:
    (workdir / "a.txt").write_bytes(b"x")
    publish(workdir, tier, store, base=None, producer=Producer("write"))


@pytest.mark.parametrize(
    ("path", "digest"),
    [
        ("../escape", GOOD),
        ("/abs", GOOD),
        ("a//b", GOOD),
        ("a/./b", GOOD),
        ("a.txt", "ABC"),
        ("a.txt", GOOD.upper()),
    ],
)
def test_unsafe_rows_are_refused(
    workdir: Path,
    tier: Path,
    store: HttpStore,
    api: FakeStoreApi,
    path: str,
    digest: str,
) -> None:
    _publish_one(workdir, tier, store)
    api.snapshots[store.project_id][-1]["files"][0].update(path=path, hash=digest)
    with pytest.raises(StoreError):
        store.snapshot(None)


def test_the_mode_is_masked_to_permission_bits(
    workdir: Path, tier: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    _publish_one(workdir, tier, store)
    api.snapshots[store.project_id][-1]["files"][0]["mode"] = 0o104755
    snap = store.snapshot(None)
    assert snap is not None
    assert snap.files[0].mode == 0o755


def test_a_timeout_while_fetching_is_a_store_error(
    store: HttpStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_a: object, **_k: object) -> None:
        raise TimeoutError

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    with pytest.raises(StoreError):
        store.fetch(GOOD, tmp_path / "out")

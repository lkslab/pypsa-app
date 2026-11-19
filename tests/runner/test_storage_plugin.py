"""The `pypsa-app` Snakemake storage plugin against the harness Snakemake's cache uses."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import importlib.util
import logging
import os
import stat
import sys
import time
import types
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from snakemake_interface_common.exceptions import WorkflowError

if importlib.util.find_spec("snakemake") is None:
    # The interface package fetches Snakemake's logger at import, and the app's
    # environment has no Snakemake.
    _smk = types.ModuleType("snakemake")
    _smk_logging = types.ModuleType("snakemake.logging")
    _smk_logging.logger = logging.getLogger("snakemake")  # type: ignore[attr-defined]
    _smk.logging = _smk_logging  # type: ignore[attr-defined]
    sys.modules.setdefault("snakemake", _smk)
    sys.modules.setdefault("snakemake.logging", _smk_logging)

from runner.plugin.snakemake_storage_plugin_pypsa_app import (
    StorageProvider,
    StorageProviderSettings,
)

if TYPE_CHECKING:
    from collections.abc import Callable

KEY = "a" * 64
OTHER_KEY = "b" * 64


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _blob(root: Path, data: bytes) -> Path:
    digest = _digest(data)
    return root / "objects" / digest[:2] / digest


def _provider(root: Path, prefix: Path) -> StorageProvider:
    return StorageProvider(
        local_prefix=prefix,
        logger=logging.getLogger("test"),
        settings=StorageProviderSettings(root=str(root)),
    )


def _object(provider: StorageProvider, name: str, local: Path):
    obj = provider.object(f"pypsa-app:///{name}")
    obj.set_local_path(local)
    return obj


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "tier"


@pytest.fixture
def provider(root: Path, tmp_path: Path) -> StorageProvider:
    return _provider(root, tmp_path / "prefix")


@pytest.fixture
def run() -> Callable:
    return lambda coro: asyncio.run(coro)


def _store(provider, name, local, run):
    run(_object(provider, name, local).managed_store())


def _write_pointer(root: Path, rel: str, data: bytes) -> None:
    pointer = root / "index" / rel
    pointer.parent.mkdir(parents=True, exist_ok=True)
    pointer.write_text(f"{_digest(data)} {len(data)}\n")
    blob = _blob(root, data)
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(data)
    blob.chmod(0o444)


def test_file_store_layout(provider, root, tmp_path, run) -> None:
    out = tmp_path / "wd" / "out.nc"
    out.parent.mkdir()
    out.write_bytes(b"payload")
    old = time.time() - 1000
    os.utime(out, (old, old))

    _store(provider, f"{KEY}.nc", out, run)

    blob = _blob(root, b"payload")
    assert stat.S_IMODE(blob.stat().st_mode) == 0o444
    assert (root / "index" / f"{KEY}.nc").read_text() == f"{_digest(b'payload')} 7\n"
    assert out.is_symlink()
    assert out.readlink() == blob
    assert out.read_bytes() == b"payload"
    assert time.time() - out.lstat().st_mtime < 60
    assert not list((root / "tmp").iterdir())


def test_retrieve_symlinks_and_stamps(provider, root, tmp_path, run) -> None:
    out = tmp_path / "wd" / "out.nc"
    out.parent.mkdir()
    out.write_bytes(b"payload")
    _store(provider, f"{KEY}.nc", out, run)

    second = tmp_path / "wd2" / "out.nc"
    second.parent.mkdir()
    second.write_text("stale")
    obj = _object(provider, f"{KEY}.nc", second)
    assert run(obj.managed_exists())
    run(obj.managed_retrieve())

    assert second.is_symlink()
    assert second.readlink() == _blob(root, b"payload")
    assert time.time() - second.lstat().st_mtime < 60
    assert obj.size() == 7
    assert obj.mtime() == (root / "index" / f"{KEY}.nc").stat().st_mtime


def test_directory_store_and_retrieve(provider, root, tmp_path, run) -> None:
    out = tmp_path / "wd" / "outdir"
    (out / "sub").mkdir(parents=True)
    (out / "a.txt").write_bytes(b"aa")
    (out / "sub" / "b.txt").write_bytes(b"bbb")
    (out / ".snakemake_timestamp").write_text("")

    _store(provider, KEY, out, run)

    assert not out.is_symlink()
    assert (out / ".snakemake_timestamp").is_file()
    assert not (out / ".snakemake_timestamp").is_symlink()
    assert (out / "a.txt").is_symlink()
    assert (out / "sub" / "b.txt").read_bytes() == b"bbb"
    tree = root / "index" / KEY
    assert (tree / "a.txt").read_text() == f"{_digest(b'aa')} 2\n"
    assert not (tree / ".snakemake_timestamp").exists()

    dest = tmp_path / "wd2" / "outdir"
    obj = _object(provider, KEY, dest)
    assert run(obj.managed_exists())
    assert obj.size() == 5
    run(obj.managed_retrieve())
    assert dest.is_dir()
    assert not dest.is_symlink()
    assert (dest / "a.txt").is_symlink()
    assert (dest / "sub" / "b.txt").read_bytes() == b"bbb"


def test_second_store_reuses_blob_and_refreshes_ctime(
    provider, root, tmp_path, run
) -> None:
    first = tmp_path / "one.nc"
    first.write_bytes(b"same")
    _store(provider, f"{KEY}.nc", first, run)
    blob = _blob(root, b"same")
    # A mode only the re-chmod resets, so the refresh shows without waiting out
    # the clock's resolution.
    blob.chmod(0o600)
    before = blob.stat().st_ctime_ns

    second = tmp_path / "two.nc"
    second.write_bytes(b"same")
    _store(provider, f"{OTHER_KEY}.nc", second, run)

    assert stat.S_IMODE(blob.stat().st_mode) == 0o444
    assert blob.stat().st_ctime_ns >= before
    assert second.readlink() == blob
    assert len(list((root / "objects").glob("*/*"))) == 1


def test_578_file_pointer_is_a_hit(provider, root, tmp_path, run) -> None:
    _write_pointer(root, f"{KEY}.nc", b"old")
    dest = tmp_path / "wd" / "out.nc"
    obj = _object(provider, f"{KEY}.nc", dest)
    assert run(obj.managed_exists())
    run(obj.managed_retrieve())
    assert dest.read_bytes() == b"old"
    assert dest.is_symlink()


def test_578_tree_is_a_hit(provider, root, tmp_path, run) -> None:
    _write_pointer(root, f"{KEY}/a.txt", b"aa")
    _write_pointer(root, f"{KEY}/sub/b.txt", b"bb")
    old = root / "output-cache" / KEY
    (old / "sub").mkdir(parents=True)
    (old / "a.txt").write_bytes(b"aa")
    (old / "sub" / "b.txt").write_bytes(b"bb")
    (old / ".snakemake_timestamp").write_text("")

    dest = tmp_path / "wd" / "d"
    obj = _object(provider, KEY, dest)
    assert run(obj.managed_exists())
    run(obj.managed_retrieve())
    assert (dest / "sub" / "b.txt").read_bytes() == b"bb"


def test_half_written_578_tree_is_a_miss(provider, root, tmp_path, run) -> None:
    _write_pointer(root, f"{KEY}/a.txt", b"aa")
    old = root / "output-cache" / KEY
    old.mkdir(parents=True)
    (old / "a.txt").write_bytes(b"aa")
    (old / "extra.txt").write_bytes(b"x")

    assert not run(_object(provider, KEY, tmp_path / "d").managed_exists())


def test_pointer_without_blob_is_a_miss(provider, root, tmp_path, run) -> None:
    _write_pointer(root, f"{KEY}.nc", b"gone")
    _blob(root, b"gone").unlink()
    _write_pointer(root, f"{OTHER_KEY}/a.txt", b"gone2")
    _blob(root, b"gone2").unlink()

    assert not run(_object(provider, f"{KEY}.nc", tmp_path / "o").managed_exists())
    assert not run(_object(provider, OTHER_KEY, tmp_path / "d").managed_exists())


def test_absent_entry_is_a_miss(provider, tmp_path, run) -> None:
    assert not run(_object(provider, f"{KEY}.nc", tmp_path / "o").managed_exists())


def test_copy_fallback_after_link_failure(provider, root, tmp_path, run, monkeypatch):
    calls: list[str] = []
    real_link = os.link

    def failing_link(src, dst, *args, **kwargs):
        calls.append(str(dst))
        if "/objects/" in str(dst) and Path(src).parent.name != "tmp":
            raise OSError(errno.EXDEV, "cross-device")
        return real_link(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "link", failing_link)
    for i, name in enumerate([f"{KEY}.nc", f"{OTHER_KEY}.nc"]):
        out = tmp_path / f"o{i}.nc"
        out.write_bytes(b"data%d" % i)
        _store(provider, name, out, run)
        blob = _blob(root, b"data%d" % i)
        assert stat.S_IMODE(blob.stat().st_mode) == 0o444
        assert blob.read_bytes() == b"data%d" % i
        assert out.readlink() == blob

    direct = [c for c in calls if "/objects/" in c]
    # First store: failed direct attempt plus the tmp link. Second: tmp link only.
    assert len(direct) == 3
    assert not list((root / "tmp").iterdir())


def test_query_validation() -> None:
    assert StorageProvider.is_valid_query(f"pypsa-app:///{KEY}.nc")
    # The cache location Snakemake infers the provider from.
    assert StorageProvider.is_valid_query("pypsa-app://")
    assert not StorageProvider.is_valid_query(f"pypsa-app:///a/{KEY}.nc")
    host = StorageProvider.is_valid_query(f"pypsa-app://hub/{KEY}.nc")
    assert not host
    assert "needs the shared tier" in (host.reason or "")
    assert not StorageProvider.is_valid_query(f"s3:///{KEY}.nc")


def test_multi_output_keys_are_independent(provider, root, tmp_path, run) -> None:
    for suffix, data in (("_a.ext", b"A"), ("_b.ext", b"B")):
        out = tmp_path / f"out{suffix}"
        out.write_bytes(data)
        _store(provider, f"{KEY}{suffix}", out, run)

    for suffix, data in (("_a.ext", b"A"), ("_b.ext", b"B")):
        dest = tmp_path / "wd" / f"out{suffix}"
        dest.parent.mkdir(exist_ok=True)
        obj = _object(provider, f"{KEY}{suffix}", dest)
        assert run(obj.managed_exists())
        run(obj.managed_retrieve())
        assert dest.read_bytes() == data


def test_remove_drops_pointer_and_keeps_blob(provider, root, tmp_path, run) -> None:
    out = tmp_path / "o.nc"
    out.write_bytes(b"keep")
    _store(provider, f"{KEY}.nc", out, run)
    obj = _object(provider, f"{KEY}.nc", out)
    run(obj.managed_remove())
    assert not (root / "index" / f"{KEY}.nc").exists()
    assert _blob(root, b"keep").exists()


def test_undecodable_pointer_propagates(provider, root, tmp_path, run) -> None:
    pointer = root / "index" / f"{KEY}.nc"
    pointer.parent.mkdir(parents=True, exist_ok=True)
    pointer.write_bytes(b"\xff\xfe")
    with pytest.raises(WorkflowError):
        run(_object(provider, f"{KEY}.nc", tmp_path / "o").managed_exists())

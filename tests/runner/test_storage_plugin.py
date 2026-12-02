"""The `pypsa-app` Snakemake storage plugin against the harness Snakemake's cache uses."""

from __future__ import annotations

import asyncio
import base64
import errno
import hashlib
import importlib.util
import logging
import os
import stat
import sys
import time
import types
import urllib.request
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
from runner.plugin.snakemake_storage_plugin_pypsa_app.remote import (
    USER_AGENT,
    Entry,
    Refused,
    StoreClient,
    Unreachable,
    base_url,
)
from tests.support.fakes.storeapi import FakeStoreApi

if TYPE_CHECKING:
    from collections.abc import Callable

KEY = "a" * 64
OTHER_KEY = "b" * 64


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _blob(root: Path, data: bytes) -> Path:
    digest = _digest(data)
    return root / "objects" / digest[:2] / digest


def _provider(root: Path, prefix: Path, token: str | None = None) -> StorageProvider:
    return StorageProvider(
        local_prefix=prefix,
        logger=logging.getLogger("test"),
        settings=StorageProviderSettings(root=str(root), token=token),
    )


def _object(provider: StorageProvider, name: str, local: Path, host: str = ""):
    obj = provider.object(f"pypsa-app://{host}/{name}")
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
    assert StorageProvider.is_valid_query(f"pypsa-app://hub/{KEY}.nc")
    assert StorageProvider.is_valid_query("pypsa-app://hub")
    assert StorageProvider.is_valid_query(f"pypsa-app://127.0.0.1:8000/{KEY}.nc")
    userinfo = StorageProvider.is_valid_query(f"pypsa-app://user:pw@hub/{KEY}.nc")
    assert not userinfo
    assert "userinfo" in (userinfo.reason or "")
    assert not StorageProvider.is_valid_query(f"s3:///{KEY}.nc")
    bad_port = StorageProvider.is_valid_query(f"pypsa-app://hub:abc/{KEY}.nc")
    assert not bad_port
    assert "port" in (bad_port.reason or "")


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


TOKEN = "run-token"


@pytest.fixture
def api(monkeypatch):
    """The fake store installed as the process-wide urllib opener, restored after."""
    fake = FakeStoreApi(token=TOKEN)
    monkeypatch.setattr(urllib.request, "_opener", None)  # restored by monkeypatch
    urllib.request.install_opener(urllib.request.build_opener(fake))
    return fake


@pytest.fixture
def remote(api, root, tmp_path) -> StorageProvider:
    return _provider(root, tmp_path / "prefix", token=TOKEN)


def _retrieve(provider, name, dest, run, host):
    dest.parent.mkdir(parents=True, exist_ok=True)
    obj = _object(provider, name, dest, host)
    if not run(obj.managed_exists()):
        return False
    run(obj.managed_retrieve())
    return True


def test_remote_file_hit_lands_in_local_tier(remote, api, root, tmp_path, run) -> None:
    api.add_file(f"{KEY}.nc", b"remote payload")
    dest = tmp_path / "wd" / "out.nc"

    assert _retrieve(remote, f"{KEY}.nc", dest, run, api.host)

    blob = _blob(root, b"remote payload")
    assert stat.S_IMODE(blob.stat().st_mode) == 0o444
    assert dest.is_symlink()
    assert dest.readlink() == blob
    assert dest.read_bytes() == b"remote payload"
    assert (root / "index" / f"{KEY}.nc").read_text() == (
        f"{_digest(b'remote payload')} 14\n"
    )
    assert not list((root / "tmp").iterdir())
    assert all(auth is None for _m, _p, auth in api.calls("GET", "/api/v1/store/obj"))
    assert all(auth is None for _m, _p, auth in api.calls("GET", "/s3/"))


def test_remote_tree_hit(remote, api, root, tmp_path, run) -> None:
    api.add_file(f"{KEY}", b"one", "a.txt")
    api.add_file(f"{KEY}", b"two", "sub/b.txt")
    dest = tmp_path / "wd" / "tree"

    assert _retrieve(remote, KEY, dest, run, api.host)

    assert (dest / "a.txt").read_bytes() == b"one"
    assert (dest / "sub" / "b.txt").read_bytes() == b"two"
    assert (dest / "sub" / "b.txt").is_symlink()
    assert (root / "index" / KEY / "sub" / "b.txt").is_file()


def test_remote_hash_mismatch_is_a_miss(remote, api, root, tmp_path, run) -> None:
    digest = api.add_file(f"{KEY}.nc", b"good")
    api.tamper[digest] = b"evil"
    dest = tmp_path / "wd" / "out.nc"

    assert not _retrieve(remote, f"{KEY}.nc", dest, run, api.host)

    assert not (root / "objects").exists() or not list((root / "objects").rglob("*.*"))
    assert not _blob(root, b"good").exists()
    assert not (root / "index" / f"{KEY}.nc").exists()
    assert not list((root / "tmp").iterdir())


def test_partial_remote_tree_is_a_miss(remote, api, root, tmp_path, run) -> None:
    api.add_file(KEY, b"one", "a.txt")
    digest = api.add_file(KEY, b"two", "b.txt")
    del api.blobs[digest]

    assert not _retrieve(remote, KEY, tmp_path / "wd" / "t", run, api.host)

    assert not (root / "index" / KEY).exists()
    assert not list((root / "tmp").iterdir())


def test_a_refused_lookup_is_a_miss(remote, api, tmp_path, run) -> None:
    api.fail = 422

    assert not _retrieve(remote, KEY, tmp_path / "wd" / "t", run, api.host)

    assert not remote.offline


def test_a_tree_with_an_unreadable_pointer_is_not_published(
    remote, api, root, tmp_path
) -> None:
    out = tmp_path / "tree"
    out.mkdir()
    (out / "a.txt").write_bytes(b"one")
    (out / "b.txt").write_bytes(b"two")
    obj = _object(remote, KEY, out, api.host)
    (root / "index" / KEY).mkdir(parents=True)
    (root / "index" / KEY / "a.txt").write_text(f"{_digest(b'one')} 3\n")
    (root / "index" / KEY / "b.txt").write_text("garbage\n")

    obj._publish()

    assert KEY not in api.pointers
    assert not api.calls("PUT", "/api/v1/store/pointers/")


def test_store_uploads_single_then_writes_pointer(remote, api, tmp_path, run) -> None:
    out = tmp_path / "out.nc"
    out.write_bytes(b"payload")

    _store_remote(remote, api, f"{KEY}.nc", out, run)

    assert api.blobs[_digest(b"payload")] == b"payload"
    assert api.pointers[f"{KEY}.nc"] == [
        {"path": "", "hash": _digest(b"payload"), "size": 7}
    ]
    assert out.is_symlink()
    order = [(m, p) for m, p, _a in api.requests]
    assert order.index(("PUT", f"/s3/{_digest(b'payload')}")) < order.index(
        ("PUT", f"/api/v1/store/pointers/{KEY}.nc")
    )


def _store_remote(provider, api, name, local, run):
    run(_object(provider, name, local, api.host).managed_store())


def test_every_request_names_the_plugin(remote, api, tmp_path, run) -> None:
    # Cloudflare answers the default Python-urllib agent with error 1010.
    out = tmp_path / "out.nc"
    out.write_bytes(b"payload")
    _store_remote(remote, api, f"{KEY}.nc", out, run)
    api.add_file(f"{KEY}.csv", b"remote payload")
    assert _retrieve(remote, f"{KEY}.csv", tmp_path / "wd" / "in.csv", run, api.host)

    assert {m for m, _p, _a in api.requests} >= {"GET", "POST", "PUT"}
    assert set(api.agents) == {USER_AGENT}


def test_store_put_sends_the_checksum_of_the_hash(remote, api, tmp_path, run) -> None:
    out = tmp_path / "out.nc"
    out.write_bytes(b"payload")

    _store_remote(remote, api, f"{KEY}.nc", out, run)

    expected = base64.b64encode(hashlib.sha256(b"payload").digest()).decode()
    assert api.checksums == [expected]


def test_put_of_bytes_not_matching_the_hash_is_refused_by_the_bucket(
    api, tmp_path
) -> None:
    source = tmp_path / "s"
    source.write_bytes(b"not the claimed bytes")
    client = StoreClient(api.host, TOKEN)

    with pytest.raises(Unreachable, match="status 400"):
        client.upload(_digest(b"claimed"), source.stat().st_size, source)

    assert _digest(b"claimed") not in api.blobs


@pytest.mark.parametrize("status", [400, 422, 507])
def test_a_refused_bucket_put_keeps_the_store_local(
    remote, api, root, tmp_path, run, caplog, status
) -> None:
    api.put_status = status
    caplog.set_level(logging.WARNING, logger="test")
    first = tmp_path / "a.nc"
    first.write_bytes(b"first")
    second = tmp_path / "b.nc"
    second.write_bytes(b"second")

    _store_remote(remote, api, f"{KEY}.nc", first, run)
    calls = len(api.requests)
    _store_remote(remote, api, f"{OTHER_KEY}.nc", second, run)

    assert remote.offline
    assert len(api.requests) == calls
    assert not api.pointers
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1
    assert "unreachable" in warnings[0]
    assert first.read_bytes() == b"first"
    assert second.read_bytes() == b"second"
    assert _blob(root, b"first").exists()


def test_a_cached_output_above_the_part_size_is_published_in_parts(
    remote, api, tmp_path, run
) -> None:
    api.part_size = 4
    data = b"0123456789"
    out = tmp_path / "out.nc"
    out.write_bytes(data)

    _store_remote(remote, api, f"{KEY}.nc", out, run)

    digest = _digest(data)
    assert not remote.offline
    assert api.chunks[digest][0] == len(data)
    assert len(api.chunks[digest][1]) == 3
    assert not api.calls("PUT", f"/s3/{digest}")
    assert len(api.calls("PUT", "/s3/")) == 3
    expected = [
        base64.b64encode(hashlib.sha256(data[i : i + 4]).digest()).decode()
        for i in (0, 4, 8)
    ]
    assert api.checksums == expected
    assert api.pointers[f"{KEY}.nc"] == [{"path": "", "hash": digest, "size": 10}]
    fetched = tmp_path / "fetched"
    StoreClient(api.host, TOKEN).fetch(digest, fetched)
    assert fetched.read_bytes() == data

    # A second upload of the same blob negotiates present and sends no parts.
    puts = len(api.calls("PUT", "/s3/"))
    StoreClient(api.host, TOKEN).upload(digest, len(data), out)
    assert len(api.calls("PUT", "/s3/")) == puts


def test_store_of_present_blob_skips_the_put(remote, api, tmp_path, run) -> None:
    api.add_file("other.nc", b"payload")
    out = tmp_path / "out.nc"
    out.write_bytes(b"payload")

    _store_remote(remote, api, f"{KEY}.nc", out, run)

    assert not api.calls("PUT", "/s3/")
    assert f"{KEY}.nc" in api.pointers


def test_store_without_token_makes_no_remote_call(api, root, tmp_path, run) -> None:
    provider = _provider(root, tmp_path / "prefix")
    out = tmp_path / "out.nc"
    out.write_bytes(b"payload")

    _store_remote(provider, api, f"{KEY}.nc", out, run)

    assert not api.requests
    assert _blob(root, b"payload").exists()


def test_store_tree_writes_one_pointer(remote, api, tmp_path, run) -> None:
    out = tmp_path / "tree"
    (out / "sub").mkdir(parents=True)
    (out / "a.txt").write_bytes(b"one")
    (out / "sub" / "b.txt").write_bytes(b"two")

    _store_remote(remote, api, KEY, out, run)

    assert {f["path"] for f in api.pointers[KEY]} == {"a.txt", "sub/b.txt"}


def test_unreachable_host_warns_once(api, root, tmp_path, run, caplog) -> None:
    host = "127.0.0.1:1"  # not the fake's host, so the handler refuses the connection
    provider = _provider(root, tmp_path / "prefix", token=TOKEN)
    caplog.set_level(logging.WARNING, logger="test")

    assert not _retrieve(provider, f"{KEY}.nc", tmp_path / "wd" / "a.nc", run, host)
    assert not _retrieve(
        provider, f"{OTHER_KEY}.nc", tmp_path / "wd" / "b.nc", run, host
    )
    out = tmp_path / "out.nc"
    out.write_bytes(b"payload")
    run(_object(provider, f"{KEY}.nc", out, host).managed_store())
    run(_object(provider, f"{OTHER_KEY}.nc", out, host).managed_store())

    assert _blob(root, b"payload").exists()
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1


def test_server_error_is_unreachable(api, tmp_path) -> None:
    api.fail = 503
    client = StoreClient(api.host, TOKEN)
    with pytest.raises(Unreachable):
        client.lookup(KEY)
    with pytest.raises(Unreachable):
        client.fetch(_digest(b"x"), tmp_path / "x")


def test_missing_blob_is_a_miss_not_offline(remote, api, root, tmp_path, run) -> None:
    digest = api.add_file(f"{KEY}.nc", b"gone")
    del api.blobs[digest]

    assert not _retrieve(remote, f"{KEY}.nc", tmp_path / "wd" / "a.nc", run, api.host)

    assert not remote.offline
    api.add_file(f"{OTHER_KEY}.nc", b"here")
    assert _retrieve(remote, f"{OTHER_KEY}.nc", tmp_path / "wd" / "b.nc", run, api.host)


def test_fetch_follows_the_redirect_without_credentials(api, tmp_path) -> None:
    digest = api.add_file("n", b"data")
    StoreClient(api.host, TOKEN).fetch(digest, tmp_path / "x")

    assert (tmp_path / "x").read_bytes() == b"data"
    assert [m for m, _p, _a in api.requests] == ["GET", "GET"]
    assert all(auth is None for _m, _p, auth in api.requests)


def test_pointer_conflict_returns_false(api) -> None:
    api.add_file("n", b"one")
    client = StoreClient(api.host, TOKEN)
    other = Entry("", _digest(b"two"), 3)
    api.blobs[other.hash] = b"two"
    assert client.write_pointer("n", [other]) is False


def test_base_url_is_http_for_loopback_only() -> None:
    assert base_url("localhost:8000") == "http://localhost:8000/api/v1/store"
    assert base_url("[::1]:8000").startswith("http://")
    assert base_url("hub.example.org") == "https://hub.example.org/api/v1/store"


def test_empty_host_makes_no_remote_call(remote, api, root, tmp_path, run) -> None:
    dest = tmp_path / "wd" / "out.nc"
    assert not _retrieve(remote, f"{KEY}.nc", dest, run, "")
    assert not api.requests


def test_remote_multi_output_keys_are_independent(remote, api, tmp_path, run) -> None:
    api.add_file(f"{KEY}_a.ext", b"A")
    api.add_file(f"{KEY}_b.ext", b"B")
    for suffix, data in (("_a.ext", b"A"), ("_b.ext", b"B")):
        dest = tmp_path / "wd" / f"out{suffix}"
        assert _retrieve(remote, f"{KEY}{suffix}", dest, run, api.host)
        assert dest.read_bytes() == data


def test_refused_output_is_skipped_and_the_store_stays_online(
    remote, api, tmp_path, run
) -> None:
    # A published blob at another size, so the server answers 422 to the upload.
    digest = _digest(b"payload")
    api.add_file("named.nc", b"wrong size")
    api.blobs[digest] = b"x"
    api.pointers["named.nc"] = [{"path": "", "hash": digest, "size": 1}]
    first = tmp_path / "first.nc"
    first.write_bytes(b"payload")
    second = tmp_path / "second.nc"
    second.write_bytes(b"other")

    _store_remote(remote, api, f"{KEY}.nc", first, run)
    _store_remote(remote, api, f"{OTHER_KEY}.nc", second, run)

    assert not remote.offline
    assert f"{KEY}.nc" not in api.pointers
    assert f"{OTHER_KEY}.nc" in api.pointers


def test_refusals_are_raised_by_upload_and_write_pointer(api, tmp_path) -> None:
    client = StoreClient(api.host, TOKEN)
    digest = _digest(b"payload")
    api.blobs[digest] = b"x"
    api.pointers["named"] = [{"path": "", "hash": digest, "size": 1}]
    source = tmp_path / "s"
    source.write_bytes(b"payload")
    with pytest.raises(Refused):
        client.upload(digest, 7, source)
    with pytest.raises(Refused):
        client.write_pointer("new", [Entry("", _digest(b"absent"), 3)])


def test_complete_size_mismatch_is_a_refusal(api, tmp_path) -> None:
    source = tmp_path / "s"
    source.write_bytes(b"0123456789")
    client = StoreClient(api.host, TOKEN)
    with pytest.raises(Refused):
        client.upload(_digest(b"0123456789"), 11, source)


def test_local_disk_errors_are_not_outages(api, tmp_path) -> None:
    digest = api.add_file("n", b"data")
    client = StoreClient(api.host, TOKEN)
    with pytest.raises(OSError):  # noqa: PT011
        client.fetch(digest, tmp_path / "missing-dir" / "x")
    api.upload_body = None
    with pytest.raises(OSError):  # noqa: PT011
        client.upload(_digest(b"x"), 1, tmp_path / "absent")


@pytest.mark.parametrize("body", [{"state": "single"}, {"state": "multipart"}])
def test_malformed_upload_response_is_unreachable(api, tmp_path, body) -> None:
    api.upload_body = body
    source = tmp_path / "s"
    source.write_bytes(b"data")
    with pytest.raises(Unreachable):
        StoreClient(api.host, TOKEN).upload(_digest(b"data"), 4, source)

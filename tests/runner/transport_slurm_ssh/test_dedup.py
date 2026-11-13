"""The output cache dedup pass `SlurmSshTransport.index` runs, over the shims."""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from runner.contentstore import DirectoryStore
from runner.mirrorfiles import FetchRequest
from runner.transports.cache_dedup import parse_report

if TYPE_CHECKING:
    from collections.abc import Callable

    from runner.mirrorfiles import MirrorEntry
    from runner.transports.slurm_ssh import SlurmSshTransport

pytestmark = pytest.mark.skipif(
    shutil.which("rsync") is None, reason="rsync is not installed"
)

BUDGET = 30.0
KEY = "a" * 64
KEY2 = "b" * 64
KEY3 = "c" * 64
DUPLICATE = b"duplicate bytes " * 65536


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _by_path(entries: list[MirrorEntry]) -> dict[str, MirrorEntry]:
    return {e.path: e for e in entries}


def _shim(bin_dir: Path, name: str, body: str) -> None:
    bin_dir.mkdir(exist_ok=True)
    script = bin_dir / name
    script.write_text(body)
    script.chmod(script.stat().st_mode | stat.S_IEXEC)


def _hashing_shim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, delay: float
) -> Path:
    """A `sha256sum` ahead on PATH logging each file and sleeping `delay` per file."""
    bin_dir = tmp_path / "hashing"
    log = tmp_path / "hashed.log"
    _shim(
        bin_dir,
        "sha256sum",
        f"#!{sys.executable}\n"
        "import hashlib, sys, time\n"
        f"log = open({str(log)!r}, 'a')\n"
        "for p in sys.argv[1:]:\n"
        f"    time.sleep({delay})\n"
        "    data = open(p, 'rb').read()\n"
        "    log.write(p + '\\n')\n"
        "    log.flush()\n"
        "    print(hashlib.sha256(data).hexdigest() + '  ' + p)\n",
    )
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    return log


@pytest.fixture
def hash_counter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return _hashing_shim(tmp_path, monkeypatch, 0)


@pytest.fixture
async def rig(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> tuple[SlurmSshTransport, Path]:
    transport = make_transport()
    mirror = Path(await transport.mirror(str(workdir)))
    mirror.mkdir(parents=True)
    return transport, mirror


class Cache:
    """A fake output cache under `remote_root/.cache` and the mirror's links into it."""

    def __init__(self, remote_root: Path, mirror: Path) -> None:
        self.root = remote_root / ".cache"
        self.engine = self.root / "output-cache"
        self.mirror = mirror

    def file_entry(self, key: str, data: bytes, link: str) -> Path:
        path = self.engine / f"{key}.nc"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        (self.mirror / link).symlink_to(path)
        return path

    def dir_entry(self, key: str, files: dict[str, bytes], link: str) -> Path:
        path = self.engine / key
        for name, data in files.items():
            (path / name).parent.mkdir(parents=True, exist_ok=True)
            (path / name).write_bytes(data)
        (self.mirror / link).parent.mkdir(parents=True, exist_ok=True)
        (self.mirror / link).symlink_to(path)
        return path

    def blob(self, data: bytes) -> Path:
        digest = _sha(data)
        return self.root / "objects" / digest[:2] / digest

    def pointer(self, rel: str) -> Path:
        return self.root / "index" / rel

    def pointers(self) -> list[Path]:
        index = self.root / "index"
        return [p for p in index.rglob("*") if p.is_file()] if index.exists() else []


@pytest.fixture
def cache(rig: tuple[SlurmSshTransport, Path], remote_root: Path) -> Cache:
    """A file entry, a directory entry, and a second key duplicating the first."""
    _, mirror = rig
    c = Cache(remote_root, mirror)
    c.file_entry(KEY, DUPLICATE, "one.nc")
    c.file_entry(KEY3, DUPLICATE, "dup.nc")
    c.dir_entry(KEY2, {"a.nc": b"alpha", "sub/b.nc": b"beta"}, "results/d")
    return c


MIRROR_FILES = {
    "one.nc": DUPLICATE,
    "dup.nc": DUPLICATE,
    "results/d/a.nc": b"alpha",
    "results/d/sub/b.nc": b"beta",
}


async def test_the_pass_lays_out_blobs_and_pointers(
    rig: tuple[SlurmSshTransport, Path], workdir: Path, cache: Cache
) -> None:
    transport, _ = rig

    await transport.index(str(workdir), hash_budget=BUDGET)

    for data in (DUPLICATE, b"alpha", b"beta"):
        assert cache.blob(data).is_file()
    assert (
        cache.pointer(f"{KEY}.nc").read_text()
        == f"{_sha(DUPLICATE)} {len(DUPLICATE)}\n"
    )
    assert cache.pointer(f"{KEY2}/sub/b.nc").read_text() == f"{_sha(b'beta')} 4\n"
    assert cache.pointer(f"{KEY2}/a.nc").is_file()


async def test_mirror_paths_and_index_entries_survive_the_pass(
    rig: tuple[SlurmSshTransport, Path], workdir: Path, cache: Cache
) -> None:
    transport, mirror = rig
    before = _by_path(await transport.index(str(workdir), hash_budget=0))

    after = _by_path(await transport.index(str(workdir), hash_budget=BUDGET))

    assert cache.pointers()
    for path, data in MIRROR_FILES.items():
        assert (mirror / path).read_bytes() == data
        assert after[path].hash == _sha(data)
    assert set(before) == set(after)
    for path, entry in before.items():
        assert (entry.kind, entry.size, entry.link_target) == (
            after[path].kind,
            after[path].size,
            after[path].link_target,
        )


async def test_a_duplicate_key_is_swapped_to_the_blob_inode(
    rig: tuple[SlurmSshTransport, Path],
    workdir: Path,
    cache: Cache,
    caplog: pytest.LogCaptureFixture,
) -> None:
    transport, _ = rig

    with caplog.at_level(logging.INFO, logger="runner.transports.slurm_ssh"):
        await transport.index(str(workdir), hash_budget=BUDGET)

    blob = cache.blob(DUPLICATE).stat()
    for key in (KEY, KEY3):
        entry = (cache.engine / f"{key}.nc").stat()
        assert entry.st_ino == blob.st_ino
        assert entry.st_nlink == 3
    assert "claimed=3, swapped=1, skipped=0, failed=0" in caplog.text


async def test_blobs_are_read_only_and_still_fetched(
    rig: tuple[SlurmSshTransport, Path], workdir: Path, cache: Cache, tmp_path: Path
) -> None:
    transport, _ = rig
    await transport.index(str(workdir), hash_budget=BUDGET)
    store = DirectoryStore(tmp_path / "store")

    outcomes = await transport.fetch(
        str(workdir),
        [FetchRequest(path="dup.nc", hash=_sha(DUPLICATE), size=len(DUPLICATE))],
        store,
        discard_mismatch=True,
    )

    assert stat.S_IMODE(cache.blob(DUPLICATE).stat().st_mode) == 0o444
    assert outcomes[0].stored
    assert outcomes[0].digest == _sha(DUPLICATE)


async def test_a_failed_hardlink_probe_skips_the_pass(
    rig: tuple[SlurmSshTransport, Path],
    workdir: Path,
    cache: Cache,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    transport, _ = rig
    bin_dir = tmp_path / "no-links"
    _shim(bin_dir, "ln", "#!/bin/sh\necho 'ln: Operation not permitted' >&2\nexit 1\n")
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")

    with caplog.at_level(logging.WARNING, logger="runner.transports.slurm_ssh"):
        entries = _by_path(await transport.index(str(workdir), hash_budget=BUDGET))

    assert not (cache.root / "objects").exists()
    assert not (cache.root / "index").exists()
    assert "hardlink probe failed: ln: Operation not permitted" in caplog.text
    assert entries["one.nc"].hash == _sha(DUPLICATE)


async def test_a_second_index_hashes_nothing(
    rig: tuple[SlurmSshTransport, Path],
    workdir: Path,
    cache: Cache,
    hash_counter: Path,
) -> None:
    transport, _ = rig
    await transport.index(str(workdir), hash_budget=BUDGET)
    hashed_once = hash_counter.read_text()

    second = _by_path(await transport.index(str(workdir), hash_budget=BUDGET))

    assert len(hashed_once.split()) == len(MIRROR_FILES)
    assert hash_counter.read_text() == hashed_once
    assert second["results/d/sub/b.nc"].hash == _sha(b"beta")


async def test_a_pass_cut_by_the_budget_resumes_on_the_next_index(
    rig: tuple[SlurmSshTransport, Path],
    workdir: Path,
    cache: Cache,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport, _ = rig
    for i in range(4):
        cache.file_entry(f"{i}" * 64, f"extra {i}".encode(), f"extra{i}.nc")
    total = len(MIRROR_FILES) + 4
    _hashing_shim(tmp_path, monkeypatch, 0.5)

    await transport.index(str(workdir), hash_budget=2)
    cut = len(cache.pointers())
    await transport.index(str(workdir), hash_budget=BUDGET)

    assert 0 < cut < total
    assert len(cache.pointers()) == total


async def test_snakemake_temporary_directories_are_left_alone(
    rig: tuple[SlurmSshTransport, Path], workdir: Path, cache: Cache
) -> None:
    transport, _ = rig
    partial = cache.engine / "tmpXYZ" / "partial.nc"
    partial.parent.mkdir()
    partial.write_bytes(DUPLICATE)

    await transport.index(str(workdir), hash_budget=BUDGET)

    assert partial.stat().st_nlink == 1
    assert stat.S_IMODE(partial.stat().st_mode) != 0o444
    assert not cache.pointer("tmpXYZ").exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode 000 file")
async def test_an_unreadable_entry_fails_alone(
    rig: tuple[SlurmSshTransport, Path],
    workdir: Path,
    cache: Cache,
    caplog: pytest.LogCaptureFixture,
) -> None:
    transport, _ = rig
    locked = cache.file_entry("d" * 64, b"locked", "locked.nc")
    locked.chmod(0)

    with caplog.at_level(logging.INFO, logger="runner.transports.slurm_ssh"):
        await transport.index(str(workdir), hash_budget=BUDGET)

    assert not cache.pointer(f"{'d' * 64}.nc").exists()
    assert len(cache.pointers()) == len(MIRROR_FILES)
    assert "failed=1" in caplog.text


async def test_a_zero_budget_runs_no_pass(
    rig: tuple[SlurmSshTransport, Path], workdir: Path, cache: Cache
) -> None:
    transport, _ = rig

    await transport.index(str(workdir), hash_budget=0)

    assert not (cache.root / "objects").exists()
    assert not (cache.root / "index").exists()


def _du_kib(path: Path) -> int:
    out = subprocess.run(
        ["du", "-sk", str(path)], capture_output=True, text=True, check=True
    )
    return int(out.stdout.split()[0])


def _multiply_linked(path: Path) -> int:
    return sum(1 for p in path.rglob("*") if p.is_file() and p.stat().st_nlink > 1)


async def test_the_pass_saves_the_duplicate_bytes(
    rig: tuple[SlurmSshTransport, Path], workdir: Path, cache: Cache
) -> None:
    transport, _ = rig
    size_before = _du_kib(cache.root)
    linked_before = _multiply_linked(cache.root)

    await transport.index(str(workdir), hash_budget=BUDGET)

    saved = size_before - _du_kib(cache.root)
    assert linked_before == 0
    # The pointers and new directories cost a few blocks of the saved MiB.
    assert saved >= len(DUPLICATE) // 1024 - 64
    # The four entries and the three blobs they now share.
    assert _multiply_linked(cache.root) == 7


def test_a_report_counts_the_outcome_lines_of_a_cut_pass() -> None:
    report = parse_report("C\nC\nW\nS\nF\n")
    assert (report.claimed, report.swapped, report.skipped, report.failed) == (
        2,
        1,
        1,
        1,
    )
    assert report.skip_reason is None
    assert parse_report("SKIP hardlink probe failed: nope\n").skip_reason == (
        "hardlink probe failed: nope"
    )

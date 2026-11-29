"""`SlurmSshTransport.index` and `fetch` over the fake `ssh`/`rsync` shims."""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from runner.contentstore import DirectoryStore
from runner.errors import TransportError
from runner.mirrorfiles import FetchRequest
from runner.transports.mirror_hashes import parse_memo
from runner.transports.slurm_ssh import _SHA_LINE, SlurmSshTransport
from tests.runner.transport_slurm_ssh.helpers import needs_gnu_rsync

if TYPE_CHECKING:
    from collections.abc import Callable

    from runner.mirrorfiles import MirrorEntry

pytestmark = pytest.mark.skipif(
    shutil.which("rsync") is None, reason="rsync is not installed"
)

BUDGET = 30.0


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _by_path(entries: list[MirrorEntry]) -> dict[str, MirrorEntry]:
    return {e.path: e for e in entries}


@pytest.fixture(autouse=True)
def no_dedup_pass(remote_root: Path) -> None:
    """Keep the cache dedup pass, tested in `test_dedup`, off the hand-made cache.

    A file where the pass wants its scratch directory makes it skip.
    """
    cache = remote_root / ".cache"
    cache.mkdir(exist_ok=True)
    (cache / ".dedup-tmp").write_text("")


@pytest.fixture
async def rig(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> tuple[SlurmSshTransport, Path]:
    transport = make_transport(sync_excludes=("*.record/",))
    mirror = Path(await transport.mirror(str(workdir)))
    mirror.mkdir(parents=True)
    return transport, mirror


@pytest.fixture
def hash_counter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A `sha256sum` ahead on PATH that logs each file it is asked to hash."""
    bin_dir = tmp_path / "counting"
    bin_dir.mkdir()
    log = tmp_path / "hashed.log"
    script = bin_dir / "sha256sum"
    script.write_text(
        f"#!{sys.executable}\n"
        "import hashlib, sys\n"
        f"log = open({str(log)!r}, 'a')\n"
        "for p in sys.argv[1:]:\n"
        "    data = open(p, 'rb').read()\n"
        "    log.write(p + '\\n')\n"
        "    print(hashlib.sha256(data).hexdigest() + '  ' + p)\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    return log


async def test_index_lists_kinds_sizes_and_hashes_and_skips_excluded_dirs(
    rig: tuple[SlurmSshTransport, Path], workdir: Path
) -> None:
    transport, mirror = rig
    (mirror / "results").mkdir()
    (mirror / "results" / "a.txt").write_bytes(b"alpha")
    (mirror / "link.txt").symlink_to("results/a.txt")
    for skipped in (".snakemake/log", ".pixi/envs", ".git/objects", "x.record"):
        (mirror / skipped).mkdir(parents=True)
        (mirror / skipped / "noise").write_text("noise")
    (mirror / ".snakemake" / "metadata").write_text("kept out too")

    entries = _by_path(await transport.index(str(workdir), hash_budget=BUDGET))

    assert set(entries) == {"results", "results/a.txt", "link.txt"}
    assert entries["results"].kind == "dir"
    assert entries["results"].hash is None
    a = entries["results/a.txt"]
    assert (a.kind, a.size, a.hash) == ("file", 5, _sha(b"alpha"))
    assert a.mtime == pytest.approx(
        (mirror / "results" / "a.txt").stat().st_mtime, abs=1
    )
    link = entries["link.txt"]
    assert (link.kind, link.size, link.hash) == ("symlink", 5, _sha(b"alpha"))
    assert link.link_target == "results/a.txt"


async def test_index_of_a_missing_mirror_raises_instead_of_listing_nothing(
    rig: tuple[SlurmSshTransport, Path], workdir: Path
) -> None:
    transport, mirror = rig
    shutil.rmtree(mirror)

    with pytest.raises(TransportError):
        await transport.index(str(workdir), hash_budget=BUDGET)


async def test_a_second_index_hashes_nothing(
    rig: tuple[SlurmSshTransport, Path], workdir: Path, hash_counter: Path
) -> None:
    transport, mirror = rig
    (mirror / "a.txt").write_bytes(b"alpha")

    first = await transport.index(str(workdir), hash_budget=BUDGET)
    hashed_once = hash_counter.read_text()
    second = await transport.index(str(workdir), hash_budget=BUDGET)

    assert hashed_once.strip() == "./a.txt"
    assert hash_counter.read_text() == hashed_once
    assert first == second


async def test_a_changed_file_is_hashed_again(
    rig: tuple[SlurmSshTransport, Path], workdir: Path
) -> None:
    transport, mirror = rig
    (mirror / "a.txt").write_bytes(b"alpha")
    await transport.index(str(workdir), hash_budget=BUDGET)
    (mirror / "a.txt").write_bytes(b"alpha, longer")

    entries = _by_path(await transport.index(str(workdir), hash_budget=BUDGET))

    assert entries["a.txt"].hash == _sha(b"alpha, longer")


async def test_two_links_to_one_output_cache_key_get_one_hash(
    rig: tuple[SlurmSshTransport, Path],
    workdir: Path,
    remote_root: Path,
    hash_counter: Path,
) -> None:
    transport, mirror = rig
    cache = remote_root / ".cache" / "output-cache" / "key1"
    cache.parent.mkdir(parents=True)
    cache.write_bytes(b"cached bytes")
    (mirror / "one.nc").symlink_to(cache)
    (mirror / "two.nc").symlink_to(cache)

    entries = _by_path(await transport.index(str(workdir), hash_budget=BUDGET))

    digest = _sha(b"cached bytes")
    assert entries["one.nc"].hash == digest
    assert entries["two.nc"].hash == digest
    assert len(hash_counter.read_text().split()) == 1
    # A fresh project linking the same key reuses the per-cache memo.
    (mirror / "three.nc").symlink_to(cache)
    (mirror / ".pypsa-app" / "index-memo.tsv").unlink(missing_ok=True)
    entries = _by_path(await transport.index(str(workdir), hash_budget=BUDGET))
    assert entries["three.nc"].hash == digest
    assert len(hash_counter.read_text().split()) == 1


KEY = "a" * 64
KEY2 = "b" * 64
KEY3 = "c" * 64


def _pointer(
    remote_root: Path, rel: str, data: bytes, *, size: int | None = None
) -> str:
    """Write the pointer for cache path `rel` by hand, return the digest it names."""
    digest = _sha(data)
    path = remote_root / ".cache" / "index" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{digest} {len(data) if size is None else size}\n")
    return digest


def _entry(remote_root: Path, rel: str, data: bytes) -> Path:
    path = remote_root / ".cache" / "output-cache" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


async def test_a_pointer_serves_the_hash_of_a_file_and_a_directory_entry(
    rig: tuple[SlurmSshTransport, Path],
    workdir: Path,
    remote_root: Path,
    hash_counter: Path,
) -> None:
    transport, mirror = rig
    (mirror / "one.nc").symlink_to(_entry(remote_root, f"{KEY}.nc", b"file entry"))
    _entry(remote_root, f"{KEY2}/sub/b.nc", b"inside a dir")
    (mirror / "results").mkdir()
    (mirror / "results" / "d").symlink_to(
        remote_root / ".cache" / "output-cache" / KEY2
    )
    file_digest = _pointer(remote_root, f"{KEY}.nc", b"file entry")
    dir_digest = _pointer(remote_root, f"{KEY2}/sub/b.nc", b"inside a dir")

    entries = _by_path(await transport.index(str(workdir), hash_budget=BUDGET))

    assert entries["one.nc"].hash == file_digest
    assert entries["results/d/sub/b.nc"].hash == dir_digest
    assert not hash_counter.exists()


async def test_a_pointer_of_another_size_falls_back_to_hashing(
    rig: tuple[SlurmSshTransport, Path],
    workdir: Path,
    remote_root: Path,
    hash_counter: Path,
) -> None:
    transport, mirror = rig
    (mirror / "one.nc").symlink_to(_entry(remote_root, f"{KEY}.nc", b"file entry"))
    _pointer(remote_root, f"{KEY}.nc", b"something else", size=99)

    entries = _by_path(await transport.index(str(workdir), hash_budget=BUDGET))

    assert entries["one.nc"].hash == _sha(b"file entry")
    assert len(hash_counter.read_text().split()) == 1


async def test_a_directory_entry_file_without_a_pointer_uses_the_cache_memo(
    rig: tuple[SlurmSshTransport, Path],
    workdir: Path,
    remote_root: Path,
    hash_counter: Path,
) -> None:
    transport, mirror = rig
    _entry(remote_root, f"{KEY2}/a.nc", b"no pointer")
    (mirror / "d").symlink_to(remote_root / ".cache" / "output-cache" / KEY2)

    first = _by_path(await transport.index(str(workdir), hash_budget=BUDGET))
    (mirror / ".pypsa-app" / "index-memo.tsv").unlink(missing_ok=True)
    second = _by_path(await transport.index(str(workdir), hash_budget=BUDGET))

    assert first["d/a.nc"].hash == second["d/a.nc"].hash == _sha(b"no pointer")
    assert len(hash_counter.read_text().split()) == 1
    memo = (remote_root / ".cache" / "pypsa-app-hashes.tsv").read_text()
    assert memo.startswith(f"{KEY2}/a.nc\t")


async def test_two_directory_entries_holding_one_name_keep_their_own_hashes(
    rig: tuple[SlurmSshTransport, Path], workdir: Path, remote_root: Path
) -> None:
    transport, mirror = rig
    _entry(remote_root, f"{KEY2}/f.nc", b"first")
    _entry(remote_root, f"{KEY3}/f.nc", b"second")
    (mirror / "x").symlink_to(remote_root / ".cache" / "output-cache" / KEY2)
    (mirror / "y").symlink_to(remote_root / ".cache" / "output-cache" / KEY3)

    await transport.index(str(workdir), hash_budget=BUDGET)
    (mirror / ".pypsa-app" / "index-memo.tsv").unlink(missing_ok=True)
    entries = _by_path(await transport.index(str(workdir), hash_budget=BUDGET))

    assert entries["x/f.nc"].hash == _sha(b"first")
    assert entries["y/f.nc"].hash == _sha(b"second")


async def test_a_zero_hash_budget_yields_hashless_entries(
    rig: tuple[SlurmSshTransport, Path], workdir: Path
) -> None:
    transport, mirror = rig
    (mirror / "a.txt").write_bytes(b"alpha")

    entries = _by_path(await transport.index(str(workdir), hash_budget=0))

    assert entries["a.txt"].size == 5
    assert entries["a.txt"].hash is None


async def test_a_dangling_link_is_absent_from_the_index(
    rig: tuple[SlurmSshTransport, Path], workdir: Path
) -> None:
    transport, mirror = rig
    (mirror / "dangling").symlink_to("nowhere")
    (mirror / "real.txt").write_bytes(b"x")

    entries = _by_path(await transport.index(str(workdir), hash_budget=BUDGET))

    assert set(entries) == {"real.txt"}


async def test_fetch_stores_bytes_under_their_true_hash_and_reports_a_mismatch(
    rig: tuple[SlurmSshTransport, Path], workdir: Path, tmp_path: Path
) -> None:
    transport, mirror = rig
    (mirror / "sub").mkdir()
    (mirror / "sub" / "good.bin").write_bytes(b"good bytes")
    (mirror / "stale.bin").write_bytes(b"new bytes")
    store = DirectoryStore(tmp_path / "store")
    stale_hash = _sha(b"old bytes")

    outcomes = await transport.fetch(
        str(workdir),
        [
            FetchRequest(path="sub/good.bin", hash=_sha(b"good bytes"), size=10),
            FetchRequest(path="stale.bin", hash=stale_hash, size=9),
        ],
        store,
    )

    by_path = {o.path: o for o in outcomes}
    good = by_path["sub/good.bin"]
    assert good.digest == good.expected == _sha(b"good bytes")
    assert store.open(_sha(b"good bytes")).read() == b"good bytes"
    stale = by_path["stale.bin"]
    assert stale.digest == _sha(b"new bytes")
    assert stale.expected == stale_hash
    assert stale.stored is True
    assert store.open(_sha(b"new bytes")).read() == b"new bytes"
    assert list(store.tmp_dir().iterdir()) == []


async def test_fetch_reports_progress_ending_at_the_file_size(
    rig: tuple[SlurmSshTransport, Path], workdir: Path, tmp_path: Path
) -> None:
    transport, mirror = rig
    (mirror / "big.bin").write_bytes(b"x" * 1234)
    store = DirectoryStore(tmp_path / "store")
    seen: list[int] = []

    await transport.fetch(
        str(workdir),
        [FetchRequest(path="big.bin", hash=None, size=1234)],
        store,
        on_progress=seen.append,
    )

    assert seen
    assert seen[-1] == 1234


async def test_fetch_can_discard_a_mismatch_without_storing_it(
    rig: tuple[SlurmSshTransport, Path], workdir: Path, tmp_path: Path
) -> None:
    transport, mirror = rig
    (mirror / "stale.bin").write_bytes(b"new bytes")
    store = DirectoryStore(tmp_path / "store")

    outcomes = await transport.fetch(
        str(workdir),
        [FetchRequest(path="stale.bin", hash=_sha(b"old bytes"), size=9)],
        store,
        discard_mismatch=True,
    )

    assert outcomes[0].digest == _sha(b"new bytes")
    assert outcomes[0].stored is False
    assert store.size(_sha(b"new bytes")) is None
    assert list(store.tmp_dir().iterdir()) == []


@needs_gnu_rsync
async def test_a_path_deleted_from_the_mirror_comes_back_gone(
    rig: tuple[SlurmSshTransport, Path], workdir: Path, tmp_path: Path
) -> None:
    transport, mirror = rig
    (mirror / "here.bin").write_bytes(b"here")
    store = DirectoryStore(tmp_path / "store")

    outcomes = await transport.fetch(
        str(workdir),
        [
            FetchRequest(path="here.bin", hash=None, size=4),
            FetchRequest(path="gone.bin", hash=_sha(b"gone"), size=4),
        ],
        store,
    )

    by_path = {o.path: o for o in outcomes}
    assert by_path["here.bin"].digest == _sha(b"here")
    assert by_path["gone.bin"].digest is None
    assert by_path["gone.bin"].expected == _sha(b"gone")


async def test_a_path_with_spaces_is_indexed_and_fetched(
    rig: tuple[SlurmSshTransport, Path], workdir: Path, tmp_path: Path
) -> None:
    transport, mirror = rig
    (mirror / "my dir").mkdir()
    (mirror / "my dir" / "a b.txt").write_bytes(b"spaced")
    store = DirectoryStore(tmp_path / "store")

    entries = _by_path(await transport.index(str(workdir), hash_budget=BUDGET))
    outcomes = await transport.fetch(
        str(workdir), [FetchRequest(path="my dir/a b.txt", hash=None, size=6)], store
    )

    assert entries["my dir/a b.txt"].hash == _sha(b"spaced")
    assert outcomes[0].digest == _sha(b"spaced")


async def test_a_failed_hashing_step_still_returns_the_index(
    rig: tuple[SlurmSshTransport, Path],
    workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport, mirror = rig
    (mirror / "a.txt").write_bytes(b"alpha")

    async def boom(*_args: object, **_kwargs: object) -> dict[str, str]:
        raise TransportError("ssh dropped")

    monkeypatch.setattr(transport, "_sha256sum", boom)

    entries = _by_path(await transport.index(str(workdir), hash_budget=BUDGET))

    assert entries["a.txt"].size == 5
    assert entries["a.txt"].hash is None


async def test_an_unchanged_index_does_not_rewrite_the_memos(
    rig: tuple[SlurmSshTransport, Path], workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport, mirror = rig
    (mirror / "a.txt").write_bytes(b"alpha")
    await transport.index(str(workdir), hash_budget=BUDGET)
    written: list[str] = []
    real = transport.write_file

    async def spy(path: str, content: str, **kwargs: bool) -> None:
        written.append(path)
        await real(path, content, **kwargs)

    monkeypatch.setattr(transport, "write_file", spy)

    await transport.index(str(workdir), hash_budget=BUDGET)

    assert written == []


async def test_the_workdir_memo_drops_a_file_no_longer_listed(
    rig: tuple[SlurmSshTransport, Path], workdir: Path
) -> None:
    transport, mirror = rig
    (mirror / "a.txt").write_bytes(b"alpha")
    (mirror / "b.txt").write_bytes(b"beta")
    await transport.index(str(workdir), hash_budget=BUDGET)
    (mirror / "b.txt").unlink()

    await transport.index(str(workdir), hash_budget=BUDGET)

    memo = (mirror / ".pypsa-app" / "index-memo.tsv").read_text()
    assert [line.split("\t")[0] for line in memo.splitlines()] == ["a.txt"]


async def test_the_workdir_memo_drops_a_file_a_blob_link_now_serves(
    rig: tuple[SlurmSshTransport, Path], workdir: Path, remote_root: Path
) -> None:
    transport, mirror = rig
    (mirror / "one.nc").write_bytes(b"plain bytes")
    await transport.index(str(workdir), hash_budget=BUDGET)
    memo_path = mirror / ".pypsa-app" / "index-memo.tsv"
    assert memo_path.read_text().startswith("one.nc\t")
    (mirror / "one.nc").unlink()
    (mirror / "one.nc").symlink_to(_blob(remote_root, b"blob bytes"))

    entries = _by_path(await transport.index(str(workdir), hash_budget=BUDGET))

    assert entries["one.nc"].hash == _sha(b"blob bytes")
    assert "one.nc\t" not in memo_path.read_text()


async def test_the_shared_memo_keeps_its_entries_across_indexes(
    rig: tuple[SlurmSshTransport, Path], workdir: Path, remote_root: Path
) -> None:
    transport, mirror = rig
    (mirror / "a.txt").write_bytes(b"alpha")
    (mirror / "one.nc").symlink_to(_entry(remote_root, "key1", b"cached bytes"))
    await transport.index(str(workdir), hash_budget=BUDGET)
    (mirror / "one.nc").unlink()

    await transport.index(str(workdir), hash_budget=BUDGET)

    memo = (remote_root / ".cache" / "pypsa-app-hashes.tsv").read_text()
    assert memo.startswith("key1\t12\t")
    assert memo.rstrip("\n").endswith(_sha(b"cached bytes"))


def test_partial_memo_and_hash_lines_are_ignored() -> None:
    digest = _sha(b"x")
    assert parse_memo(f"a\t1\t2\t{digest[:40]}\n") == {}
    assert set(parse_memo(f"a\t1\t2\t{digest}\n")) == {"a"}
    text = f"{digest}  ./ok\n{digest}  ./cut"
    assert [m["path"] for m in _SHA_LINE.finditer(text)] == ["./ok"]


def _blob(remote_root: Path, data: bytes, *, shard: str | None = None) -> Path:
    digest = _sha(data)
    path = remote_root / ".cache" / "objects" / (shard or digest[:2]) / digest
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


async def test_a_link_into_the_objects_tier_is_hashed_by_its_name(
    rig: tuple[SlurmSshTransport, Path],
    workdir: Path,
    remote_root: Path,
    hash_counter: Path,
) -> None:
    transport, mirror = rig
    (mirror / "one.nc").symlink_to(_blob(remote_root, b"blob bytes"))

    entries = _by_path(await transport.index(str(workdir), hash_budget=BUDGET))

    assert entries["one.nc"].hash == _sha(b"blob bytes")
    assert not hash_counter.exists()


async def test_a_link_into_output_cache_still_goes_through_the_pointer(
    rig: tuple[SlurmSshTransport, Path],
    workdir: Path,
    remote_root: Path,
    hash_counter: Path,
) -> None:
    transport, mirror = rig
    (mirror / "one.nc").symlink_to(_entry(remote_root, f"{KEY}.nc", b"file entry"))
    digest = _pointer(remote_root, f"{KEY}.nc", b"file entry")

    entries = _by_path(await transport.index(str(workdir), hash_budget=BUDGET))

    assert entries["one.nc"].hash == digest
    assert not hash_counter.exists()


async def test_a_malformed_objects_path_falls_through_to_hashing(
    rig: tuple[SlurmSshTransport, Path],
    workdir: Path,
    remote_root: Path,
    hash_counter: Path,
) -> None:
    transport, mirror = rig
    (mirror / "one.nc").symlink_to(_blob(remote_root, b"wrong shard", shard="zz"))

    entries = _by_path(await transport.index(str(workdir), hash_budget=BUDGET))

    assert entries["one.nc"].hash == _sha(b"wrong shard")
    assert len(hash_counter.read_text().split()) == 1

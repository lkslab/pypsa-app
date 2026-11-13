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
from runner.transports.slurm_ssh import _SHA_LINE, _parse_memo
from tests.runner.transport_slurm_ssh.helpers import needs_gnu_rsync

if TYPE_CHECKING:
    from collections.abc import Callable

    from runner.mirrorfiles import MirrorEntry
    from runner.transports.slurm_ssh import SlurmSshTransport

pytestmark = pytest.mark.skipif(
    shutil.which("rsync") is None, reason="rsync is not installed"
)

BUDGET = 30.0


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _by_path(entries: list[MirrorEntry]) -> dict[str, MirrorEntry]:
    return {e.path: e for e in entries}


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


def test_partial_memo_and_hash_lines_are_ignored() -> None:
    digest = _sha(b"x")
    assert _parse_memo(f"a\t1\t2\t{digest[:40]}\n") == {}
    assert set(_parse_memo(f"a\t1\t2\t{digest}\n")) == {"a"}
    text = f"{digest}  ./ok\n{digest}  ./cut"
    assert [m["path"] for m in _SHA_LINE.finditer(text)] == ["./ok"]

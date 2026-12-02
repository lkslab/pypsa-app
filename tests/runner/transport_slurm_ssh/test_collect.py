"""`SlurmSshTransport` collect and the workdir views, over the fake `ssh`/`rsync`/Slurm shims."""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from runner import control
from runner.errors import (
    TransportError,
)
from runner.models import JobCreate
from runner.transports.slurm_ssh import (
    MirrorRules,
    SlurmSshTransport,
    _dangling_link_patterns,
)
from tests.runner.transport_slurm_ssh.helpers import JOB_ID, _rctl, needs_gnu_rsync

if TYPE_CHECKING:
    from collections.abc import Callable

pytestmark = pytest.mark.skipif(
    shutil.which("rsync") is None, reason="rsync is not installed"
)


# --- collect and the workdir views ------------------------------------------


async def test_collect_pulls_a_mirror_only_file_keeping_its_mtime(
    pulled: tuple[SlurmSshTransport, Path], workdir: Path
) -> None:
    transport, mirror = pulled
    output = mirror / "results" / "output.txt"
    output.parent.mkdir(parents=True)
    output.write_text("mirror output")
    mtime = int(time.time()) - 1000
    os.utime(output, (mtime, mtime))

    result = await transport.collect(JOB_ID, str(workdir), None)

    hub_output = workdir / "results" / "output.txt"
    assert hub_output.read_text() == "mirror output"
    assert int(hub_output.stat().st_mtime) == mtime
    assert result.skipped_paths == []


@needs_gnu_rsync
async def test_collect_skips_and_reports_a_path_newer_on_the_hub(
    pulled: tuple[SlurmSshTransport, Path], workdir: Path
) -> None:
    transport, mirror = pulled
    rel = "results/kept.txt"
    (mirror / rel).parent.mkdir(parents=True)
    (workdir / rel).parent.mkdir(parents=True)
    (mirror / rel).write_text("mirror version")
    (workdir / rel).write_text("hub version")
    now = int(time.time())
    os.utime(mirror / rel, (now - 1000, now - 1000))
    os.utime(workdir / rel, (now, now))

    result = await transport.collect(JOB_ID, str(workdir), None)

    assert (workdir / rel).read_text() == "hub version"
    assert result.skipped_paths == [rel]


@pytest.mark.parametrize("pull", [None, ["data/**", "cutouts/**"]], ids=["all", "pull"])
async def test_collect_never_pulls_a_retrieved_root(
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    pull: list[str] | None,
) -> None:
    transport = make_transport(
        rules=lambda _wd: MirrorRules(retrieved_roots=("/data", "/cutouts"))
    )
    await transport.stage(JOB_ID, str(workdir), JobCreate(workdir_path=str(workdir)))
    mirror = Path(await transport.mirror(str(workdir)))
    _rctl(str(mirror)).mkdir(parents=True, exist_ok=True)
    (_rctl(str(mirror)) / control.RUN_SCRIPT).write_text("#!/bin/bash\n")
    for rel in ("data/bundle/cutout.nc", "cutouts/europe.nc", "results/out.txt"):
        (mirror / rel).parent.mkdir(parents=True, exist_ok=True)
        (mirror / rel).write_text(rel)

    await transport.collect(JOB_ID, str(workdir), pull)

    assert not (workdir / "data").exists()
    assert not (workdir / "cutouts").exists()
    assert (workdir / "results" / "out.txt").exists() == (pull is None)


@pytest.mark.parametrize("root", ["/data", "/data/"])
async def test_collect_symlink_listing_skips_retrieved_roots(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path, root: str
) -> None:
    transport = make_transport(rules=lambda _wd: MirrorRules(retrieved_roots=(root,)))
    await transport.stage(JOB_ID, str(workdir), JobCreate(workdir_path=str(workdir)))
    mirror = Path(await transport.mirror(str(workdir)))
    _rctl(str(mirror)).mkdir(parents=True, exist_ok=True)
    (_rctl(str(mirror)) / control.RUN_SCRIPT).write_text("#!/bin/bash\n")
    commands: list[str] = []
    real_run = transport._session.run

    async def _recording(command: str, **kwargs: object):
        commands.append(command)
        return await real_run(command, **kwargs)  # type: ignore[arg-type]

    transport._session.run = _recording  # type: ignore[method-assign]

    await transport.collect(JOB_ID, str(workdir), None)

    find = next(c for c in commands if " -type l " in c)
    assert f"-not -path '{mirror}/data/*'" in find


async def test_collect_with_pull_patterns_restricts_what_arrives(
    pulled: tuple[SlurmSshTransport, Path], workdir: Path
) -> None:
    transport, mirror = pulled
    (mirror / "results").mkdir()
    (mirror / "results" / "output.txt").write_text("kept")
    (mirror / "logs").mkdir()
    (mirror / "logs" / "run.log").write_text("dropped")

    await transport.collect(JOB_ID, str(workdir), ["results/**"])

    assert (workdir / "results" / "output.txt").read_text() == "kept"
    assert not (workdir / "logs").exists()


async def test_collect_never_pulls_git_back(
    pulled: tuple[SlurmSshTransport, Path], workdir: Path
) -> None:
    transport, mirror = pulled
    assert (mirror / ".git" / "HEAD").exists()
    hub_config = (workdir / ".git" / "config").read_text()
    future = int(time.time()) + 1000
    (mirror / ".git" / "config").write_text("[core]\n\tfsmonitor = planted\n")
    os.utime(mirror / ".git" / "config", (future, future))
    (mirror / ".git" / "planted").write_text("planted")
    (mirror / "out.txt").write_text("mirror output")

    await transport.collect(JOB_ID, str(workdir), None)

    assert (workdir / ".git" / "config").read_text() == hub_config
    assert not (workdir / ".git" / "planted").exists()
    assert (workdir / "out.txt").read_text() == "mirror output"


async def test_collect_dereferences_a_mirror_symlink_with_its_own_mtime(
    pulled: tuple[SlurmSshTransport, Path], workdir: Path
) -> None:
    transport, mirror = pulled
    target = mirror / "cache_store" / "blob"
    target.parent.mkdir(parents=True)
    target.write_text("cached content")
    now = int(time.time())
    os.utime(target, (now, now))
    link = mirror / "results" / "cached.nc"
    link.parent.mkdir(parents=True)
    link.symlink_to(target)
    link_mtime = now - 5000
    os.utime(link, (link_mtime, link_mtime), follow_symlinks=False)

    await transport.collect(JOB_ID, str(workdir), None)

    hub_file = workdir / "results" / "cached.nc"
    assert hub_file.is_file()
    assert not hub_file.is_symlink()
    assert hub_file.read_text() == "cached content"
    assert int(hub_file.stat().st_mtime) == link_mtime


async def test_restore_symlink_mtimes_skips_a_file_behind_an_outside_symlink(
    pulled: tuple[SlurmSshTransport, Path], workdir: Path, tmp_path: Path
) -> None:
    transport, mirror = pulled
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "x.nc"
    victim.write_text("victim")
    os.utime(victim, (1000, 1000))
    (workdir / "d").symlink_to(outside)
    referent = mirror / "store" / "blob"
    referent.parent.mkdir()
    referent.write_text("data")
    link = mirror / "d" / "x.nc"
    link.parent.mkdir()
    link.symlink_to(referent)
    os.utime(link, (5000, 5000), follow_symlinks=False)

    # rsync would replace the hub symlink with a real directory, so the
    # guard is driven directly with the file itemized as written.
    await transport._restore_symlink_mtimes(str(mirror), str(workdir), {"d/x.nc"}, ())

    assert victim.read_text() == "victim"
    assert int(victim.stat().st_mtime) == 1000


async def test_collect_leaves_a_hub_only_file_untouched(
    pulled: tuple[SlurmSshTransport, Path], workdir: Path
) -> None:
    transport, _mirror = pulled
    (workdir / "notes.txt").write_text("hub only")

    await transport.collect(JOB_ID, str(workdir), None)

    assert (workdir / "notes.txt").read_text() == "hub only"


async def test_collect_is_a_noop_without_run_sh(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> None:
    transport = make_transport()

    result = await transport.collect("never-created", str(workdir), None)

    assert result.skipped_paths == []


async def test_collect_transport_failure_raises_and_leaves_the_hub_unchanged(
    pulled: tuple[SlurmSshTransport, Path],
    workdir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport, _mirror = pulled
    (workdir / "notes.txt").write_text("before")
    failing = tmp_path / "failing-ssh"
    failing.mkdir()
    (failing / "ssh").write_text(
        "#!/bin/bash\necho 'Host key verification failed.' >&2\nexit 255\n"
    )
    (failing / "ssh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{failing}:{os.environ['PATH']}")

    with pytest.raises(TransportError):
        await transport.collect(JOB_ID, str(workdir), None)

    assert (workdir / "notes.txt").read_text() == "before"


async def test_read_workdir_tail_reads_the_mirror_path_and_none_outside_it(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> None:
    transport = make_transport()
    mirror = Path(await transport.mirror(str(workdir)))
    (mirror / "logs").mkdir(parents=True)
    (mirror / "logs" / "x.log").write_text("0123456789")

    assert await transport.read_workdir_tail(str(workdir), "logs/x.log", 4) == "6789"
    assert await transport.read_workdir_tail(str(workdir), "logs/none.log", 4) is None
    assert await transport.read_workdir_tail(str(workdir), "../x.log", 4) is None
    assert await transport.read_workdir_tail(str(workdir), "/etc/hosts", 4) is None


async def test_workdir_relative_maps_a_symlink_resolved_mirror_prefix(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> None:
    transport = make_transport()
    basename = Path(await transport.mirror(str(workdir))).name

    assert (
        await transport.workdir_relative(
            str(workdir), f"/beegfs/scratch/u/{basename}/logs/x.log"
        )
        == "logs/x.log"
    )
    assert await transport.workdir_relative(str(workdir), "logs/x.log") == "logs/x.log"


async def test_workdir_relative_ignores_a_lookalike_directory_name(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> None:
    transport = make_transport()
    lookalike = f"{workdir.name}-1a2b3c4d"

    assert (await transport.mirror(str(workdir))).rsplit("/", 1)[1] != lookalike
    assert (
        await transport.workdir_relative(str(workdir), f"/x/{lookalike}/logs/x.log")
        is None
    )


# --- store links -------------------------------------------------------------


def _link_patterns(_workdir: str) -> list[str]:
    return ["/resources/x.nc"]


async def test_push_keeps_the_mirrors_file_under_a_hub_store_link(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> None:
    transport = make_transport(links=_link_patterns)
    mirror = Path(await transport.mirror(str(workdir)))
    (mirror / "resources").mkdir(parents=True)
    (mirror / "resources" / "x.nc").write_bytes(b"real bytes")
    (workdir / "resources").mkdir()
    (workdir / "store-object").write_bytes(b"hub bytes")
    (workdir / "resources" / "x.nc").symlink_to(workdir / "store-object")

    await transport.stage(JOB_ID, str(workdir), JobCreate(workdir_path=str(workdir)))

    assert (mirror / "resources" / "x.nc").read_bytes() == b"real bytes"
    assert not (mirror / "resources" / "x.nc").is_symlink()


async def test_collect_leaves_a_hub_store_link_a_symlink(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path, tmp_path: Path
) -> None:
    transport = make_transport(links=_link_patterns)
    await transport.stage(JOB_ID, str(workdir), JobCreate(workdir_path=str(workdir)))
    mirror = Path(await transport.mirror(str(workdir)))
    _rctl(str(mirror)).mkdir(parents=True, exist_ok=True)
    (_rctl(str(mirror)) / control.RUN_SCRIPT).write_text("#!/bin/bash\n")
    obj = tmp_path / "store-object"
    obj.write_bytes(b"old")
    (workdir / "resources").mkdir()
    link = workdir / "resources" / "x.nc"
    link.symlink_to(obj)
    (mirror / "resources").mkdir(parents=True)
    (mirror / "resources" / "x.nc").write_bytes(b"newer on the mirror")
    future = time.time() + 1000
    os.utime(mirror / "resources" / "x.nc", (future, future))

    await transport.collect(JOB_ID, str(workdir), None)

    assert link.is_symlink()
    assert obj.read_bytes() == b"old"


async def test_push_sends_a_link_outside_the_fill_set_as_its_content(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path, tmp_path: Path
) -> None:
    transport = make_transport(
        links=lambda _w: ["/up.csv", "/fill.nc"],
        push_links=lambda _w: ["/fill.nc"],
    )
    mirror = Path(await transport.mirror(str(workdir)))
    mirror.mkdir(parents=True, exist_ok=True)
    (mirror / "fill.nc").write_bytes(b"cluster bytes")
    obj = tmp_path / "store-object"
    obj.write_bytes(b"uploaded")
    (workdir / "up.csv").symlink_to(obj)
    (workdir / "fill.nc").symlink_to(obj)

    await transport.stage(JOB_ID, str(workdir), JobCreate(workdir_path=str(workdir)))

    assert (mirror / "up.csv").read_bytes() == b"uploaded"
    assert not (mirror / "up.csv").is_symlink()
    assert (mirror / "fill.nc").read_bytes() == b"cluster bytes"


async def test_push_keeps_a_relative_link_as_a_link(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> None:
    transport = make_transport()
    mirror = Path(await transport.mirror(str(workdir)))
    (workdir / "real.txt").write_text("x")
    (workdir / "rel").symlink_to("real.txt")

    await transport.stage(JOB_ID, str(workdir), JobCreate(workdir_path=str(workdir)))

    assert (mirror / "rel").is_symlink()


@needs_gnu_rsync
async def test_push_survives_a_dangling_absolute_link(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path, tmp_path: Path
) -> None:
    transport = make_transport()
    mirror = Path(await transport.mirror(str(workdir)))
    (workdir / "kept.txt").write_text("x")
    (workdir / "sub").mkdir()
    (workdir / "sub" / "gone.nc").symlink_to(tmp_path / "missing-store-object")

    await transport.stage(JOB_ID, str(workdir), JobCreate(workdir_path=str(workdir)))

    assert (mirror / "kept.txt").read_text() == "x"
    assert not (mirror / "sub" / "gone.nc").exists()
    assert not (mirror / "sub" / "gone.nc").is_symlink()


@needs_gnu_rsync
async def test_regenerated_mirror_file_survives_the_stage_after_its_link_is_evicted(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> None:
    # Collect skipped the stale link, index then evicted it: the hub has no
    # out.nc and only the mirror holds the regenerated file, under a retrieved root.
    transport = make_transport(
        rules=lambda _w: MirrorRules(retrieved_roots=("/resources",)),
        links=lambda _w: [],
        push_links=lambda _w: [],
    )
    mirror = Path(await transport.mirror(str(workdir)))
    (mirror / "resources").mkdir(parents=True)
    (mirror / "resources" / "out.nc").write_bytes(b"regenerated")
    (workdir / "resources").mkdir()
    assert not (workdir / "resources" / "out.nc").exists()

    await transport.stage(JOB_ID, str(workdir), JobCreate(workdir_path=str(workdir)))

    assert (mirror / "resources" / "out.nc").read_bytes() == b"regenerated"


def test_dangling_patterns_cover_nested_wildcard_and_dir_links(tmp_path: Path) -> None:
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "gone.nc").symlink_to(tmp_path / "missing")
    (tmp_path / "w[1].nc").symlink_to(tmp_path / "missing")
    (tmp_path / "dir").symlink_to(tmp_path / "missing-dir", target_is_directory=True)
    (tmp_path / "ok.nc").symlink_to(tmp_path / "sub")

    got = _dangling_link_patterns(str(tmp_path))

    assert sorted(got) == ["/dir", "/sub/gone.nc", "/w\\[1].nc"]


def test_dangling_patterns_do_not_enter_git_or_skipped_dirs(tmp_path: Path) -> None:
    for name in (".git", "skipped", "cache"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "gone").symlink_to(tmp_path / "missing")

    got = _dangling_link_patterns(str(tmp_path), skip=["/skipped"], excludes=["cache"])

    assert got == []


def test_dangling_patterns_keep_a_relative_link_inside_the_tree(tmp_path: Path) -> None:
    (tmp_path / "rel").symlink_to("later.txt")
    (tmp_path / "out").symlink_to("../elsewhere")

    assert _dangling_link_patterns(str(tmp_path)) == ["/out"]

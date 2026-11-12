"""`HubMirror`: the identity mirror of a run that executes at the hub."""

from pathlib import Path

import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.services.runs.compute.mirror import HubMirror
from runner.contentstore import DirectoryStore
from runner.mirrorfiles import FetchRequest

WORKDIR = "/srv/work/run1"


async def test_collect_is_empty() -> None:
    result = await HubMirror().collect("job-1", WORKDIR, ["results"])

    assert result.skipped_paths == []


async def test_workdir_relative_is_relative_to_the_workdir() -> None:
    assert await HubMirror().workdir_relative(WORKDIR, "results/out.nc") == (
        "results/out.nc"
    )


@pytest.mark.parametrize("path", ["../other/x", "/etc/passwd"], ids=["dotdot", "abs"])
async def test_workdir_relative_refuses_a_path_outside_the_workdir(path: str) -> None:
    assert await HubMirror().workdir_relative(WORKDIR, path) is None


async def test_workdir_relative_rejects_a_relative_workdir() -> None:
    with pytest.raises(UnprocessableError):
        await HubMirror().workdir_relative("rel/dir", "x")


async def test_hub_mirror_shares_storage_and_its_mirror_verbs_are_no_ops(
    tmp_path: Path,
) -> None:
    mirror = HubMirror()
    store = DirectoryStore(tmp_path / "store")

    assert mirror.shares_storage is True
    assert await mirror.index(WORKDIR, hash_budget=1.0) == []
    assert (
        await mirror.fetch(WORKDIR, [FetchRequest(path="a", hash=None, size=1)], store)
        == []
    )

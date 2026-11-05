"""`HubMirror`: the identity mirror of a run that executes at the hub."""

import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.services.runs.compute.mirror import HubMirror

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

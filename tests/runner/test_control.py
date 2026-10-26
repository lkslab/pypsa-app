from __future__ import annotations

from pathlib import PurePosixPath

import pytest

from runner.control import (
    APP_DIR,
    RUNS_DIR,
    contained_path,
    control_dir,
    control_file,
    split_app_path,
    validate_job_id,
)


class TestValidateJobId:
    @pytest.mark.parametrize(
        "job_id",
        ["abc", "abc123", "abc-123.def_456", "a" * 128],
    )
    def test_accepts_valid_ids(self, job_id):
        assert validate_job_id(job_id) == job_id

    @pytest.mark.parametrize(
        "job_id",
        [
            "",
            "a/b",
            "../abc",
            "abc/../def",
            "a" * 129,
            "-abc",
            ".abc",
            "abc\n",
        ],
    )
    def test_rejects_invalid_ids(self, job_id):
        with pytest.raises(ValueError, match="invalid job id"):
            validate_job_id(job_id)


class TestControlDir:
    def test_nests_under_app_dir_and_runs_dir(self):
        result = control_dir("/work/project", "job-1")
        assert result == PurePosixPath(f"/work/project/{APP_DIR}/{RUNS_DIR}/job-1")

    def test_returns_pure_posix_path(self):
        assert isinstance(control_dir("/work/project", "job-1"), PurePosixPath)

    @pytest.mark.parametrize("job_id", ["", "a/b", "..", "a" * 129])
    def test_rejects_invalid_job_ids(self, job_id):
        with pytest.raises(ValueError, match="invalid job id"):
            control_dir("/work/project", job_id)


class TestControlFile:
    def test_appends_name_to_control_dir(self):
        result = control_file("/work/project", "job-1", "run.sh")
        assert result == control_dir("/work/project", "job-1") / "run.sh"

    def test_rejects_invalid_job_id(self):
        with pytest.raises(ValueError, match="invalid job id"):
            control_file("/work/project", "a/b", "run.sh")


class TestSplitAppPath:
    def test_splits_at_the_app_dir(self):
        assert split_app_path(
            "/home/u/.pypsa-app/projects/x/.pypsa-app/runs/j/run.sh"
        ) == ("/home/u/.pypsa-app/projects/x", ".pypsa-app/runs/j/run.sh")

    def test_a_workdir_itself_is_none(self):
        assert split_app_path("/work/project") is None

    def test_the_app_dir_alone_splits_to_an_empty_rel_tail(self):
        assert split_app_path("/work/.pypsa-app") == ("/work", ".pypsa-app")

    def test_a_lookalike_segment_is_not_a_split(self):
        assert split_app_path("/work/x.pypsa-app/y") is None


class TestContainedPath:
    def test_resolves_inside_the_root(self):
        assert contained_path("/r", "a/b") == "/r/a/b"

    def test_escape_is_none(self):
        assert contained_path("/r", "../x") is None
        assert contained_path("/r", "/etc/passwd") is None

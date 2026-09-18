"""`JobCreate`'s validation, the launcher's one client-facing request body."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from snakedispatch.models import JobCreate


class TestJobCreate:
    def test_accepts_a_minimal_spec(self) -> None:
        spec = JobCreate(workdir_path="/abs/path")
        assert spec.workdir_path == "/abs/path"
        assert spec.configfile is None
        assert spec.snakemake_args is None
        assert spec.extra_files is None
        assert spec.cache is True

    def test_cache_can_be_opted_out(self) -> None:
        spec = JobCreate(workdir_path="/abs/path", cache=False)
        assert spec.cache is False

    def test_rejects_relative_workdir_path(self) -> None:
        with pytest.raises(ValidationError, match="absolute"):
            JobCreate(workdir_path="relative/path")

    def test_rejects_dotdot_in_configfile(self) -> None:
        with pytest.raises(ValidationError, match=r"\.\."):
            JobCreate(workdir_path="/abs", configfile="../escape/config.yaml")

    def test_accepts_a_safe_configfile(self) -> None:
        spec = JobCreate(workdir_path="/abs", configfile="config/test.yaml")
        assert spec.configfile == "config/test.yaml"

    def test_rejects_dotdot_in_extra_files_key(self) -> None:
        with pytest.raises(ValidationError, match="safe relative path"):
            JobCreate(workdir_path="/abs", extra_files={"../escape.txt": "content"})

    def test_rejects_absolute_extra_files_key(self) -> None:
        with pytest.raises(ValidationError, match="safe relative path"):
            JobCreate(workdir_path="/abs", extra_files={"/etc/passwd": "content"})

    def test_accepts_safe_extra_files_keys(self) -> None:
        spec = JobCreate(
            workdir_path="/abs", extra_files={"config/local.yaml": "a: 1\n"}
        )
        assert spec.extra_files == {"config/local.yaml": "a: 1\n"}

    def test_rejects_unknown_fields(self) -> None:
        with pytest.raises(ValidationError, match="workflow"):
            JobCreate(workdir_path="/abs", workflow="https://example.com/repo.git")

"""`JobCreate`'s validation, the launcher's one client-facing request body."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from snakedispatch.models import (
    RUN_VM_HEADROOM_BASE_MIB,
    RUN_VM_HEADROOM_PER_SLOT_MIB,
    HealthResponse,
    JobCreate,
    vm_headroom_mib,
)


class TestJobCreate:
    def test_accepts_a_minimal_spec(self) -> None:
        spec = JobCreate(workdir_path="/abs/path")
        assert spec.workdir_path == "/abs/path"
        assert spec.configfile is None
        assert spec.snakemake_args is None
        assert spec.extra_files is None
        assert spec.max_duration_seconds is None

    def test_rejects_zero_max_duration_seconds(self) -> None:
        with pytest.raises(ValidationError):
            JobCreate(workdir_path="/abs/path", max_duration_seconds=0)

    def test_accepts_a_positive_max_duration_seconds(self) -> None:
        spec = JobCreate(workdir_path="/abs/path", max_duration_seconds=3600)
        assert spec.max_duration_seconds == 3600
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


class TestVmHeadroomMib:
    def test_one_slot_is_the_base_plus_one_increment(self) -> None:
        assert (
            vm_headroom_mib(1)
            == RUN_VM_HEADROOM_BASE_MIB + RUN_VM_HEADROOM_PER_SLOT_MIB
        )

    def test_two_slots_adds_a_second_increment(self) -> None:
        assert (
            vm_headroom_mib(2)
            == RUN_VM_HEADROOM_BASE_MIB + 2 * RUN_VM_HEADROOM_PER_SLOT_MIB
        )

    def test_constants_match_the_epic_defaults(self) -> None:
        assert RUN_VM_HEADROOM_BASE_MIB == 2048
        assert RUN_VM_HEADROOM_PER_SLOT_MIB == 512


class TestHealthResponseVmFields:
    def test_vm_fields_default_to_none(self) -> None:
        result = HealthResponse(status="ok", transport=True, runtime="unsafe-process")
        assert result.vm_cpus is None
        assert result.vm_memory_mib is None
        assert result.max_vms is None
        assert result.host_memory_mib is None

    def test_vm_fields_can_be_set(self) -> None:
        result = HealthResponse(
            status="ok",
            transport=True,
            runtime="microvm",
            vm_cpus=4,
            vm_memory_mib=8192,
            max_vms=1,
            host_memory_mib=16384,
        )
        assert result.vm_cpus == 4
        assert result.vm_memory_mib == 8192
        assert result.max_vms == 1
        assert result.host_memory_mib == 16384

"""Pydantic models for a job's request and status shapes.

Every response is built fresh from the control directory on disk
(`backend.py`). There is no persisted job record anywhere in this process,
so these models carry no timestamps or counters beyond what a control
directory itself holds.
"""

from __future__ import annotations

import re
from pathlib import PurePath, PurePosixPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from runner.control import (
    Stream,  # noqa: TC001 pydantic resolves this annotation at runtime, not just for type-checking
)

# runner's own run VM sizing headroom, kept apart from whatever the run
# itself needs. A flat base plus one increment per slot runner may hold
# open at once, so the host always has memory left for the scheduler, the
# guest agent and every other concurrent VM's own share of headroom.
RUN_VM_HEADROOM_BASE_MIB = 2048
RUN_VM_HEADROOM_PER_SLOT_MIB = 512


def vm_headroom_mib(slots: int) -> int:
    """Memory in MiB to reserve for the host, given `slots` concurrent run VMs."""
    return RUN_VM_HEADROOM_BASE_MIB + RUN_VM_HEADROOM_PER_SLOT_MIB * slots


_HOST_RE = re.compile(r"[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?(:[0-9]{1,5})?")


class SiteStore(BaseModel):
    """What the cluster's site step needs of the project: its id and path patterns."""

    model_config = ConfigDict(extra="forbid")

    project_id: str
    exclude: list[str] = []
    lazy: list[str] = []


class JobCreate(BaseModel):
    """One run's launch parameters, handed to `ShellBackend.create`."""

    model_config = ConfigDict(extra="forbid")

    workdir_path: str
    configfile: str | None = None
    snakemake_args: list[str] | None = None
    max_duration_seconds: int | None = Field(default=None, ge=1)
    # Workflow-declared cache patterns a mirroring transport's push must protect.
    keep: list[str] = []
    # host[:port] of the shared store the run's plugin talks to, empty for none.
    store_host: str = ""
    # The run's bearer token for pointer writes, written to a private control file.
    store_token: str | None = None
    # Set when a bucket backs the project: the cluster materialises before the
    # run and proposes its outputs after it, instead of a mirror push and pull.
    site_store: SiteStore | None = None

    @field_validator("store_host")
    @classmethod
    def _validate_store_host(cls, v: str) -> str:
        if v and not _HOST_RE.fullmatch(v):
            msg = f"store_host must be host[:port]: {v!r}"
            raise ValueError(msg)
        return v

    @field_validator("workdir_path")
    @classmethod
    def _validate_workdir_path(cls, v: str) -> str:
        if not PurePath(v).is_absolute():
            msg = "workdir_path must be an absolute path"
            raise ValueError(msg)
        return v

    @field_validator("configfile")
    @classmethod
    def _validate_configfile(cls, v: str | None) -> str | None:
        if v is not None and ".." in PurePosixPath(v).parts:
            msg = f"configfile must not contain '..': {v}"
            raise ValueError(msg)
        return v


Runtime = Literal["microvm", "disabled", "unsafe-process", "slurm"]

JobState = Literal["queued", "running", "exited"]


class JobStatusResponse(BaseModel):
    """One run's current state, derived entirely from its control directory."""

    job_id: str
    state: JobState
    exit_code: int | None = None
    reason: str | None = None
    git_sha: str | None = None
    git_dirty: bool | None = None


class TailResponse(BaseModel):
    """One chunk of a run's console or events stream."""

    stream: Stream
    offset: int
    next_offset: int
    data: str
    exited: bool


class ViewRootStatus(BaseModel):
    """One view root's startup check: `ok`, or `detail` naming what failed."""

    name: Literal["store", "snakemake_cache"]
    path: str
    ok: bool
    detail: str | None = None


class UsageSample(BaseModel):
    """A job's cumulative consumption so far, `watermark` growing with it.

    Samples are cumulative per `job_id`, so a consumer stores only the part above
    the highest watermark it has seen.
    """

    job_id: str
    unit: Literal["core_second"]
    quantity: float
    watermark: float


class HealthResponse(BaseModel):
    """Backend-level health: transport reachability plus the configured runtime.

    `vm_cpus`, `vm_memory_mib`, `max_vms`, `host_memory_mib` and `view_roots` are
    only filled when `runtime` is `microvm`. Every other runtime leaves all five
    (and `image_digest`/`kvm_available`) as `None`. `detail` carries the
    failing step's own message when `status` is `degraded`.
    """

    status: Literal["ok", "degraded"]
    transport: bool
    runtime: Runtime
    detail: str | None = None
    image_digest: str | None = None
    kvm_available: bool | None = None
    vm_cpus: int | None = None
    vm_memory_mib: int | None = None
    max_vms: int | None = None
    host_memory_mib: int | None = None
    view_roots: list[ViewRootStatus] | None = None

"""runner's one config model.

`RunnerConfig` is a plain `pydantic.BaseModel`: the app builds one from its
own `Settings` fields (see `compute/local.py`'s `runner_config_from_settings`),
so the library carries no env or YAML loading of its own. Every VM host
knob (image, sizing, shared caches) lives on `vm`, a `runner.settings.VmSettings`
instance the app builds from its own `VM_*` env, not duplicated here.
"""

from __future__ import annotations

from pathlib import PurePosixPath

from pydantic import BaseModel, Field, model_validator

from runner.models import (
    Runtime,  # noqa: TC001 pydantic resolves this annotation at runtime
)
from runner.pixi import (
    PixiLayout,  # noqa: TC001 pydantic resolves this annotation at runtime
)
from runner.settings import (
    VmSettings,  # noqa: TC001 pydantic resolves this annotation at runtime
)

DEFAULT_SNAKEMAKE_ARGS: list[str] = ["--cores", "all", "--keep-going"]


class RunnerConfig(BaseModel):
    """runner's whole configuration surface."""

    local_runtime: Runtime = Field(
        default="disabled",
        description=(
            "The confinement a run executes under: 'disabled' refuses to "
            "launch runs at all, 'unsafe-process' runs them unconfined on "
            "this machine, 'microvm' runs them in an ephemeral microVM."
        ),
    )
    pixi_path: str = Field(default="pixi", description="Path to the `pixi` binary.")
    default_snakemake_args: list[str] = Field(
        default=[],
        description="Snakemake CLI args prepended to every run's own args.",
    )
    launch_timeout: float = Field(
        default=10.0,
        description=(
            "Seconds a launched run counts as queued while its pid file "
            "may still appear."
        ),
    )
    heartbeat_interval: int = Field(
        default=5,
        ge=1,
        le=30,
        description="Seconds between the wrapper's heartbeat touches.",
    )
    cache_dir: str | None = Field(
        default=None,
        description=(
            "Absolute path to Snakemake's shared output cache and local "
            "storage prefix. Unset disables the shared cache."
        ),
    )
    max_vms: int = Field(
        default=1,
        ge=1,
        description="Maximum number of run VMs this backend may hold open at once.",
    )
    vm: VmSettings | None = Field(
        default=None,
        description=(
            "VM host configuration. Required, with vm.image set, when "
            "local_runtime is 'microvm'."
        ),
    )
    pixi: PixiLayout | None = Field(
        default=None,
        description=(
            "Where the pixi package cache and shared environments live. "
            "Required when local_runtime is 'microvm'."
        ),
    )

    @model_validator(mode="after")
    def _require_cache_dir_absolute(self) -> RunnerConfig:
        if (
            self.cache_dir is not None
            and not PurePosixPath(self.cache_dir).is_absolute()
        ):
            msg = "cache_dir must be an absolute path"
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _reject_slurm_as_local_runtime(self) -> RunnerConfig:
        if self.local_runtime == "slurm":
            msg = (
                "local_runtime cannot be 'slurm': slurm-ssh is a compute "
                "backend, not a runner runtime"
            )
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _require_vm_for_microvm_runtime(self) -> RunnerConfig:
        if self.local_runtime != "microvm":
            return self
        if self.vm is None:
            msg = "vm is required when local_runtime is 'microvm'"
            raise ValueError(msg)
        if self.vm.image is None:
            msg = "image is required when local_runtime is 'microvm'"
            raise ValueError(msg)
        if self.pixi is None:
            msg = "pixi is required when local_runtime is 'microvm'"
            raise ValueError(msg)
        return self

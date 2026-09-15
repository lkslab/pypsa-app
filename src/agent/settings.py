"""The agent service's own environment configuration.

Separate from `pypsa_app.backend.settings.Settings`: the agent runs as its own
process/image with its own env surface, `AGENT_`-prefixed throughout.
"""

from typing import Self

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from agent.runtime import Runtime

_CATEGORY = "Agent service"


class AgentSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="AGENT_",
        case_sensitive=False,
        extra="ignore",
        env_ignore_empty=True,
    )

    exec_runtime: Runtime = Field(
        default="disabled",
        description=(
            "Runtime tool calls execute under: microvm sandboxes each call in "
            "a libkrun microVM, unsafe-process runs it unsandboxed on the "
            "host, disabled refuses every tool call."
        ),
        json_schema_extra={"category": _CATEGORY},
    )
    sandbox_image: str | None = Field(
        default=None,
        description=(
            "Registry reference or saved tarball of the tool-call sandbox "
            "image. Required when exec_runtime is microvm."
        ),
        json_schema_extra={"category": _CATEGORY},
    )
    sandbox_cpus: int = Field(
        default=2,
        ge=1,
        description="vCPUs allotted to each tool-call sandbox.",
        json_schema_extra={"category": _CATEGORY},
    )
    sandbox_memory_mib: int = Field(
        default=4096,
        ge=1,
        description="Memory in MiB allotted to each tool-call sandbox.",
        json_schema_extra={"category": _CATEGORY},
    )
    sandbox_rootfs_mib: int = Field(
        default=2048,
        ge=1,
        description="Root filesystem size in MiB for each tool-call sandbox.",
        json_schema_extra={"category": _CATEGORY},
    )
    sandbox_workdir_quota_mib: int = Field(
        default=204800,
        ge=1,
        description="Quota in MiB for the project workdir mounted into each sandbox.",
        json_schema_extra={"category": _CATEGORY},
    )
    sandbox_max_vms: int = Field(
        default=4,
        ge=1,
        description="Global cap on concurrently running tool-call sandboxes.",
        json_schema_extra={"category": _CATEGORY},
    )
    sandbox_max_vms_per_user: int = Field(
        default=2,
        ge=1,
        description="Per-user cap on concurrently running tool-call sandboxes.",
        json_schema_extra={"category": _CATEGORY},
    )
    sandbox_admission_wait: float = Field(
        default=30.0,
        ge=0,
        description=(
            "Seconds a tool call waits for a free sandbox admission slot "
            "before failing."
        ),
        json_schema_extra={"category": _CATEGORY},
    )

    @model_validator(mode="after")
    def _microvm_requires_image(self) -> Self:
        if self.exec_runtime == "microvm" and not self.sandbox_image:
            msg = "AGENT_SANDBOX_IMAGE is required when AGENT_EXEC_RUNTIME=microvm"
            raise ValueError(msg)
        return self

"""The agent service's own environment configuration.

Separate from `pypsa_app.backend.settings.Settings`: the agent runs as its own
process/image with its own env surface, `AGENT_`-prefixed throughout. Every
VM host setting (image, sizing, caches) lives on `runner.settings.VmSettings`
instead: `agent/main.py` builds both and hands them to `build_runtime`.
"""

from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

_CATEGORY = "Agent service"


class AgentSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="AGENT_",
        case_sensitive=False,
        extra="ignore",
        env_ignore_empty=True,
    )

    exec_runtime: Literal["microvm", "disabled", "unsafe-process"] = Field(
        default="disabled",
        description=(
            "Runtime tool calls execute under: microvm confines each call to "
            "a libkrun microVM, unsafe-process runs it unconfined on the "
            "host, disabled refuses every tool call. While a run is live on the "
            "project, microvm mounts the workdir read-only; unsafe-process "
            "refuses code execution outright and checks file-tool write "
            "paths itself."
        ),
        json_schema_extra={"category": _CATEGORY},
    )
    vm_max_vms: int = Field(
        default=4,
        ge=1,
        description="Global cap on concurrently running tool-call VMs.",
        json_schema_extra={"category": _CATEGORY},
    )
    vm_max_vms_per_user: int = Field(
        default=2,
        ge=1,
        description="Per-user cap on concurrently running tool-call VMs.",
        json_schema_extra={"category": _CATEGORY},
    )
    vm_admission_wait: float = Field(
        default=30.0,
        ge=0,
        description=(
            "Seconds a tool call waits for a free VM admission slot before failing."
        ),
        json_schema_extra={"category": _CATEGORY},
    )
    parent_pid: int | None = Field(
        default=None,
        description=(
            "Pid of the process that spawned the agent. Once set, the agent "
            "exits when its parent changes, so it never outlives the api."
        ),
        json_schema_extra={"category": _CATEGORY},
    )
    drain_grace: float = Field(
        default=25.0,
        ge=0,
        description=(
            "Seconds a shutting-down agent waits for in-flight turns to finish "
            "before cancelling them, which must fit inside the container's stop "
            "grace period."
        ),
        json_schema_extra={"category": _CATEGORY},
    )

"""The agent service's own environment configuration.

Separate from `pypsa_app.backend.settings.Settings`: the agent runs as its own
process/image with its own env surface, `AGENT_`-prefixed throughout. VM host
settings belong to the exec host; the agent only holds its URL and secret.
"""

from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_CATEGORY = "Agent service"


class AgentSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="AGENT_",
        case_sensitive=False,
        extra="ignore",
        env_ignore_empty=True,
    )

    exec_runtime: Literal["unsafe-process", "disabled"] = Field(
        default="disabled",
        description=(
            "Local mode's in-process runtime for tool calls: unsafe-process "
            "runs them unconfined on the host, disabled refuses every one. "
            "Ignored when AGENT_EXEC_HOST_URL is set, since the exec host "
            "then runs the calls."
        ),
        json_schema_extra={"category": _CATEGORY},
    )
    exec_host_url: str | None = Field(
        default=None,
        description=(
            "Base URL of the exec host the agent runs tool calls on in server "
            "mode. Requires AGENT_EXEC_HOST_SECRET."
        ),
        json_schema_extra={"category": _CATEGORY},
    )
    exec_host_secret: SecretStr | None = Field(
        default=None,
        description=(
            "Bearer secret for the exec host. Required with AGENT_EXEC_HOST_URL."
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

    @model_validator(mode="after")
    def _exec_host_url_and_secret_go_together(self) -> "AgentSettings":
        if (self.exec_host_url is None) != (self.exec_host_secret is None):
            msg = "AGENT_EXEC_HOST_URL and AGENT_EXEC_HOST_SECRET must be set together"
            raise ValueError(msg)
        return self

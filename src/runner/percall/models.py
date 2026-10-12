"""Wire models for per-call execution: the exec limits, a project's network
records and the project payload a call runs against."""

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class ExecConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    python: str
    timeout: int
    output_cap: int
    default_repo_url: str
    dryrun_timeout: int
    report_run_timeout: int


class ProjectNetworkInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    name: str
    record_path: str


class ExecProject(BaseModel):
    """The project fields per-call execution needs: where to run and which
    network records to mount."""

    model_config = ConfigDict(extra="forbid")

    project_id: str
    workdir: str
    networks: list[ProjectNetworkInfo] = Field(default_factory=list)
    # The run live on the project when this was built (turn start, figure or
    # report job); its presence makes the workdir mount read-only.
    live_run_id: str | None = None

    def record_paths(self) -> list[Path]:
        """The project's network records, as host paths for a VM's
        read-only mounts (`runner.percall.vm.tool_volumes`)."""
        return [Path(n.record_path) for n in self.networks]

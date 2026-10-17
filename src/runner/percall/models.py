"""Wire models for per-call execution: the exec limits, a project's network
records and the project payload a call runs against."""

from pydantic import BaseModel, ConfigDict, Field

from runner.percall.policy import MountPolicy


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

    def policy(self, *, workdir_readonly: bool) -> MountPolicy:
        """The mount policy for a call on this project: the network records
        read-only, the workdir read-only while a run is live."""
        return MountPolicy(
            readonly_paths=[n.record_path for n in self.networks],
            workdir_readonly=workdir_readonly,
        )

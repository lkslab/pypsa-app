"""Models for per-call execution: exec limits, records and the project payload."""

import posixpath

from pydantic import BaseModel, ConfigDict, Field

from runner.calls.policy import MountPolicy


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


class ExecProject(BaseModel):
    """The project fields a call needs: where to run and which records to mount."""

    model_config = ConfigDict(extra="forbid")

    project_id: str
    workdir: str
    networks: list[ProjectNetworkInfo] = Field(default_factory=list)

    def policy(self, *, workdir_readonly: bool) -> MountPolicy:
        """The mount policy for a call, record paths joined onto the workdir."""
        return MountPolicy(
            readonly_paths=tuple(
                posixpath.join(self.workdir, n.path) for n in self.networks
            ),
            workdir_readonly=workdir_readonly,
        )

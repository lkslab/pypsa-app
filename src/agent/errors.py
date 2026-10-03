"""The codes a back-channel refusal carries when its status alone is ambiguous.

A leaf module, stdlib only, so any agent module can import it without cycling
through `agent.contract`, which is how the backend reaches it.
"""

from enum import StrEnum


class ErrorCode(StrEnum):
    """A refusal the agent branches on, sent as `code` beside `detail`."""

    WORKFLOW_NOT_READY = "workflow_not_ready"
    WORKFLOW_READY = "workflow_ready"
    REPORT_CONFLICT = "report_conflict"
    RUN_IN_PROGRESS = "run_in_progress"

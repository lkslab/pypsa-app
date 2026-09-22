"""Agent-session errors shared across modules that would otherwise cycle.

`SubagentSessionError` is raised by both `session.py` (a subagent's own
child session is read-only) and `session_report.py` (it never creates a
report of its own); `session.py` imports `monitors`, which imports `bundle`,
which imports `artifacts`, which imports `session_report` -- so the error
lives here, with no imports of its own into that chain, instead of in either
module that would otherwise import the other.
"""

from pypsa_app.backend.errors import DomainError


class SubagentSessionError(DomainError):
    """Refused: a subagent's own child session is read-only outside the
    resume path that carries its monitor's outcome back to the parent, and
    never creates a report of its own."""

    status_code = 409

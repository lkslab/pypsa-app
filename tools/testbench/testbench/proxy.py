"""Pure folds from message rows to the runs/figures the console lists.

No app calls here: `session_runs`/`session_figures` only read the parts an
`AgentMessageResponse`-shaped row already carries. `status` is left `None` -
the caller (the runs route) fills it in from a per-run app fetch.
"""

from __future__ import annotations

from typing import Any

from testbench.schemas import SessionFigure, SessionRun


def _parts_of(row: dict[str, Any]) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = row.get("parts", {}).get("parts", [])
    return parts


def session_runs(messages: list[dict[str, Any]]) -> list[SessionRun]:
    """Every run-ref part across `messages`, tagged with its message id."""
    return [
        SessionRun(
            run_id=str(part["run_id"]),
            name=str(part.get("name", "")),
            message_id=str(row["id"]),
            status=None,
        )
        for row in messages
        for part in _parts_of(row)
        if part.get("type") == "run-ref"
    ]


def session_figures(
    messages: list[dict[str, Any]], *, app_url: str | None = None
) -> list[SessionFigure]:
    """Every figure across `messages`, tagged with its message id: a session
    figure (`figure` part, served through the console's own proxy route) or
    a project figure bundle (`custom-figure` part, an app-drawn chart the
    console only names and links into the app's figure gallery)."""
    figures: list[SessionFigure] = []
    for row in messages:
        for part in _parts_of(row):
            kind = part.get("type")
            if kind == "figure":
                figures.append(
                    SessionFigure(
                        figure_id=str(part["figure_id"]),
                        name=str(part.get("name", "")),
                        caption=str(part.get("caption", "")),
                        media_type=str(part.get("media_type", "")),
                        interactive_id=str(part.get("interactive_id", "")),
                        message_id=str(row["id"]),
                    )
                )
            elif kind == "custom-figure":
                project_id = part.get("project_id")
                href = (
                    f"{app_url}/projects/{project_id}/figures"
                    if app_url and project_id
                    else None
                )
                figures.append(
                    SessionFigure(
                        figure_id=str(part["figure_id"]),
                        name=str(part.get("title", "")),
                        caption="",
                        media_type="application/vnd.pypsa-app.figure+json",
                        interactive_id="",
                        message_id=str(row["id"]),
                        href=href,
                    )
                )
    return figures

"""Pure folds from message rows to the runs/charts the console lists.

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


def session_figures(messages: list[dict[str, Any]]) -> list[SessionFigure]:
    """Every unresolved `chart` and `chart-ref` part, tagged with its message id."""
    figures: list[SessionFigure] = []
    for row in messages:
        for part in _parts_of(row):
            kind = part.get("type")
            if kind == "chart":
                source = str(part.get("definition", {}).get("source", ""))
            elif kind == "chart-ref":
                source = "/".join(
                    str(part[key]) for key in ("scope_kind", "scope_id", "entry_id")
                )
            else:
                continue
            figures.append(
                SessionFigure(
                    kind=kind,
                    title=str(part.get("title", "")),
                    source=source,
                    message_id=str(row["id"]),
                )
            )
    return figures

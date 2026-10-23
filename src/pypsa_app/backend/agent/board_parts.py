"""The chat parts a board change adds to the assistant message: one
`chart-ref` card per entry, for the `show_plots` tool and the figure ranker
alike (lkslab/pypsa-app#495, #496)."""

from __future__ import annotations

from typing import Any

from pypsa_app.backend.schemas.agent import ChartRefPart
from pypsa_app.backend.services.agent.turn_sink import NewPart

__all__ = ["chart_ref_parts"]


def chart_ref_parts(content: dict[str, Any]) -> list[NewPart]:
    """The cards a `show_plots` result draws, none for an error result."""
    entries = content.get("entries")
    project_id = content.get("project_id")
    if not isinstance(entries, list) or project_id is None:
        return []
    return [
        NewPart(
            ChartRefPart.model_validate(
                {
                    "type": "chart-ref",
                    "project_id": project_id,
                    "scope_kind": entry["scope_kind"],
                    "scope_id": entry["scope_id"],
                    "entry_id": entry["entry_id"],
                    "title": entry["title"],
                    "gist": entry["gist"],
                }
            )
        )
        for entry in entries
        if isinstance(entry, dict)
    ]

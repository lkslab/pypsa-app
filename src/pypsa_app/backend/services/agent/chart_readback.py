"""Read back a chart's definition: a chat chart, a board figure or a report chart."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.models import AgentMessage
from pypsa_app.backend.schemas.agent import (
    AgentMessageParts,
    BoardChartRef,
    ChartPart,
    ChatChartRef,
    ReportChartRef,
)
from pypsa_app.backend.schemas.directive import (
    chart_directive,
    definition_from_attrs,
    definition_payload,
    parse_chart_directives,
)
from pypsa_app.backend.services import boards
from pypsa_app.backend.services.agent import turn_actions

if TYPE_CHECKING:
    import uuid
    from collections.abc import Mapping

    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.agent import ChartRef
    from pypsa_app.backend.schemas.charts import ChartDefinition
    from pypsa_app.backend.services.access.policy import Access

__all__ = ["read_chart_action"]


def _result(
    surface: str, definition: ChartDefinition, frame: Mapping[str, str]
) -> dict[str, Any]:
    return {
        "surface": surface,
        "definition": definition_payload(definition),
        "frame": dict(frame),
        "directive": chart_directive(definition, frame),
    }


def _chat_chart(db: Session, session_id: uuid.UUID, chart_id: str) -> ChartPart:
    """The newest chart part with `chart_id` in the session's active messages."""
    rows = db.scalars(
        select(AgentMessage)
        .where(AgentMessage.session_id == session_id, AgentMessage.active.is_(True))
        .order_by(AgentMessage.created_at.desc())
    )
    for row in rows:
        parts = AgentMessageParts.model_validate(row.parts or {}).parts
        for part in reversed(parts):
            if isinstance(part, ChartPart) and part.chart_id == chart_id:
                return part
    msg = (
        f"Chart {chart_id!r} is not in this chat. Use the definition from your own "
        "create_chart result from this turn."
    )
    raise NotFoundError(msg)


def _read_chat(db: Session, session_id: uuid.UUID, ref: ChatChartRef) -> dict[str, Any]:
    part = _chat_chart(db, session_id, ref.chart)
    return {
        **_result("chat", part.definition, {"title": part.title}),
        "chart": ref.chart,
    }


def _read_board(db: Session, access: Access, ref: BoardChartRef) -> dict[str, Any]:
    scope = ref.scope
    if ref.board == "map":
        scope = scope or str(access.project.id)
    elif scope is None:
        msg = f"A {ref.board} board needs a scope."
        raise UnprocessableError(msg)
    figure = boards.figure(db, access, ref.board, scope, ref.entry)
    frame = {"title": figure.title}
    if figure.gist:
        frame["caption"] = figure.gist
    return {
        **_result("board", figure.definition, frame),
        "entry_id": figure.entry_id,
        "origin": figure.origin,
        "board": ref.board,
        "scope": scope,
    }


def _read_report(
    db: Session, access: Access, focused: uuid.UUID | None, ref: ReportChartRef
) -> dict[str, Any]:
    report = turn_actions.target_report(db, access, ref.report, focused)
    markdown = report.markdown
    charts = parse_chart_directives(markdown)
    if ref.chart > len(charts):
        noun = "chart" if len(charts) == 1 else "charts"
        msg = (
            f"Report {report.slug!r} holds {len(charts)} {noun}; "
            f"chart {ref.chart} is out of range."
        )
        raise UnprocessableError(msg)
    leaf = charts[ref.chart - 1]
    line = markdown[leaf.offset :].split("\n", 1)[0].removesuffix("\r")
    definition, frame = definition_from_attrs(leaf.attrs)
    return {
        **_result("report", definition, frame),
        "report": report.slug,
        "chart": ref.chart,
        "line": line,
        "updated_at": report.updated_at.isoformat(),
    }


def read_chart_action(
    db: Session,
    access: Access,
    session_id: uuid.UUID,
    focused_report_id: uuid.UUID | None,
    ref: ChartRef,
) -> dict[str, Any]:
    """The definition, frame and directive of the chart `ref` names."""
    if isinstance(ref, ChatChartRef):
        return _read_chat(db, session_id, ref)
    if isinstance(ref, BoardChartRef):
        return _read_board(db, access, ref)
    return _read_report(db, access, focused_report_id, ref)

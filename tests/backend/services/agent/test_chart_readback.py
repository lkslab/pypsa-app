"""`read_chart_action`: a chart's definition and frame read back by reference."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.models import AgentMessage, AgentSession, Project, User
from pypsa_app.backend.schemas.agent import (
    BoardChartRef,
    ChatChartRef,
    ReportChartRef,
)
from pypsa_app.backend.schemas.boards import AddEntry
from pypsa_app.backend.schemas.charts import StatisticsChart
from pypsa_app.backend.schemas.directive import chart_directive, definition_payload
from pypsa_app.backend.services import boards
from pypsa_app.backend.services.agent import chart_readback
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.reports import document
from tests.support.agent_monitors import add_session
from tests.support.networks import add_record_network, example_network, solved
from tests.support.users import add_project, add_user, editor_access

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.charts import ChartDefinition
    from pypsa_app.backend.services.access.policy import Access

NETWORK = "results/a.record"


def _definition(metric: str = "optimal_capacity") -> StatisticsChart:
    return StatisticsChart.model_validate(
        {
            "source": "statistics",
            "form": "bar",
            "query": {"metric": metric},
            "networks": [NETWORK],
        }
    )


class _Turn:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.user: User = add_user(db)
        self.project: Project = add_project(db, self.user)
        self.session: AgentSession = add_session(db, self.user, self.project)
        self.access: Access = editor_access(self.project, self.user)

    def message(
        self,
        chart_ids: list[str],
        *,
        active: bool = True,
        session: AgentSession | None = None,
        metric: str = "optimal_capacity",
    ) -> AgentMessage:
        parts: list[dict[str, Any]] = [
            {
                "type": "chart",
                "project_id": str(self.project.id),
                "definition": definition_payload(_definition(metric)),
                "title": f"Chart {cid}",
                "chart_id": cid,
            }
            for cid in chart_ids
        ]
        row = AgentMessage(
            session_id=(session or self.session).id,
            role="assistant",
            active=active,
            parts={"version": 1, "parts": parts},
        )
        self.db.add(row)
        self.db.commit()
        return row

    def read(self, ref: Any, focused: uuid.UUID | None = None) -> dict[str, Any]:
        return chart_readback.read_chart_action(
            self.db, self.access, self.session.id, focused, ref
        )


@pytest.fixture
def turn(engine_db: Session) -> _Turn:
    return _Turn(engine_db)


def test_a_chat_chart_reads_back_by_its_chart_id(turn: _Turn) -> None:
    turn.message(["call_1"])

    result = turn.read(ChatChartRef(surface="chat", chart="call_1"))

    assert result == {
        "surface": "chat",
        "chart": "call_1",
        "definition": definition_payload(_definition()),
        "frame": {"title": "Chart call_1"},
        "directive": chart_directive(_definition(), {"title": "Chart call_1"}),
    }


def test_a_chart_with_style_and_echarts_reads_back_unchanged(turn: _Turn) -> None:
    extra = {"style": {"colors": {"wind": "blue"}}, "echarts": {"grid": {"top": 40}}}
    definition = StatisticsChart.model_validate(
        {**definition_payload(_definition()), **extra}
    )
    row = AgentMessage(
        session_id=turn.session.id,
        role="assistant",
        parts={
            "version": 1,
            "parts": [
                {
                    "type": "chart",
                    "project_id": str(turn.project.id),
                    "definition": definition_payload(definition),
                    "title": "T",
                    "chart_id": "c1",
                }
            ],
        },
    )
    turn.db.add(row)
    turn.db.commit()

    result = turn.read(ChatChartRef(surface="chat", chart="c1"))

    assert result["definition"]["style"] == extra["style"]
    assert result["definition"]["echarts"] == extra["echarts"]
    assert result["directive"] == chart_directive(definition, {"title": "T"})
    assert "style=" in result["directive"]
    assert "echarts=" in result["directive"]


def test_the_newest_chat_chart_with_the_id_wins(turn: _Turn) -> None:
    turn.message(["same"], metric="prices")
    turn.message(["same"], metric="curtailment")

    result = turn.read(ChatChartRef(surface="chat", chart="same"))

    assert result["definition"]["query"] == {"metric": "curtailment"}


def test_an_inactive_message_chart_is_not_found(turn: _Turn) -> None:
    turn.message(["old"], active=False)

    with pytest.raises(NotFoundError, match="create_chart result from this turn"):
        turn.read(ChatChartRef(surface="chat", chart="old"))


def test_another_sessions_chart_is_not_found(turn: _Turn) -> None:
    other = add_session(turn.db, turn.user, turn.project)
    turn.message(["theirs"], session=other)

    with pytest.raises(NotFoundError):
        turn.read(ChatChartRef(surface="chat", chart="theirs"))


def test_a_stale_chart_id_is_not_found(turn: _Turn) -> None:
    with pytest.raises(NotFoundError, match="create_chart"):
        turn.read(ChatChartRef(surface="chat", chart="gone"))


def test_a_legacy_part_without_chart_id_never_matches(turn: _Turn) -> None:
    row = turn.message(["x"])
    row.parts["parts"][0].pop("chart_id")
    turn.db.query(AgentMessage).filter_by(id=row.id).update({"parts": row.parts})
    turn.db.commit()

    with pytest.raises(NotFoundError):
        turn.read(ChatChartRef(surface="chat", chart="x"))


MARKDOWN = (
    "# Doc\n\n"
    f'::chart{{source="statistics" form="bar" networks=\'["{NETWORK}"]\' '
    'query=\'{"metric":"prices"}\' title="First"}\n\n'
    ":::row\n"
    f'::chart{{source="statistics" form="bar" networks=\'["{NETWORK}"]\' '
    'query=\'{"metric":"curtailment"}\' title="Second" caption="Cap"}\n'
    ":::\n"
)


def _report(turn: _Turn, markdown: str = MARKDOWN) -> Any:
    return document.create_report(turn.db, turn.access, "Doc", markdown)


def test_a_report_chart_reads_back_with_its_exact_line(turn: _Turn) -> None:
    created = _report(turn)

    result = turn.read(ReportChartRef(surface="report", report=created.slug, chart=2))

    second = MARKDOWN.splitlines()[5]
    assert result["surface"] == "report"
    assert result["report"] == created.slug
    assert result["chart"] == 2
    assert result["line"] == second
    assert result["line"] in MARKDOWN
    assert result["definition"]["query"] == {"metric": "curtailment"}
    assert result["frame"] == {"title": "Second", "caption": "Cap"}
    assert result["updated_at"] == created.updated_at.isoformat()
    assert result["directive"] == chart_directive(
        _definition("curtailment"), {"title": "Second", "caption": "Cap"}
    )


def test_an_empty_report_slug_is_not_the_focused_report(turn: _Turn) -> None:
    created = _report(turn)

    with pytest.raises(document.ReportNotFoundError):
        turn.read(
            ReportChartRef(surface="report", report="", chart=1), focused=created.id
        )


def test_a_report_ordinal_out_of_range_names_the_count(turn: _Turn) -> None:
    created = _report(turn)

    with pytest.raises(UnprocessableError, match="holds 2 charts"):
        turn.read(ReportChartRef(surface="report", report=created.slug, chart=3))


def test_a_malformed_report_directive_names_the_attr(turn: _Turn) -> None:
    created = _report(turn, '::chart{source="statistics" networks="{nope"}\n')

    with pytest.raises(UnprocessableError, match="networks"):
        turn.read(ReportChartRef(surface="report", report=created.slug, chart=1))


def _map_entry(turn: _Turn) -> tuple[str, ChartDefinition]:
    """A capacity map placed on the project's map board, and its entry id."""
    rel = add_record_network(
        turn.project, "networks/a.record", solved(example_network("ac_dc_meshed"))
    )
    definition = parse_definition({"source": "capacity_map", "networks": [rel]})
    board = boards.add_entry(
        turn.db,
        turn.access,
        "map",
        str(turn.project.id),
        AddEntry(definition=definition, title="Cap"),
    )
    [figure] = board.figures
    return figure.entry_id, figure.definition


def test_a_board_entry_reads_back_by_id(turn: _Turn) -> None:
    entry_id, definition = _map_entry(turn)
    scope = str(turn.project.id)

    result = turn.read(
        BoardChartRef(surface="board", board="map", scope=scope, entry=entry_id)
    )

    assert result == {
        "surface": "board",
        "board": "map",
        "scope": scope,
        "entry_id": entry_id,
        "origin": "added",
        "definition": definition_payload(definition),
        "frame": {"title": "Cap"},
        "directive": chart_directive(definition, {"title": "Cap"}),
    }


def test_a_map_board_takes_the_project_id_as_its_scope(turn: _Turn) -> None:
    entry_id, _ = _map_entry(turn)

    result = turn.read(BoardChartRef(surface="board", board="map", entry=entry_id))

    assert result["scope"] == str(turn.project.id)
    assert result["entry_id"] == entry_id


def test_an_unknown_board_entry_is_not_found(turn: _Turn) -> None:
    with pytest.raises(NotFoundError, match="not on this board"):
        turn.read(BoardChartRef(surface="board", board="map", entry="nope"))


def test_a_board_scope_is_required_off_the_map(turn: _Turn) -> None:
    with pytest.raises(UnprocessableError, match="scope"):
        turn.read(BoardChartRef(surface="board", board="network", entry="e1"))

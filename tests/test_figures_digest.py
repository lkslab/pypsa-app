"""The digest the figure questions are asked over: sections and budgets."""

from __future__ import annotations

from dataclasses import replace

from pypsa_app.backend.services.agent.figures.digest import (
    MESSAGE_BUDGET,
    TOTAL_BUDGET,
    TURNS_KEPT,
    BoardLine,
    DigestInputs,
    Turn,
    build_digest,
)
from tests.helpers.figures import DURATION, SANKEY, THREE


def test_the_digest_names_every_section() -> None:
    text = build_digest(
        DigestInputs(
            mode="event",
            stage="post-oracle",
            candidates=THREE,
            trigger="run elec-2030 finished",
            settled_keys=("planning_horizons",),
            open_keys=("scenarios",),
            landing=("Study: storage in 2030",),
            board=(
                BoardLine("Annual energy flows", "elec 2030", "seeded"),
                BoardLine("System cost treemap", "elec 2030", "asked", turn_added=4),
            ),
            turns=(Turn("user", "show me   the\ncosts"), Turn("assistant", "Here.")),
        )
    )
    lines = text.splitlines()
    assert lines[0] == (
        "Mode: event, a run has just finished during the conversation "
        "(run elec-2030 finished)."
    )
    assert lines[1] == "Stage: post-oracle."
    assert lines[2] == "Specs settled: planning_horizons. Still open: scenarios."
    assert "- Study: storage in 2030" in lines
    assert "- Annual energy flows (elec 2030): seeded, seeded" in lines
    assert "- System cost treemap (elec 2030): added turn 4, asked" in lines
    assert lines.index("Recent turns:") < lines.index("user: show me the costs")
    assert "assistant: Here." in lines
    assert lines[-4] == "Candidates:"
    assert lines[-3] == f"f1: {SANKEY.name} ({SANKEY.network_name}): {SANKEY.role}"
    assert lines[-1] == (
        f"f3: {DURATION.name} ({DURATION.network_name}): {DURATION.role} "
        "[an older version is on the board; its inputs are still open in the specs]"
    )


def test_an_empty_board_and_no_turns_still_read() -> None:
    text = build_digest(
        DigestInputs(mode="seed", stage="scoping", candidates=(SANKEY,))
    )
    assert "On the Results board already:\n- nothing" in text
    assert "Recent turns:" not in text
    assert "Specs settled" not in text
    assert text.endswith(
        f"Candidates:\nf1: {SANKEY.name} ({SANKEY.network_name}): {SANKEY.role}"
    )


def test_only_the_last_six_turns_are_kept_each_cut_to_its_budget() -> None:
    turns = [Turn("user", f"turn {i} " + "x" * 2000) for i in range(10)]
    text = build_digest(
        DigestInputs(mode="turn", stage="scoping", candidates=(SANKEY,), turns=turns)
    )
    kept = [line for line in text.splitlines() if line.startswith("user: turn")]
    assert [line.split()[2] for line in kept] == [
        str(i) for i in range(10 - TURNS_KEPT, 10)
    ]
    assert all(len(line) == len("user: ") + MESSAGE_BUDGET for line in kept)


def test_over_the_total_budget_the_oldest_turn_goes_first() -> None:
    # ten candidates with 2000-char roles take 20k of the 24k budget; six
    # 1500-char turns do not fit beside them
    candidates = tuple(
        replace(SANKEY, alias=f"f{i}", role="r" * 2000) for i in range(1, 11)
    )
    turns = [Turn("user", f"turn {i} " + "x" * 1490) for i in range(6)]
    inputs = DigestInputs(
        mode="turn", stage="scoping", candidates=candidates, turns=turns
    )
    text = build_digest(inputs)
    assert len(text) <= TOTAL_BUDGET
    kept = [
        line.split()[2] for line in text.splitlines() if line.startswith("user: turn")
    ]
    assert 0 < len(kept) < len(turns)
    # the newest turns survive, the oldest went first
    assert kept == [str(i) for i in range(6 - len(kept), 6)]
    # the candidates are never trimmed
    assert all(f"f{i}:" in text for i in range(1, 11))

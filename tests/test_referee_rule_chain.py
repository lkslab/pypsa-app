"""The rule-chain check: a staged rule never re-solves the network."""

from pathlib import Path

import pytest

from pypsa_app.backend.referee.rule_chain import check_rule_chain
from pypsa_app.backend.referee.rule_names import split_rules

STEEL_RULE = (
    Path(__file__).parent / "fixtures/referee/steel_hbi_break_even.smk"
).read_text()

BUILD_ONLY = """
rule prepare_two_route_steel_network:
    input:
        network=resources("networks/composed_{horizon}.nc")
    output:
        network=resources("networks/two_route_composed_{horizon}.nc")
    params:
        mode="two_route"
    script:
        "../scripts/prepare_steel_counterfactual.py"


rule report_steel_hbi_break_even:
    input:
        domestic=RESULTS + "networks/solved_{horizon}.nc",
        production=resources("industrial_production_{horizon}.csv"),
    output:
        report=RESULTS + "csvs/steel_hbi_break_even_{horizon}.csv"
    script:
        "../scripts/report_steel_hbi_break_even.py"
"""


def _fails(verdict) -> list[tuple[str, str]]:
    return [(f.code, f.msg) for f in verdict.findings if f.level == "fail"]


def test_the_industry_3_steel_rule_file_fails_on_each_solve() -> None:
    """The rule file a runner wrote on 2026-10-11: two copies of solve_network
    for a two-case study, each refused and named."""
    verdict = check_rule_chain({"rules/steel_hbi_break_even.smk": STEEL_RULE})

    fails = _fails(verdict)
    assert [code for code, _ in fails] == ["staged-rule-solves"] * 2
    assert (
        "rule 'solve_two_route_steel_network' runs the workflow's solve script"
        in (fails[0][1])
    )
    assert "rule 'solve_hbi_perturbation_network'" in fails[1][1]
    assert "custom_extra_functionality" in fails[0][1]
    assert "read off the solved network" in fails[0][1]


def test_rules_that_only_build_or_report_pass() -> None:
    """Reading a solved network is fine; producing one is not."""
    verdict = check_rule_chain({"rules/steel.smk": BUILD_ONLY})

    assert _fails(verdict) == []
    assert [f.code for f in verdict.findings] == ["rule-chain-builds-only"]


@pytest.mark.parametrize(
    ("directive", "reason"),
    [
        (
            'output:\n        network=RESULTS + "networks/mine_solved_{horizon}.nc"\n',
            "writes a solved network",
        ),
        (
            "input:\n        hook=input_custom_extra_functionality\n",
            "takes the solve hook as an input",
        ),
        ('script:\n        scripts("solve_operations_network.py")\n', "solve script"),
    ],
)
def test_each_sign_of_a_solve_is_refused(directive: str, reason: str) -> None:
    text = f"rule mine:\n    {directive}"

    verdict = check_rule_chain({"rules/mine.smk": text})

    ((code, msg),) = _fails(verdict)
    assert code == "staged-rule-solves"
    assert reason in msg


def test_a_solved_path_inside_a_comment_or_input_is_not_a_solve() -> None:
    text = (
        "rule reads:\n"
        "    # compares against networks/solved_{horizon}.nc\n"
        "    input:\n"
        '        solved=RESULTS + "networks/solved_{horizon}.nc",\n'
        "    output:\n"
        '        RESULTS + "csvs/report.csv"\n'
    )

    assert _fails(check_rule_chain({"rules/reads.smk": text})) == []


def test_no_staged_rule_is_a_skip() -> None:
    verdict = check_rule_chain({"scripts/a.py": "print(1)\n"})

    assert [f.code for f in verdict.findings] == ["no-staged-rules"]


def test_split_rules_names_each_rule_and_its_directives() -> None:
    rules = dict(split_rules(STEEL_RULE))

    assert list(rules) == [
        "prepare_two_route_steel_network",
        "solve_two_route_steel_network",
        "prepare_hbi_perturbation_network",
        "solve_hbi_perturbation_network",
        "report_steel_hbi_break_even",
    ]
    solve = rules["solve_two_route_steel_network"]
    assert set(solve) == {
        "input",
        "output",
        "log",
        "threads",
        "resources",
        "params",
        "script",
    }
    assert solve["script"] == 'scripts("solve_network.py")'
    assert solve["threads"] == "solver_threads"
    assert (
        "custom_extra_functionality=input_custom_extra_functionality" in solve["input"]
    )

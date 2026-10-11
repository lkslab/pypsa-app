"""The rule-names check over staged rule files."""

from pathlib import Path

from pypsa_app.backend.referee.rule_names import (
    check_rule_names,
    checkout_rule_texts,
    defined_names,
    parse_time_calls,
)

CHECKOUT = """
def resources(fname):
    return f"resources/{fname}"


rule base:
    input:
        network=resources("base.nc"),
        networks=lambda w: expand(resources("{x}.nc"), x=[1]),
    output:
        resources("out.nc"),
    script:
        "../scripts/base.py"
"""


def _fail_codes(verdict) -> list[str]:
    return [f.code for f in verdict.findings if f.level == "fail"]


def test_a_helper_nothing_defines_fails() -> None:
    staged = {
        "rules/add_heater.smk": (
            "rule add_heater:\n"
            "    input:\n"
            '        network=networks("prenet.nc"),\n'
            "    output:\n"
            '        network=resources("heater.nc"),\n'
        )
    }

    verdict = check_rule_names(staged, [CHECKOUT])

    assert _fail_codes(verdict) == ["undefined-name"]
    assert "rules/add_heater.smk:3" in verdict.findings[0].msg
    assert "'networks'" in verdict.findings[0].msg


def test_workflow_staged_python_and_snakemake_helpers_pass() -> None:
    staged = {
        "rules/add_heater.smk": (
            "from scripts.helper import shape\n"
            "\n"
            "def local_path(name):\n"
            "    return undefined_inside_a_def(name)\n"
            "\n"
            "rule add_heater:\n"
            "    input:\n"
            '        network=resources("prenet.nc"),\n'
            '        shapes=local_path(shape("x")),\n'
            "    params:\n"
            '        n=lambda w: len(expand("{x}", x=sorted(w.keys()))),\n'
            "    output:\n"
            '        temp(resources("heater.nc")),\n'
            "    run:\n"
            "        not_checked_at_parse(output)\n"
        )
    }

    verdict = check_rule_names(staged, [CHECKOUT])

    assert _fail_codes(verdict) == []


def test_calls_inside_strings_and_comments_are_ignored() -> None:
    text = (
        "rule x:\n"
        "    output:\n"
        '        "results/{name}(1).txt",  # made(by) hand\n'
        "    shell:\n"
        '        "echo $(date) > {output}"\n'
    )

    assert parse_time_calls(text) == []


def test_a_directive_keyword_argument_defines_nothing() -> None:
    assert "networks" not in defined_names(CHECKOUT)
    assert "resources" in defined_names(CHECKOUT)


def test_no_staged_rule_is_a_skip() -> None:
    verdict = check_rule_names({"scripts/a.py": "print(1)\n"}, [CHECKOUT])

    assert [f.code for f in verdict.findings] == ["no-staged-rules"]


def test_checkout_rule_texts_reads_the_snakefile_and_rules(tmp_path: Path) -> None:
    (tmp_path / "rules" / "sub").mkdir(parents=True)
    (tmp_path / "Snakefile").write_text("include: 'rules/a.smk'\n")
    (tmp_path / "rules" / "sub" / "a.smk").write_text("x = 1\n")

    assert checkout_rule_texts(tmp_path) == ["include: 'rules/a.smk'\n", "x = 1\n"]

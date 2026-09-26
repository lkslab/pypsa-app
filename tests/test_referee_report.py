"""check_report: the report.md contract, five sections filled as bullets."""

import re
from pathlib import Path

from pypsa_app.backend.referee.report import (
    JARGON_MARKS,
    SECTIONS,
    _figure_todo,
    check_report,
    parse_entity_refs,
    repair_report,
    report_scaffold,
)
from tests.helpers.report import figure_directive as _figure_directive
from tests.helpers.report import fill_todo as _fill_todo
from tests.helpers.report import filled_bullets as _filled_bullets
from tests.helpers.report import plot_directive as _plot_directive

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"
_VALID_RECORD_ID = "DE-coal-phaseout-2038-kvbg"
_TODO_ID_RE = re.compile(r"^\*TODO \(([a-z0-9-]+)\):", re.MULTILINE)


def _fill_all_text_slots() -> str:
    text = report_scaffold()
    text = _fill_todo(text, "problem-statement", _filled_bullets(3, "problem"))
    text = _fill_todo(text, "modelling-ansatz", _filled_bullets(4, "ansatz"))
    return _fill_todo(text, "policy-context", _filled_bullets(3, "policy"))


def _fill_first_three_figures(text: str) -> str:
    for slot_id, name in (
        ("assumptions", "1-assumptions"),
        ("fleet", "2-fleet"),
        ("grid", "3-grid"),
    ):
        text = _fill_todo(text, slot_id, _plot_directive(name))
    return text


def _pre_bundle_report() -> str:
    """Text plus all four Validation figures filled, zero fails at pre-bundle."""
    text = _fill_all_text_slots()
    text = _fill_first_three_figures(text)
    return _fill_todo(text, "demand", _plot_directive("4-demand"))


# --- scaffold ----------------------------------------------------------------


def test_scaffold_roundtrip_has_zero_fails_at_scoping() -> None:
    verdict = check_report(report_scaffold(), "scoping")

    assert verdict.failed is False


def test_scaffold_has_no_title_line() -> None:
    text = report_scaffold()

    assert not text.startswith("# ")
    assert "\n# " not in text


def test_scaffold_has_no_embed_syntax() -> None:
    text = report_scaffold()

    assert "![" not in text


def test_scaffold_has_one_todo_line_per_slot_and_no_slot_anchors() -> None:
    text = report_scaffold()

    # the only z: comment left is the scaffold note, not a slot anchor
    assert text.count("<!-- z:") == 1
    todo_ids = _TODO_ID_RE.findall(text)
    expected_ids: list[str] = []
    for sec in SECTIONS:
        if sec.prose is not None:
            expected_ids.append(sec.id)
        expected_ids += [fig.id for fig in sec.figures]
        expected_ids += [para.id or "" for para in sec.paragraphs]
    assert todo_ids == expected_ids


def test_scaffold_has_all_contract_headings_and_todo_lines() -> None:
    text = report_scaffold()

    for sec in SECTIONS:
        assert sec.heading in text
        if sec.prose is not None:
            assert f"*TODO ({sec.id}):" in text
        for fig in sec.figures:
            assert f"*TODO ({fig.id}):" in text
        for para in sec.paragraphs:
            assert para.id is not None
            assert f"*TODO ({para.id}):" in text


def test_figure_todo_instructs_a_directive_line() -> None:
    """The scaffold's TODO points at the deterministic-plot and custom-figure
    directive syntax, never the old embed-under-figures/ idiom."""
    fig = next(
        fig for sec in SECTIONS for fig in sec.figures if fig.id == "assumptions"
    )

    todo = _figure_todo(fig)

    assert "::plot{...}" in todo
    assert '::figure{id="..."}' in todo
    assert "figures/" not in todo


# --- headings ------------------------------------------------------------------


def test_deleted_heading_fails() -> None:
    text = report_scaffold().replace("## Policy Context\n", "")

    verdict = check_report(text, "scoping")

    assert verdict.failed is True
    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "headings" in fail_codes


def test_stray_h2_without_extra_marker_fails_stray_h2() -> None:
    text = report_scaffold() + "\n## Sensitivity Analysis\n\n- an extra note\n"

    verdict = check_report(text, "scoping")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "stray-h2" in fail_codes


def test_stray_h2_with_extra_marker_passes() -> None:
    text = (
        report_scaffold()
        + '\n<!-- z:extra reason="side quest" -->\n'
        + "## Sensitivity Analysis\n\n- an extra note\n"
    )

    verdict = check_report(text, "scoping")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    ok_codes = [f.code for f in verdict.findings if f.level == "pass"]
    assert "stray-h2" not in fail_codes
    assert "stray-h2" in ok_codes


# --- bullets: presence, ranges, format ----------------------------------------


def test_filled_section_with_todo_deleted_and_bullets_in_range_passes() -> None:
    text = report_scaffold()
    text = _fill_todo(text, "problem-statement", _filled_bullets(3, "problem"))

    verdict = check_report(text, "pre-bundle")

    ok_codes = [f.code for f in verdict.findings if f.level == "pass"]
    assert "prose-problem-statement" in ok_codes


def test_leftover_todo_line_fails_the_due_slot_check() -> None:
    """Bullets written alongside a forgotten TODO line still fail. The line
    itself, not the bullet count, is a slot's only done signal."""
    text = report_scaffold()
    todo_line = next(
        ln for ln in text.split("\n") if ln.startswith("*TODO (problem-statement):")
    )
    text = text.replace(todo_line, f"{todo_line}\n{_filled_bullets(3, 'problem')}")

    verdict = check_report(text, "pre-bundle")

    assert verdict.failed is True
    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "prose-missing" in fail_codes


def test_bullet_count_under_section_minimum_fails_prose_missing() -> None:
    text = report_scaffold()
    text = _fill_todo(text, "problem-statement", _filled_bullets(1, "problem"))

    verdict = check_report(text, "pre-bundle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "prose-missing" in fail_codes


def test_bullet_count_over_section_maximum_fails_bullets_dump() -> None:
    text = report_scaffold()
    text = _fill_todo(text, "problem-statement", _filled_bullets(9, "problem"))

    verdict = check_report(text, "pre-bundle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "bullets-dump" in fail_codes


def test_bullet_over_word_cap_fails_bullet_too_long() -> None:
    long_bullet = "- " + " ".join(f"word{i}" for i in range(25))
    text = _fill_todo(report_scaffold(), "problem-statement", long_bullet)

    verdict = check_report(text, "scoping")

    assert verdict.failed is True
    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "bullet-too-long" in fail_codes


def test_directive_line_does_not_trip_bullets_only() -> None:
    replacement = _filled_bullets(3, "problem") + "\n" + _figure_directive("x")
    text = _fill_todo(report_scaffold(), "problem-statement", replacement)

    verdict = check_report(text, "pre-bundle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "bullets-only" not in fail_codes


def test_image_embed_in_bullets_section_still_fails_bullets_only() -> None:
    """An embed is no longer exempt: it is plain prose where bullets belong."""
    replacement = _filled_bullets(3, "problem") + "\n![x](figures/x/figure.png)"
    text = _fill_todo(report_scaffold(), "problem-statement", replacement)

    verdict = check_report(text, "pre-bundle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "bullets-only" in fail_codes


def test_free_floating_italic_paragraph_in_bullets_section_fails_bullets_only() -> None:
    replacement = _filled_bullets(3, "problem") + "\n*just a stray italic note*"
    text = _fill_todo(report_scaffold(), "problem-statement", replacement)

    verdict = check_report(text, "pre-bundle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "bullets-only" in fail_codes


def test_stray_prose_in_figure_only_section_does_not_trip_bullets_only() -> None:
    """Validation has no prose slot of its own, so a plain descriptive line
    among its figures is not a bullets-format violation."""
    text = _pre_bundle_report()
    text = text.replace(
        _plot_directive("1-assumptions"),
        _plot_directive("1-assumptions") + "\nNote: baseline uses 2025 costs.",
    )

    verdict = check_report(text, "pre-bundle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "bullets-only" not in fail_codes


# --- figures -------------------------------------------------------------------


def test_all_figures_satisfied_passes_figures_validation_at_pre_bundle() -> None:
    text = _pre_bundle_report()

    verdict = check_report(text, "pre-bundle")

    ok_codes = [f.code for f in verdict.findings if f.level == "pass"]
    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "figures-validation" in ok_codes
    assert "figures-validation" not in fail_codes


def test_missing_figure_directives_fails_figures_validation() -> None:
    """Required figures with no directive at all fail `figures-<section>`.

    The scaffold's own figure TODO literally contains `::plot{...}` as
    instructional text, so this also guards against that template text
    being miscounted as a hit.
    """
    text = _fill_all_text_slots()

    verdict = check_report(text, "pre-bundle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "figures-validation" in fail_codes
    fails = [f for f in verdict.findings if f.code == "figures-validation"]
    assert "found 0" in fails[0].msg


def test_figure_directive_satisfies_a_due_figure() -> None:
    text = _fill_first_three_figures(_fill_all_text_slots())
    text = _fill_todo(text, "demand", _figure_directive("demand"))

    verdict = check_report(text, "pre-bundle")

    ok_codes = [f.code for f in verdict.findings if f.level == "pass"]
    assert "figures-validation" in ok_codes


def test_plot_directive_satisfies_a_due_figure() -> None:
    text = _fill_first_three_figures(_fill_all_text_slots())
    text = _fill_todo(text, "demand", _plot_directive("demand"))

    verdict = check_report(text, "pre-bundle")

    ok_codes = [f.code for f in verdict.findings if f.level == "pass"]
    assert "figures-validation" in ok_codes


def test_image_embed_does_not_satisfy_a_due_figure() -> None:
    text = _fill_first_three_figures(_fill_all_text_slots())
    text = _fill_todo(text, "demand", "![demand](figures/4-demand/figure.png)")

    verdict = check_report(text, "pre-bundle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    ok_codes = [f.code for f in verdict.findings if f.level == "pass"]
    assert "figures-validation" in fail_codes
    assert "figures-validation" not in ok_codes


def test_external_url_embed_does_not_satisfy_a_due_figure() -> None:
    text = _fill_first_three_figures(_fill_all_text_slots())
    text = _fill_todo(text, "demand", "![demand](https://example.com/demand.png)")

    verdict = check_report(text, "pre-bundle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    ok_codes = [f.code for f in verdict.findings if f.level == "pass"]
    assert "figures-validation" in fail_codes
    assert "figures-validation" not in ok_codes


def test_todo_lines_own_example_directive_is_still_not_counted_as_a_hit() -> None:
    """Even though the TODO's own instructional text contains the literal
    `::plot{...}` example syntax, the TODO line itself must never be scanned
    as a real directive."""
    text = _fill_all_text_slots()

    verdict = check_report(text, "pre-bundle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    ok_codes = [f.code for f in verdict.findings if f.level == "pass"]
    assert "figures-validation" in fail_codes
    assert "figures-validation" not in ok_codes


def test_leftover_todo_blocks_figure_slot_despite_directive() -> None:
    """A figure slot's TODO line left in place still counts as unfilled,
    even when a valid directive is appended right after it. Per-slot
    identity is gone, but a forgotten TODO line still blocks that slot."""
    text = _fill_all_text_slots()
    for slot_id, name in (
        ("assumptions", "1-assumptions"),
        ("fleet", "2-fleet"),
        ("grid", "3-grid"),
        ("demand", "4-demand"),
    ):
        todo_line = next(
            ln for ln in text.split("\n") if ln.startswith(f"*TODO ({slot_id}):")
        )
        text = text.replace(todo_line, f"{todo_line}\n{_plot_directive(name)}")

    verdict = check_report(text, "pre-bundle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "figures-validation" in fail_codes


def test_duplicate_directive_repeated_counts_once_not_per_due_figure() -> None:
    """The same directive line repeated must not satisfy every due figure."""
    text = _fill_all_text_slots()
    for slot_id in ("assumptions", "fleet", "grid", "demand"):
        text = _fill_todo(text, slot_id, _plot_directive("demand"))

    verdict = check_report(text, "pre-bundle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "figures-validation" in fail_codes


# --- closing paragraph -----------------------------------------------------------


def test_open_figure_todo_after_closing_para_does_not_warn_policy_read_last() -> None:
    """A figure TODO line's own instructional text names a directive
    pattern, but it is not a real figure directive. Even parked after the
    closing paragraph, it must not trigger the policy-read-last warning."""
    text = report_scaffold()
    text = _fill_todo(text, "policy-read", _filled_bullets(3, "policy read"))
    todo_line = next(
        ln for ln in text.split("\n") if ln.startswith("*TODO (dispatch-weeks):")
    )
    # park the still-open dispatch-weeks TODO after the closing paragraph
    text = text.replace(f"{todo_line}\n", "", 1) + f"\n{todo_line}\n"

    verdict = check_report(text, "post-oracle")

    warn_codes = [f.code for f in verdict.findings if f.level == "warn"]
    assert "policy-read-last" not in warn_codes


def test_directive_after_closing_paragraph_warns_policy_read_last() -> None:
    text = report_scaffold()
    text = _fill_todo(text, "policy-read", _filled_bullets(3, "policy read"))
    text = _fill_todo(text, "result", _plot_directive("late"))
    # move the (now filled) result figure after the closing paragraph
    lines = text.split("\n")
    figure_line = next(ln for ln in lines if ln == _plot_directive("late"))
    lines.remove(figure_line)
    policy_idx = max(i for i, ln in enumerate(lines) if ln.startswith("- policy read"))
    lines.insert(policy_idx + 1, figure_line)
    text = "\n".join(lines)

    verdict = check_report(text, "post-oracle")

    warn_codes = [f.code for f in verdict.findings if f.level == "warn"]
    assert "policy-read-last" in warn_codes


# --- fill order ----------------------------------------------------------------


def test_results_prose_ahead_of_incomplete_earlier_section_fails_fill_order() -> None:
    text = report_scaffold()
    text = _fill_todo(text, "policy-read", _filled_bullets(3, "policy read"))

    verdict = check_report(text, "post-oracle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "fill-order" in fail_codes


# --- repair ----------------------------------------------------------------------


def test_repair_restores_deleted_heading_and_manufactures_no_anchors() -> None:
    text = report_scaffold().replace("## Policy Context\n", "")

    repaired, verdict = repair_report(text)

    assert verdict.failed is False
    assert "## Policy Context" in repaired
    # nothing but the scaffold note's own comment carries <!-- z:
    assert repaired.count("<!-- z:") == 1

    recheck = check_report(repaired, "scoping")
    assert recheck.failed is False


def test_repair_on_clean_scaffold_is_a_noop() -> None:
    text = report_scaffold()

    repaired, verdict = repair_report(text)

    assert verdict.failed is False
    assert repaired == text
    ok_codes = [f.code for f in verdict.findings if f.level == "pass"]
    assert "repair" in ok_codes


def test_empty_text_is_checked_like_any_other_text() -> None:
    """No filesystem, no special-cased missing report -- an empty string is
    just text that fails the usual checks."""
    verdict = check_report("", "scoping")

    assert verdict.failed is True
    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "report-missing" not in fail_codes
    assert "headings" in fail_codes


# --- registry citations ---------------------------------------------------------


def test_policy_jargon_in_visible_text_fails_registry_jargon() -> None:
    text = _pre_bundle_report()
    text = text.replace(
        "- policy agreement 0",
        "- policy agreement 0, see targets.csv for detail",
    )

    verdict = check_report(text, "pre-bundle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "registry-jargon" in fail_codes


def test_policy_context_without_refs_warns_registry_uncited() -> None:
    text = _pre_bundle_report()

    verdict = check_report(text, "pre-bundle")

    warn_codes = [f.code for f in verdict.findings if f.level == "warn"]
    assert "registry-uncited" in warn_codes


def test_policy_context_with_refs_comment_does_not_warn_registry_uncited() -> None:
    text = _pre_bundle_report()
    text = text.replace(
        "- policy agreement 0",
        f"<!-- refs: regulation.csv {_VALID_RECORD_ID} -->\n- policy agreement 0",
    )

    verdict = check_report(text, "pre-bundle", knowledge_root=FIXTURE_ROOT)

    warn_codes = [f.code for f in verdict.findings if f.level == "warn"]
    assert "registry-uncited" not in warn_codes


def test_filled_policy_slot_without_link_warns_source_unlinked() -> None:
    text = _pre_bundle_report()

    verdict = check_report(text, "pre-bundle")

    warn_codes = [f.code for f in verdict.findings if f.level == "warn"]
    assert "source-unlinked" in warn_codes


def test_filled_policy_slot_with_markdown_link_does_not_warn_source_unlinked() -> None:
    text = _pre_bundle_report()
    text = text.replace(
        "- policy agreement 0",
        "- policy agreement 0 [KVBG](https://www.gesetze-im-internet.de/kvbg)",
    )

    verdict = check_report(text, "pre-bundle")

    warn_codes = [f.code for f in verdict.findings if f.level == "warn"]
    assert "source-unlinked" not in warn_codes


def test_refs_comment_naming_unknown_id_fails_refs_unresolvable() -> None:
    text = _pre_bundle_report()
    text = text.replace(
        "- policy agreement 0",
        "<!-- refs: regulation.csv DE-does-not-exist -->\n- policy agreement 0",
    )

    verdict = check_report(text, "pre-bundle", knowledge_root=FIXTURE_ROOT)

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "refs-unresolvable" in fail_codes
    unresolvable = [f for f in verdict.findings if f.code == "refs-unresolvable"]
    assert any("DE-does-not-exist" in f.msg for f in unresolvable)


def test_refs_comment_with_no_knowledge_root_yields_refs_skip() -> None:
    text = _pre_bundle_report()
    text = text.replace(
        "- policy agreement 0",
        "<!-- refs: regulation.csv DE-does-not-exist -->\n- policy agreement 0",
    )

    verdict = check_report(text, "pre-bundle", knowledge_root=None)

    skip_codes = [f.code for f in verdict.findings if f.level == "skip"]
    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "refs-skip" in skip_codes
    assert "refs-unresolvable" not in fail_codes


def test_refs_entry_with_unknown_table_fails_refs_table() -> None:
    text = _pre_bundle_report()
    text = text.replace(
        "- policy agreement 0",
        "<!-- refs: prices.csv x -->\n- policy agreement 0",
    )

    verdict = check_report(text, "pre-bundle", knowledge_root=FIXTURE_ROOT)

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "refs-table" in fail_codes


def test_refs_entry_with_no_record_id_fails_refs_table_even_without_a_root() -> None:
    """A bare table name with no record id is malformed, not merely
    unresolvable. It must fail regardless of registry availability."""
    text = _pre_bundle_report()
    text = text.replace(
        "- policy agreement 0",
        "<!-- refs: targets.csv -->\n- policy agreement 0",
    )

    verdict = check_report(text, "pre-bundle", knowledge_root=None)

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "refs-table" in fail_codes


def test_scaffold_still_has_zero_fails_with_knowledge_root() -> None:
    verdict = check_report(report_scaffold(), "scoping", knowledge_root=FIXTURE_ROOT)

    assert verdict.failed is False


# --- entity refs ---------------------------------------------------------------


def test_parse_entity_refs_returns_all_three_kinds_in_order_and_ignores_the_rest() -> (
    None
):
    text = (
        ':run{id="a"} then :network{id="b"} and :task{id="x"} '
        'and :run{} and finally :report{id="c"}'
    )

    refs = parse_entity_refs(text)

    assert refs == [("run", "a"), ("network", "b"), ("report", "c")]


def test_unresolved_ref_fails_entity_ref_unresolvable_with_the_directive() -> None:
    text = 'body\n:run{id="a"}\n'

    verdict = check_report(text, "scoping", entity_resolver=lambda refs: {("run", "a")})

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "entity-ref-unresolvable" in fail_codes
    finding = next(f for f in verdict.findings if f.code == "entity-ref-unresolvable")
    assert ':run{id="a"}' in finding.msg


def test_resolved_ref_records_no_entity_ref_finding() -> None:
    text = 'body\n:run{id="a"}\n'

    verdict = check_report(text, "scoping", entity_resolver=lambda refs: set())

    codes = [f.code for f in verdict.findings if f.code.startswith("entity-ref-")]
    assert codes == []


def test_refs_present_without_a_resolver_yields_entity_ref_skip() -> None:
    text = 'body\n:run{id="a"}\n'

    verdict = check_report(text, "scoping")

    skip_codes = [f.code for f in verdict.findings if f.level == "skip"]
    assert "entity-ref-skip" in skip_codes


def test_no_refs_and_no_resolver_records_no_entity_ref_finding() -> None:
    text = "body with no refs at all\n"

    verdict = check_report(text, "scoping")

    codes = [f.code for f in verdict.findings if f.code.startswith("entity-ref-")]
    assert codes == []


# --- fenced blocks ---------------------------------------------------------------


def _with_fence(fence: str) -> str:
    """The zero-fail pre-bundle report with ``fence`` after the problem bullets."""
    anchor = _filled_bullets(3, "problem")
    return _pre_bundle_report().replace(anchor, anchor + "\n\n" + fence, 1)


def _fail_codes(text: str) -> list[str]:
    verdict = check_report(text, "pre-bundle")
    return [f.code for f in verdict.findings if f.level == "fail"]


def test_comment_opener_inside_a_fence_does_not_swallow_the_next_section() -> None:
    assert _fail_codes(_with_fence("```{python}\nhtml = '<!--'\n```")) == []


def test_registry_mark_inside_a_fence_is_not_jargon() -> None:
    fence = f"```{{python}}\nrows = load('{JARGON_MARKS[0]}')\n```"

    assert _fail_codes(_with_fence(fence)) == []


def test_heading_inside_a_fence_is_not_a_stray_h2() -> None:
    assert _fail_codes(_with_fence("```\n## Sensitivity Analysis\n```")) == []


def test_todo_line_inside_a_fence_is_not_an_open_slot() -> None:
    fence = "```\n*TODO (problem-statement): write the problem*\n```"

    assert _fail_codes(_with_fence(fence)) == []


def test_directive_inside_a_fence_does_not_satisfy_a_due_figure() -> None:
    text = _fill_first_three_figures(_fill_all_text_slots())
    text = _fill_todo(text, "demand", f"```\n{_plot_directive('4-demand')}\n```")

    assert "figures-validation" in _fail_codes(text)


def test_tilde_fence_blanks_like_a_backtick_fence() -> None:
    fence = "~~~{python} echo=false\n## Sensitivity Analysis\n~~~"

    assert _fail_codes(_with_fence(fence)) == []


def test_fence_closes_on_a_longer_run_of_its_character() -> None:
    fence = "```\nx = 1\n````\n## Sensitivity Analysis"

    assert "stray-h2" in _fail_codes(_with_fence(fence))


def test_fence_does_not_close_on_a_shorter_run() -> None:
    fence = "```\n``\n## Sensitivity Analysis\n```"

    assert _fail_codes(_with_fence(fence)) == []


def test_repair_restores_a_heading_and_keeps_the_fence_bytes() -> None:
    fence = "```{python}\n## Policy Context\n```"
    anchor = _filled_bullets(3, "problem")
    text = _pre_bundle_report().replace("## Policy Context\n", "", 1)
    text = text.replace(anchor, anchor + "\n\n" + fence, 1)

    repaired, verdict = repair_report(text)

    assert "restored ## Policy Context" in verdict.findings[0].msg
    assert fence in repaired
    assert "headings" not in _fail_codes(repaired)


def test_backticks_in_the_info_string_do_not_open_a_fence() -> None:
    text = _with_fence("```py``` is inline code, not a fence")

    assert "headings" not in _fail_codes(text)

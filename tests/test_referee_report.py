"""check_report: the report.md contract, five sections filled as bullets."""

import re
from pathlib import Path

from pypsa_app.backend.referee.report import (
    SECTIONS,
    _figure_todo,
    check_report,
    repair_report,
    report_scaffold,
)
from tests.helpers.report import figure_file as _figure_file
from tests.helpers.report import fill_todo as _fill_todo
from tests.helpers.report import filled_bullets as _filled_bullets

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"
_VALID_RECORD_ID = "DE-coal-phaseout-2038-kvbg"
_TODO_ID_RE = re.compile(r"^\*TODO \(([a-z0-9-]+)\):", re.MULTILINE)


def _write(sdir: Path, text: str) -> None:
    (sdir / "report.md").write_text(text)


def _fill_all_text_slots() -> str:
    text = report_scaffold(title="Battery sizing for GB 2035")
    text = _fill_todo(text, "problem-statement", _filled_bullets(3, "problem"))
    text = _fill_todo(text, "modelling-ansatz", _filled_bullets(4, "ansatz"))
    return _fill_todo(text, "policy-context", _filled_bullets(3, "policy"))


def _fill_first_three_figures(tmp_path: Path, text: str) -> str:
    for slot_id, name in (
        ("assumptions", "1-assumptions"),
        ("fleet", "2-fleet"),
        ("grid", "3-grid"),
    ):
        src = _figure_file(tmp_path, name)
        text = _fill_todo(text, slot_id, f"![{slot_id}]({src})")
    return text


def _pre_bundle_report(tmp_path: Path) -> str:
    """Text + all four Validation figures filled: zero fails at pre-bundle."""
    text = _fill_all_text_slots()
    text = _fill_first_three_figures(tmp_path, text)
    src = _figure_file(tmp_path, "4-demand")
    return _fill_todo(text, "demand", f"![demand]({src})")


# --- scaffold ----------------------------------------------------------------


def test_scaffold_roundtrip_has_zero_fails_at_scoping(tmp_path: Path) -> None:
    _write(tmp_path, report_scaffold())

    verdict = check_report(tmp_path, "scoping")

    assert verdict.failed is False


def test_scaffold_has_one_todo_line_per_slot_and_no_slot_anchors() -> None:
    text = report_scaffold()

    # the only "<!-- z:" comment left is the scaffold note, not a slot anchor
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
    text = report_scaffold(title="Battery sizing for GB 2035")

    assert text.startswith("# Battery sizing for GB 2035")
    for sec in SECTIONS:
        assert sec.heading in text
        if sec.prose is not None:
            assert f"*TODO ({sec.id}):" in text
        for fig in sec.figures:
            assert f"*TODO ({fig.id}):" in text
        for para in sec.paragraphs:
            assert para.id is not None
            assert f"*TODO ({para.id}):" in text


def test_scaffold_directs_figures_to_attach_figure_not_a_plots_path() -> None:
    text = report_scaffold()

    assert "attach_figure" in text
    assert "plots/" not in text


def test_figure_todo_instructs_embedding_under_the_figures_prefix() -> None:
    """The scaffold's TODO must match how attach_figure's figure_id resolves:
    session-relative under `figures/`, never the bare figure_id."""
    fig = next(
        fig for sec in SECTIONS for fig in sec.figures if fig.id == "assumptions"
    )

    todo = _figure_todo(fig)

    assert "](figures/<figure_id>)" in todo


# --- headings ------------------------------------------------------------------


def test_deleted_heading_fails(tmp_path: Path) -> None:
    text = report_scaffold().replace("## Policy Context\n", "")
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "scoping")

    assert verdict.failed is True
    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "headings" in fail_codes


def test_stray_h2_without_extra_marker_fails_stray_h2(tmp_path: Path) -> None:
    text = report_scaffold() + "\n## Sensitivity Analysis\n\n- an extra note\n"
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "scoping")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "stray-h2" in fail_codes


def test_stray_h2_with_extra_marker_passes(tmp_path: Path) -> None:
    text = (
        report_scaffold()
        + '\n<!-- z:extra reason="side quest" -->\n'
        + "## Sensitivity Analysis\n\n- an extra note\n"
    )
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "scoping")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    ok_codes = [f.code for f in verdict.findings if f.level == "pass"]
    assert "stray-h2" not in fail_codes
    assert "stray-h2" in ok_codes


# --- bullets: presence, ranges, format ----------------------------------------


def test_filled_section_with_todo_deleted_and_bullets_in_range_passes(
    tmp_path: Path,
) -> None:
    text = report_scaffold()
    text = _fill_todo(text, "problem-statement", _filled_bullets(3, "problem"))
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "pre-bundle")

    ok_codes = [f.code for f in verdict.findings if f.level == "pass"]
    assert "prose-problem-statement" in ok_codes


def test_leftover_todo_line_fails_the_due_slot_check(tmp_path: Path) -> None:
    """Bullets written alongside a forgotten TODO line still fail: the line
    itself, not the bullet count, is a slot's only "done" signal."""
    text = report_scaffold()
    todo_line = next(
        ln for ln in text.split("\n") if ln.startswith("*TODO (problem-statement):")
    )
    text = text.replace(todo_line, f"{todo_line}\n{_filled_bullets(3, 'problem')}")
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "pre-bundle")

    assert verdict.failed is True
    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "prose-missing" in fail_codes


def test_bullet_count_under_section_minimum_fails_prose_missing(
    tmp_path: Path,
) -> None:
    text = report_scaffold()
    text = _fill_todo(text, "problem-statement", _filled_bullets(1, "problem"))
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "pre-bundle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "prose-missing" in fail_codes


def test_bullet_count_over_section_maximum_fails_bullets_dump(tmp_path: Path) -> None:
    text = report_scaffold()
    text = _fill_todo(text, "problem-statement", _filled_bullets(9, "problem"))
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "pre-bundle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "bullets-dump" in fail_codes


def test_bullet_over_word_cap_fails_bullet_too_long(tmp_path: Path) -> None:
    long_bullet = "- " + " ".join(f"word{i}" for i in range(25))
    text = _fill_todo(report_scaffold(), "problem-statement", long_bullet)
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "scoping")

    assert verdict.failed is True
    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "bullet-too-long" in fail_codes


def test_directive_line_does_not_trip_bullets_only(tmp_path: Path) -> None:
    replacement = _filled_bullets(3, "problem") + '\n::figure{src="x.json"}'
    text = _fill_todo(report_scaffold(), "problem-statement", replacement)
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "pre-bundle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "bullets-only" not in fail_codes


def test_free_floating_italic_paragraph_in_bullets_section_still_fails_bullets_only(
    tmp_path: Path,
) -> None:
    """A caption is exempt only directly after the embed/directive it
    captions -- an italic paragraph anywhere else is still prose where
    bullets belong."""
    replacement = _filled_bullets(3, "problem") + "\n*just a stray italic note*"
    text = _fill_todo(report_scaffold(), "problem-statement", replacement)
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "pre-bundle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "bullets-only" in fail_codes


def test_caption_directly_after_embed_in_results_does_not_trip_bullets_only(
    tmp_path: Path,
) -> None:
    """The scaffold's own convention -- one italic caption line right after
    an embed -- stays exempt. Exercised in Results, not Validation: Results
    also carries the policy-read paragraph, so `_check_format` actually
    scans this section's bullets (Validation has no text slot to check at
    all, so a caption test there never touches `is_caption`)."""
    text = report_scaffold()
    text = _fill_todo(text, "policy-read", _filled_bullets(3, "policy read"))
    src = _figure_file(tmp_path, "1-result")
    text = _fill_todo(text, "result", f"![result]({src})\n*the run's solved network*")
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "post-oracle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "bullets-only" not in fail_codes


def test_caption_after_blank_line_following_embed_in_results_still_exempt(
    tmp_path: Path,
) -> None:
    """The idiomatic form -- a blank line between the embed and its italic
    caption -- must stay exempt too: `prev` tracks the last non-blank line,
    not the literal previous line."""
    text = report_scaffold()
    text = _fill_todo(text, "policy-read", _filled_bullets(3, "policy read"))
    src = _figure_file(tmp_path, "1-result")
    text = _fill_todo(text, "result", f"![result]({src})\n\n*the run's solved network*")
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "post-oracle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "bullets-only" not in fail_codes


def test_free_floating_italic_in_results_still_fails_bullets_only(
    tmp_path: Path,
) -> None:
    """A caption exemption never covers an italic paragraph that follows a
    bullet, not an embed/directive -- exercised in Results, which (unlike
    Validation) has bullets of its own to check."""
    text = report_scaffold()
    replacement = _filled_bullets(3, "policy read") + "\n*a stray italic note*"
    text = _fill_todo(text, "policy-read", replacement)
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "post-oracle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "bullets-only" in fail_codes


def test_stray_prose_in_figure_only_section_does_not_trip_bullets_only(
    tmp_path: Path,
) -> None:
    """Validation has no prose slot of its own -- a plain descriptive line
    among its figures is not a bullets-format violation."""
    text = _pre_bundle_report(tmp_path)
    text = text.replace(
        "![assumptions](figures/1-assumptions/figure.png)",
        "![assumptions](figures/1-assumptions/figure.png)\n"
        "Note: baseline uses 2025 costs.",
    )
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "pre-bundle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "bullets-only" not in fail_codes


# --- figures -------------------------------------------------------------------


def test_all_figures_embedded_satisfies_figures_validation_at_pre_bundle(
    tmp_path: Path,
) -> None:
    text = _pre_bundle_report(tmp_path)
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "pre-bundle")

    ok_codes = [f.code for f in verdict.findings if f.level == "pass"]
    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "figures-validation" in ok_codes
    assert "figures-validation" not in fail_codes


def test_embed_in_the_todo_instructed_form_satisfies_the_figure_slot(
    tmp_path: Path,
) -> None:
    """A model that follows the TODO literally embeds
    `![...](figures/<figure_id>)` with attach_figure's own figure_id. That
    embed must resolve against a real file under the session dir."""
    text = _fill_all_text_slots()
    for slot_id, name in (
        ("assumptions", "1-assumptions"),
        ("fleet", "2-fleet"),
        ("grid", "3-grid"),
        ("demand", "4-demand"),
    ):
        src = _figure_file(tmp_path, name)
        figure_id = f"{name}/figure.png"
        text = _fill_todo(text, slot_id, f"![{slot_id}](figures/{figure_id})")
        assert src == f"figures/{figure_id}"
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "pre-bundle")

    ok_codes = [f.code for f in verdict.findings if f.level == "pass"]
    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "figures-validation" in ok_codes
    assert "figures-validation" not in fail_codes


def test_missing_figure_embeds_fails_figures_validation(tmp_path: Path) -> None:
    """Required figures with no embed at all fail `figures-<section>`.

    The scaffold's own figure TODO literally contains
    `![<what it shows>](figures/<figure_id>)` as instructional text, so this
    also guards against that template text being miscounted as a hit.
    """
    text = _fill_all_text_slots()
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "pre-bundle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "figures-validation" in fail_codes
    fails = [f for f in verdict.findings if f.code == "figures-validation"]
    assert "found 0" in fails[0].msg


def test_todo_lines_own_example_path_existing_is_still_not_counted_as_a_hit(
    tmp_path: Path,
) -> None:
    """Even when a file happens to exist at the TODO's literal example path
    (`figures/<figure_id>`), the TODO line itself must not be scanned for
    embeds -- it is instructional text, not the model's own writing."""
    text = _fill_all_text_slots()
    literal_dir = tmp_path / "figures" / "<figure_id>"
    literal_dir.parent.mkdir(parents=True, exist_ok=True)
    literal_dir.write_bytes(b"")
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "pre-bundle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    ok_codes = [f.code for f in verdict.findings if f.level == "pass"]
    assert "figures-validation" in fail_codes
    assert "figures-validation" not in ok_codes


def test_embed_pointing_at_a_nonexistent_file_fails(tmp_path: Path) -> None:
    text = _pre_bundle_report(tmp_path)
    # point the assumptions embed at a file that was never written
    text = text.replace(
        "![assumptions](figures/1-assumptions/figure.png)",
        "![assumptions](figures/1-assumptions/does-not-exist.png)",
    )
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "pre-bundle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "figures-validation" in fail_codes
    ok_codes = [f.code for f in verdict.findings if f.level == "pass"]
    assert "figures-validation" not in ok_codes


def test_embed_pointing_outside_figures_dir_fails_even_if_the_file_exists(
    tmp_path: Path,
) -> None:
    """A figure gate only counts an attached figure, not any session file."""
    text = _pre_bundle_report(tmp_path)
    text = text.replace(
        "![assumptions](figures/1-assumptions/figure.png)",
        "![assumptions](report.md)",
    )
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "pre-bundle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "figures-validation" in fail_codes
    ok_codes = [f.code for f in verdict.findings if f.level == "pass"]
    assert "figures-validation" not in ok_codes


def test_plot_directive_line_satisfies_a_due_figure(tmp_path: Path) -> None:
    text = _fill_first_three_figures(tmp_path, _fill_all_text_slots())
    text = _fill_todo(text, "demand", '::plot{src="demand.json"}')
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "pre-bundle")

    ok_codes = [f.code for f in verdict.findings if f.level == "pass"]
    assert "figures-validation" in ok_codes


def test_figure_directive_line_satisfies_a_due_figure(tmp_path: Path) -> None:
    text = _fill_first_three_figures(tmp_path, _fill_all_text_slots())
    text = _fill_todo(text, "demand", '::figure{src="demand.json"}')
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "pre-bundle")

    ok_codes = [f.code for f in verdict.findings if f.level == "pass"]
    assert "figures-validation" in ok_codes


def test_embed_under_figures_still_satisfies_a_due_figure(tmp_path: Path) -> None:
    text = _fill_first_three_figures(tmp_path, _fill_all_text_slots())
    src = _figure_file(tmp_path, "4-demand")
    text = _fill_todo(text, "demand", f"![demand]({src})")
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "pre-bundle")

    ok_codes = [f.code for f in verdict.findings if f.level == "pass"]
    assert "figures-validation" in ok_codes


def test_external_url_embed_does_not_satisfy_a_due_figure(tmp_path: Path) -> None:
    text = _fill_first_three_figures(tmp_path, _fill_all_text_slots())
    text = _fill_todo(text, "demand", "![demand](https://example.com/demand.png)")
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "pre-bundle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    ok_codes = [f.code for f in verdict.findings if f.level == "pass"]
    assert "figures-validation" in fail_codes
    assert "figures-validation" not in ok_codes


def test_leftover_figure_todo_with_embeds_present_still_fails_figures_validation(
    tmp_path: Path,
) -> None:
    """A figure slot's TODO line left in place still counts as unfilled,
    even when a valid embed is appended right after it -- per-slot identity
    is gone, but a forgotten TODO line still blocks that slot."""
    text = _fill_all_text_slots()
    for slot_id, name in (
        ("assumptions", "1-assumptions"),
        ("fleet", "2-fleet"),
        ("grid", "3-grid"),
        ("demand", "4-demand"),
    ):
        src = _figure_file(tmp_path, name)
        todo_line = next(
            ln for ln in text.split("\n") if ln.startswith(f"*TODO ({slot_id}):")
        )
        text = text.replace(todo_line, f"{todo_line}\n![{slot_id}]({src})")
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "pre-bundle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "figures-validation" in fail_codes


def test_duplicate_embed_repeated_counts_once_not_per_due_figure(
    tmp_path: Path,
) -> None:
    """The same attached figure embedded four times must not satisfy all
    four due figures -- only distinct figures count."""
    text = _fill_all_text_slots()
    src = _figure_file(tmp_path, "1-assumptions")
    for slot_id in ("assumptions", "fleet", "grid", "demand"):
        text = _fill_todo(text, slot_id, f"![{slot_id}]({src})")
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "pre-bundle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "figures-validation" in fail_codes


def test_duplicate_directive_repeated_counts_once_not_per_due_figure(
    tmp_path: Path,
) -> None:
    """The same directive line repeated must not satisfy every due figure."""
    text = _fill_all_text_slots()
    for slot_id in ("assumptions", "fleet", "grid", "demand"):
        text = _fill_todo(text, slot_id, '::plot{src="demand.json"}')
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "pre-bundle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "figures-validation" in fail_codes


def test_embed_escaping_session_dir_is_unsatisfied_and_leaks_no_path(
    tmp_path: Path,
) -> None:
    sdir = tmp_path / "session"
    sdir.mkdir()
    outside = tmp_path / "secret"
    outside.mkdir()
    (outside / "figure.png").write_bytes(b"")

    text = _fill_all_text_slots()
    text = _fill_todo(text, "assumptions", "![x](../secret/figure.png)")
    _write(sdir, text)

    verdict = check_report(sdir, "pre-bundle")

    ok_codes = [f.code for f in verdict.findings if f.level == "pass"]
    assert "figures-validation" not in ok_codes
    for finding in verdict.findings:
        assert str(tmp_path) not in finding.msg
        assert str(outside) not in finding.msg


# --- closing paragraph -----------------------------------------------------------


def test_leftover_figure_todo_after_closing_paragraph_does_not_warn_policy_read_last(
    tmp_path: Path,
) -> None:
    """A figure TODO line's own instructional text names an embed pattern,
    but it is not a real figure embed -- even parked after the closing
    paragraph, it must not trigger the policy-read-last warning."""
    text = report_scaffold()
    text = _fill_todo(text, "policy-read", _filled_bullets(3, "policy read"))
    todo_line = next(
        ln for ln in text.split("\n") if ln.startswith("*TODO (dispatch-weeks):")
    )
    # park the still-open dispatch-weeks TODO after the closing paragraph
    text = text.replace(f"{todo_line}\n", "", 1) + f"\n{todo_line}\n"
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "post-oracle")

    warn_codes = [f.code for f in verdict.findings if f.level == "warn"]
    assert "policy-read-last" not in warn_codes


# --- fill order ----------------------------------------------------------------


def test_results_prose_ahead_of_incomplete_earlier_section_fails_fill_order(
    tmp_path: Path,
) -> None:
    text = report_scaffold()
    text = _fill_todo(text, "policy-read", _filled_bullets(3, "policy read"))
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "post-oracle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "fill-order" in fail_codes


# --- repair ----------------------------------------------------------------------


def test_repair_restores_deleted_heading_and_manufactures_no_anchors(
    tmp_path: Path,
) -> None:
    text = report_scaffold().replace("## Policy Context\n", "")
    _write(tmp_path, text)

    verdict = repair_report(tmp_path)

    assert verdict.failed is False
    restored = (tmp_path / "report.md").read_text()
    assert "## Policy Context" in restored
    # nothing but the scaffold note's own comment carries "<!-- z:"
    assert restored.count("<!-- z:") == 1

    recheck = check_report(tmp_path, "scoping")
    assert recheck.failed is False


def test_repair_on_clean_scaffold_is_a_noop(tmp_path: Path) -> None:
    _write(tmp_path, report_scaffold())

    verdict = repair_report(tmp_path)

    assert verdict.failed is False
    ok_codes = [f.code for f in verdict.findings if f.level == "pass"]
    assert "repair" in ok_codes


def test_report_missing_fails(tmp_path: Path) -> None:
    verdict = check_report(tmp_path, "scoping")

    assert verdict.failed is True
    assert verdict.findings[0].code == "report-missing"
    assert str(tmp_path) not in verdict.findings[0].msg


# --- registry citations ---------------------------------------------------------


def test_policy_jargon_in_visible_text_fails_registry_jargon(tmp_path: Path) -> None:
    text = _pre_bundle_report(tmp_path)
    text = text.replace(
        "- policy agreement 0",
        "- policy agreement 0, see targets.csv for detail",
    )
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "pre-bundle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "registry-jargon" in fail_codes


def test_policy_context_without_refs_warns_registry_uncited(tmp_path: Path) -> None:
    text = _pre_bundle_report(tmp_path)
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "pre-bundle")

    warn_codes = [f.code for f in verdict.findings if f.level == "warn"]
    assert "registry-uncited" in warn_codes


def test_policy_context_with_refs_comment_does_not_warn_registry_uncited(
    tmp_path: Path,
) -> None:
    text = _pre_bundle_report(tmp_path)
    text = text.replace(
        "- policy agreement 0",
        f"<!-- refs: regulation.csv {_VALID_RECORD_ID} -->\n- policy agreement 0",
    )
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "pre-bundle", knowledge_root=FIXTURE_ROOT)

    warn_codes = [f.code for f in verdict.findings if f.level == "warn"]
    assert "registry-uncited" not in warn_codes


def test_filled_policy_slot_without_link_warns_source_unlinked(tmp_path: Path) -> None:
    text = _pre_bundle_report(tmp_path)
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "pre-bundle")

    warn_codes = [f.code for f in verdict.findings if f.level == "warn"]
    assert "source-unlinked" in warn_codes


def test_filled_policy_slot_with_markdown_link_does_not_warn_source_unlinked(
    tmp_path: Path,
) -> None:
    text = _pre_bundle_report(tmp_path)
    text = text.replace(
        "- policy agreement 0",
        "- policy agreement 0 [KVBG](https://www.gesetze-im-internet.de/kvbg)",
    )
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "pre-bundle")

    warn_codes = [f.code for f in verdict.findings if f.level == "warn"]
    assert "source-unlinked" not in warn_codes


def test_refs_comment_naming_unknown_id_fails_refs_unresolvable(
    tmp_path: Path,
) -> None:
    text = _pre_bundle_report(tmp_path)
    text = text.replace(
        "- policy agreement 0",
        "<!-- refs: regulation.csv DE-does-not-exist -->\n- policy agreement 0",
    )
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "pre-bundle", knowledge_root=FIXTURE_ROOT)

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "refs-unresolvable" in fail_codes
    unresolvable = [f for f in verdict.findings if f.code == "refs-unresolvable"]
    assert any("DE-does-not-exist" in f.msg for f in unresolvable)


def test_refs_comment_with_no_knowledge_root_yields_refs_skip(tmp_path: Path) -> None:
    text = _pre_bundle_report(tmp_path)
    text = text.replace(
        "- policy agreement 0",
        "<!-- refs: regulation.csv DE-does-not-exist -->\n- policy agreement 0",
    )
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "pre-bundle", knowledge_root=None)

    skip_codes = [f.code for f in verdict.findings if f.level == "skip"]
    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "refs-skip" in skip_codes
    assert "refs-unresolvable" not in fail_codes


def test_refs_entry_with_unknown_table_fails_refs_table(tmp_path: Path) -> None:
    text = _pre_bundle_report(tmp_path)
    text = text.replace(
        "- policy agreement 0",
        "<!-- refs: prices.csv x -->\n- policy agreement 0",
    )
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "pre-bundle", knowledge_root=FIXTURE_ROOT)

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "refs-table" in fail_codes


def test_refs_entry_with_no_record_id_fails_refs_table_even_without_a_root(
    tmp_path: Path,
) -> None:
    """A bare table name with no record id is malformed, not merely
    unresolvable. It must fail regardless of registry availability."""
    text = _pre_bundle_report(tmp_path)
    text = text.replace(
        "- policy agreement 0",
        "<!-- refs: targets.csv -->\n- policy agreement 0",
    )
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "pre-bundle", knowledge_root=None)

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "refs-table" in fail_codes


def test_scaffold_still_has_zero_fails_with_knowledge_root(tmp_path: Path) -> None:
    _write(tmp_path, report_scaffold())

    verdict = check_report(tmp_path, "scoping", knowledge_root=FIXTURE_ROOT)

    assert verdict.failed is False

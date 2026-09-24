"""check_report: the report.md contract, five sections filled as bullets."""

from collections.abc import Callable
from pathlib import Path

from pypsa_app.backend.referee.report import (
    SECTIONS,
    _figure_todo,
    report_scaffold,
)
from pypsa_app.backend.referee.report import check_report as check_report_text
from pypsa_app.backend.referee.report import repair_report as repair_report_text
from pypsa_app.backend.referee.verdict import Stage, Verdict

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"
_VALID_RECORD_ID = "DE-coal-phaseout-2038-kvbg"


def _write(sdir: Path, text: str) -> None:
    (sdir / "report.md").write_text(text)


def check_report(
    sdir: Path,
    stage: Stage,
    knowledge_root: Path | None = None,
    resolver: Callable[[str], bool] | None = None,
) -> Verdict:
    """The oracle over a session dir's report.md, the shape these tests grew
    up with: the text comes off the file; `resolver` says which `::figure`
    ids name a bundle (None keeps the figure check format-only)."""
    return check_report_text(
        (sdir / "report.md").read_text(),
        stage,
        knowledge_root,
        figure_resolver=resolver,
    )


def repair_report(sdir: Path) -> Verdict:
    """Repair sdir/report.md in place, returning the verdict."""
    path = sdir / "report.md"
    repaired, verdict = repair_report_text(path.read_text())
    path.write_text(repaired)
    return verdict


def test_scaffold_roundtrip_has_zero_fails_at_scoping(tmp_path: Path) -> None:
    _write(tmp_path, report_scaffold())

    verdict = check_report(tmp_path, "scoping")

    assert verdict.failed is False


def test_scaffold_has_all_contract_headings_and_anchors() -> None:
    text = report_scaffold(title="Battery sizing for GB 2035")

    assert text.startswith("# Battery sizing for GB 2035")
    for sec in SECTIONS:
        assert sec.heading in text
        if sec.anchor:
            assert sec.anchor in text
        for fig in sec.figures:
            assert fig.anchor in text
        for para in sec.paragraphs:
            assert para.anchor is not None
            assert para.anchor in text


def test_scaffold_directs_figures_to_the_directive_not_an_image_or_plots_path() -> None:
    text = report_scaffold()

    assert "::figure" in text
    assert "attach_figure" not in text
    assert "![" not in text
    assert "plots/" not in text


def test_deleted_heading_fails(tmp_path: Path) -> None:
    text = report_scaffold().replace("## Policy Context\n", "")
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "scoping")

    assert verdict.failed is True
    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "headings" in fail_codes


def test_bullet_over_word_cap_fails_bullet_too_long(tmp_path: Path) -> None:
    long_bullet = "- " + " ".join(f"word{i}" for i in range(25))
    text = report_scaffold().replace(
        "<!-- z:problem-statement -->\n",
        f"<!-- z:problem-statement -->\n{long_bullet}\n",
    )
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "scoping")

    assert verdict.failed is True
    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "bullet-too-long" in fail_codes


def test_deleted_anchor_over_kept_prose_warns_not_fails(tmp_path: Path) -> None:
    bullets = "\n".join(f"- fact {i} about the problem" for i in range(3))
    text = report_scaffold().replace(
        "<!-- z:problem-statement -->\n",
        f"{bullets}\n",
    )
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "pre-bundle")

    warn_codes = [f.code for f in verdict.findings if f.level == "warn"]
    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "anchor-missing" in warn_codes
    assert "prose-missing" not in fail_codes


FIGURE_ID = "0123456789abcdef0123456789abcdef"
FIGURE_LINE = f'::figure{{id="{FIGURE_ID}"}}'


def _filled_bullets(anchor: str, n: int, prefix: str) -> str:
    bullets = "\n".join(f"- {prefix} agreement {i}" for i in range(n))
    return f"{anchor}\n{bullets}\n"


def _pre_bundle_report(tmp_path: Path) -> str:
    text = report_scaffold(title="Battery sizing for GB 2035")
    text = text.replace(
        "<!-- z:problem-statement -->\n",
        _filled_bullets("<!-- z:problem-statement -->", 3, "problem"),
    )
    text = text.replace(
        "<!-- z:modelling-ansatz -->\n",
        _filled_bullets("<!-- z:modelling-ansatz -->", 4, "ansatz"),
    )
    return text.replace(
        "<!-- z:policy-context -->\n",
        _filled_bullets("<!-- z:policy-context -->", 3, "policy"),
    )


def _with_energy_flows(tmp_path: Path, text: str, line: str = FIGURE_LINE) -> str:
    return text.replace(
        "<!-- z:fig-energy-flows -->\n",
        f"<!-- z:fig-energy-flows -->\n{line}\n",
    )


def test_matching_figure_satisfies_required_figure_at_post_oracle(
    tmp_path: Path,
) -> None:
    text = _with_energy_flows(tmp_path, _pre_bundle_report(tmp_path))
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "post-oracle")

    ok_codes = [f.code for f in verdict.findings if f.level == "pass"]
    assert "figure-energy-flows" in ok_codes
    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "figure-energy-flows" not in fail_codes
    # A directive line is a figure, not prose: it never trips bullets-only.
    assert "bullets-only" not in fail_codes


def test_plot_directive_satisfies_a_due_figure(tmp_path: Path) -> None:
    line = '::plot{kind="capacity_bars" network="n1"}'
    _write(tmp_path, _with_energy_flows(tmp_path, _pre_bundle_report(tmp_path), line))

    verdict = check_report(tmp_path, "post-oracle", resolver=lambda _fid: False)

    ok_codes = [f.code for f in verdict.findings if f.level == "pass"]
    assert "figure-energy-flows" in ok_codes


def test_figure_directive_with_a_resolver_checks_the_id(tmp_path: Path) -> None:
    """With a resolver, a `::figure` satisfies its slot only when its id
    names a bundle of the project; an unknown id fails, saying so."""
    _write(tmp_path, _with_energy_flows(tmp_path, _pre_bundle_report(tmp_path)))

    known = check_report(tmp_path, "post-oracle", resolver=lambda fid: fid == FIGURE_ID)
    unknown = check_report(tmp_path, "post-oracle", resolver=lambda _fid: False)

    assert "figure-energy-flows" in [
        f.code for f in known.findings if f.level == "pass"
    ]
    failed = [f for f in unknown.findings if f.level == "fail"]
    assert "figure-energy-flows" in [f.code for f in failed]
    msg = next(f.msg for f in failed if f.code == "figure-energy-flows")
    assert "names no figure of this project" in msg


def test_figure_directive_without_an_id_does_not_satisfy(tmp_path: Path) -> None:
    line = '::figure{caption="flows"}'
    _write(tmp_path, _with_energy_flows(tmp_path, _pre_bundle_report(tmp_path), line))

    verdict = check_report(tmp_path, "post-oracle")

    failed = {f.code: f.msg for f in verdict.findings if f.level == "fail"}
    assert "figure-energy-flows" in failed
    assert 'no id="..."' in failed["figure-energy-flows"]


def test_no_figure_is_required_before_post_oracle(tmp_path: Path) -> None:
    """Nothing runs before the bundle, so no section asks for a figure earlier."""
    _write(tmp_path, _pre_bundle_report(tmp_path))

    verdict = check_report(tmp_path, "pre-bundle")

    assert not verdict.failed
    assert all(sec.required_from == "post-oracle" for sec in SECTIONS if sec.figures)


def test_figure_todo_instructs_a_directive_line() -> None:
    """The scaffold's TODO names the `::figure` directive the report editor
    renders, and carries no angle brackets: the editor's markdown parser
    reads `<word>` inside an HTML comment as a tag and would show the
    comment as prose."""
    fig = next(
        fig for sec in SECTIONS for fig in sec.figures if fig.id == "energy-flows"
    )

    todo = _figure_todo(fig)

    assert "::figure" in todo
    assert "<" not in todo
    assert ">" not in todo
    assert "TODO(energy-flows)" in todo


def test_missing_anchor_figures_fail_even_with_an_unrelated_embed_present(
    tmp_path: Path,
) -> None:
    """The anchor is a figure's identity now that cards are gone. Deleting
    two figures' anchors must not let one embed elsewhere in the section
    satisfy either of them."""
    text = _with_energy_flows(tmp_path, _pre_bundle_report(tmp_path))
    text = text.replace("<!-- z:fig-capacity-map -->\n", "")
    text = text.replace("<!-- z:fig-dispatch-weeks -->\n", "")
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "post-oracle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "figure-energy-flows" not in fail_codes
    assert "figure-capacity-map" in fail_codes
    assert "figure-dispatch-weeks" in fail_codes


def test_repair_restores_deleted_anchor_and_leaves_prose_intact(
    tmp_path: Path,
) -> None:
    bullets = "\n".join(f"- fact {i} about the problem" for i in range(3))
    text = report_scaffold().replace(
        "<!-- z:problem-statement -->\n",
        f"{bullets}\n",
    )
    _write(tmp_path, text)

    verdict = repair_report(tmp_path)

    assert verdict.failed is False
    restored = (tmp_path / "report.md").read_text()
    assert "<!-- z:problem-statement -->" in restored
    for i in range(3):
        assert f"- fact {i} about the problem" in restored

    recheck = check_report(tmp_path, "scoping")
    warn_codes = [f.code for f in recheck.findings if f.level == "warn"]
    assert "anchor-missing" not in warn_codes


def test_repair_on_clean_scaffold_is_a_noop(tmp_path: Path) -> None:
    _write(tmp_path, report_scaffold())

    verdict = repair_report(tmp_path)

    assert verdict.failed is False
    ok_codes = [f.code for f in verdict.findings if f.level == "pass"]
    assert "repair" in ok_codes


def test_image_embed_does_not_satisfy_a_due_figure(tmp_path: Path) -> None:
    """A markdown image is prose to the report editor, never a chart: the
    slot stays unsatisfied and the finding says to paste the directive."""
    line = "![flows](figures/0123456789abcdef0123456789abcdef.json)"
    _write(tmp_path, _with_energy_flows(tmp_path, _pre_bundle_report(tmp_path), line))

    verdict = check_report(tmp_path, "post-oracle")

    ok_codes = [f.code for f in verdict.findings if f.level == "pass"]
    assert "figure-energy-flows" not in ok_codes
    failed = {f.code: f.msg for f in verdict.findings if f.level == "fail"}
    assert "markdown image embed" in failed["figure-energy-flows"]
    assert "::figure" in failed["figure-energy-flows"]


def test_results_prose_ahead_of_incomplete_earlier_section_fails_fill_order(
    tmp_path: Path,
) -> None:
    text = report_scaffold()
    text = text.replace(
        "<!-- z:results-policy-read -->\n",
        _filled_bullets("<!-- z:results-policy-read -->", 3, "policy read"),
    )
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "post-oracle")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "fill-order" in fail_codes


def test_results_prose_with_one_policy_opt_out_bullet_passes_fill_order(
    tmp_path: Path,
) -> None:
    """A session the user brought a network to: no policy frames it, and the
    report still carries Results. One plain opt-out bullet completes Policy
    Context, so the fill-order gate never binds on a missing policy."""
    text = report_scaffold(title="The user's own GB network")
    text = text.replace(
        "<!-- z:problem-statement -->\n",
        _filled_bullets("<!-- z:problem-statement -->", 3, "problem"),
    )
    text = text.replace(
        "<!-- z:modelling-ansatz -->\n",
        _filled_bullets("<!-- z:modelling-ansatz -->", 4, "ansatz"),
    )
    text = text.replace(
        "<!-- z:policy-context -->\n",
        "<!-- z:policy-context -->\n- No policy target or rule frames this session.\n",
    )
    text = text.replace(
        "<!-- z:results-policy-read -->\n",
        _filled_bullets("<!-- z:results-policy-read -->", 1, "headline"),
    )
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "scoping")

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "fill-order" not in fail_codes
    assert not verdict.failed


def test_results_prose_with_empty_policy_context_still_fails_fill_order(
    tmp_path: Path,
) -> None:
    text = report_scaffold(title="The user's own GB network")
    text = text.replace(
        "<!-- z:problem-statement -->\n",
        _filled_bullets("<!-- z:problem-statement -->", 3, "problem"),
    )
    text = text.replace(
        "<!-- z:modelling-ansatz -->\n",
        _filled_bullets("<!-- z:modelling-ansatz -->", 4, "ansatz"),
    )
    text = text.replace(
        "<!-- z:results-policy-read -->\n",
        _filled_bullets("<!-- z:results-policy-read -->", 1, "headline"),
    )
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "scoping")

    fill = [f for f in verdict.findings if f.code == "fill-order"]
    assert [f.level for f in fill] == ["fail"]
    assert "## Policy Context" in fill[0].msg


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
    refs_comment = f"<!-- refs: regulation.csv {_VALID_RECORD_ID} -->\n"
    text = text.replace(
        "<!-- z:policy-context -->\n",
        f"<!-- z:policy-context -->\n{refs_comment}",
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
        "<!-- z:policy-context -->\n",
        "<!-- z:policy-context -->\n<!-- refs: regulation.csv DE-does-not-exist -->\n",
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
        "<!-- z:policy-context -->\n",
        "<!-- z:policy-context -->\n<!-- refs: regulation.csv DE-does-not-exist -->\n",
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
        "<!-- z:policy-context -->\n",
        "<!-- z:policy-context -->\n<!-- refs: prices.csv x -->\n",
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
        "<!-- z:policy-context -->\n",
        "<!-- z:policy-context -->\n<!-- refs: targets.csv -->\n",
    )
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "pre-bundle", knowledge_root=None)

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "refs-table" in fail_codes


def test_scaffold_still_has_zero_fails_with_knowledge_root(tmp_path: Path) -> None:
    _write(tmp_path, report_scaffold())

    verdict = check_report(tmp_path, "scoping", knowledge_root=FIXTURE_ROOT)

    assert verdict.failed is False

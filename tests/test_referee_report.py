"""check_report: the report.md contract, five sections filled as bullets."""

from pathlib import Path

from pypsa_app.backend.referee.report import (
    SECTIONS,
    _figure_todo,
    parse_entity_refs,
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
    sdir: Path, stage: Stage, knowledge_root: Path | None = None
) -> Verdict:
    """The oracle over a session dir's report.md, the shape these tests grew
    up with: the text comes off the file, figure embeds resolve under sdir."""
    return check_report_text(
        (sdir / "report.md").read_text(), stage, knowledge_root, session_dir=sdir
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


def test_scaffold_directs_figures_to_attach_figure_not_a_plots_path() -> None:
    text = report_scaffold()

    assert "attach_figure" in text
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


def _figure_file(sdir: Path, name: str) -> str:
    """Write an empty figure file under sdir/figures/<name>/figure.png."""
    fig_dir = sdir / "figures" / name
    fig_dir.mkdir(parents=True)
    (fig_dir / "figure.png").write_bytes(b"")
    return f"figures/{name}/figure.png"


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


def _with_energy_flows(tmp_path: Path, text: str) -> str:
    src = _figure_file(tmp_path, "1-energy_flows")
    return text.replace(
        "<!-- z:fig-energy-flows -->\n",
        f"<!-- z:fig-energy-flows -->\n![flows]({src})\n",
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


def test_no_figure_is_required_before_post_oracle(tmp_path: Path) -> None:
    """Nothing runs before the bundle, so no section asks for a figure earlier."""
    _write(tmp_path, _pre_bundle_report(tmp_path))

    verdict = check_report(tmp_path, "pre-bundle")

    assert not verdict.failed
    assert all(sec.required_from == "post-oracle" for sec in SECTIONS if sec.figures)


def test_figure_todo_instructs_embedding_under_the_figures_prefix() -> None:
    """The scaffold's TODO must match how attach_figure's figure_id resolves:
    session-relative under `figures/`, never the bare figure_id."""
    fig = next(
        fig for sec in SECTIONS for fig in sec.figures if fig.id == "energy-flows"
    )

    todo = _figure_todo(fig)

    assert "](figures/<figure_id>)" in todo


def test_embed_in_the_todo_instructed_form_satisfies_the_figure_slot(
    tmp_path: Path,
) -> None:
    """A model that follows the TODO literally embeds
    `![...](figures/<figure_id>)` with attach_figure's own figure_id. That
    embed must resolve against a real file under the session dir."""
    figure_id = "1-energy_flows/figure.png"
    fig_dir = tmp_path / "figures" / "1-energy_flows"
    fig_dir.mkdir(parents=True)
    (fig_dir / "figure.png").write_bytes(b"")

    text = report_scaffold(title="Battery sizing for GB 2035")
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
        _filled_bullets("<!-- z:policy-context -->", 3, "policy"),
    )
    text = text.replace(
        "<!-- z:fig-energy-flows -->\n",
        f"<!-- z:fig-energy-flows -->\n![flows](figures/{figure_id})\n",
    )
    _write(tmp_path, text)

    verdict = check_report(tmp_path, "post-oracle")

    ok_codes = [f.code for f in verdict.findings if f.level == "pass"]
    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "figure-energy-flows" in ok_codes
    assert "figure-energy-flows" not in fail_codes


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


def test_embed_escaping_session_dir_is_unsatisfied_and_leaks_no_path(
    tmp_path: Path,
) -> None:
    sdir = tmp_path / "session"
    sdir.mkdir()
    outside = tmp_path / "secret"
    outside.mkdir()
    (outside / "figure.png").write_bytes(b"")

    text = report_scaffold(title="Battery sizing for GB 2035")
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
        _filled_bullets("<!-- z:policy-context -->", 3, "policy"),
    )
    text = text.replace(
        "<!-- z:fig-energy-flows -->\n",
        "<!-- z:fig-energy-flows -->\n![x](../secret/figure.png)\n",
    )
    _write(sdir, text)

    verdict = check_report(sdir, "post-oracle")

    ok_codes = [f.code for f in verdict.findings if f.level == "pass"]
    assert "figure-energy-flows" not in ok_codes
    for finding in verdict.findings:
        assert str(tmp_path) not in finding.msg
        assert str(outside) not in finding.msg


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

    verdict = check_report_text(
        text, "scoping", entity_resolver=lambda refs: {("run", "a")}
    )

    fail_codes = [f.code for f in verdict.findings if f.level == "fail"]
    assert "entity-ref-unresolvable" in fail_codes
    finding = next(f for f in verdict.findings if f.code == "entity-ref-unresolvable")
    assert ':run{id="a"}' in finding.msg


def test_resolved_ref_records_no_entity_ref_finding() -> None:
    text = 'body\n:run{id="a"}\n'

    verdict = check_report_text(text, "scoping", entity_resolver=lambda refs: set())

    codes = [f.code for f in verdict.findings if f.code.startswith("entity-ref-")]
    assert codes == []


def test_refs_present_without_a_resolver_yields_entity_ref_skip() -> None:
    text = 'body\n:run{id="a"}\n'

    verdict = check_report_text(text, "scoping")

    skip_codes = [f.code for f in verdict.findings if f.level == "skip"]
    assert "entity-ref-skip" in skip_codes


def test_no_refs_and_no_resolver_records_no_entity_ref_finding() -> None:
    text = "body with no refs at all\n"

    verdict = check_report_text(text, "scoping")

    codes = [f.code for f in verdict.findings if f.code.startswith("entity-ref-")]
    assert codes == []

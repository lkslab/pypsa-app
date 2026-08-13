"""Markdown to report content conversion."""

from pypsa_app.backend.services.agent_report import markdown_to_report_content


def test_sections_split_on_h2() -> None:
    md = "# Title\nIntro text.\n\n## Findings\nSome findings.\n\n## Conclusion\nDone."
    content = markdown_to_report_content(md)
    assert content.version == 2
    titles = [s.title for s in content.sections]
    assert titles == ["", "Findings", "Conclusion"]
    assert content.sections[0].blocks[0].text == "Intro text."
    assert content.sections[1].blocks[0].text == "Some findings."


def test_empty_markdown_yields_one_empty_section() -> None:
    content = markdown_to_report_content("")
    assert len(content.sections) == 1
    assert content.sections[0].blocks[0].text == ""


def test_block_ids_are_unique() -> None:
    content = markdown_to_report_content("## A\nx\n## B\ny")
    ids = [b.id for s in content.sections for b in s.blocks] + [
        s.id for s in content.sections
    ]
    assert len(ids) == len(set(ids))

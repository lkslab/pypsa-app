"""Turn agent markdown into a report document.

Kept dumb on purpose. Headings become sections and everything else is prose in
text blocks. Chart and KPI fences can come later since the schema has them.
"""

import uuid

from pypsa_app.backend.schemas.report import ReportContent, Section, TextBlock


def _block_id() -> str:
    return uuid.uuid4().hex[:8]


def _section(title: str, lines: list[str]) -> Section:
    text = "\n".join(lines).strip()
    return Section(
        id=_block_id(),
        title=title,
        blocks=[TextBlock(type="text", id=_block_id(), text=text)],
    )


def markdown_to_report_content(markdown: str) -> ReportContent:
    sections: list[Section] = []
    title = ""
    buf: list[str] = []
    started = False

    for line in markdown.splitlines():
        if line.startswith("# ") and not started and not buf:
            continue
        if line.startswith("## "):
            if started or any(entry.strip() for entry in buf):
                sections.append(_section(title, buf))
            title = line[3:].strip()
            buf = []
            started = True
            continue
        buf.append(line)

    sections.append(_section(title, buf))
    return ReportContent(sections=sections)

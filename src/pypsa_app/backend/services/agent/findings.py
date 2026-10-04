"""Findings: the session's plots-only report, curated block by block.

The session's report row (`AgentSession.report_id`, created lazily and
named "Findings") is a best-of of the charts the chat produced. The active
agent keeps it current through the findings back channel: one block per
chart, added when a turn draws a significant figure, swapped when a nicer
version supersedes it, never both. The model supplies a headline, a gist,
an optional note and the figure id; this module owns the markdown.

One block renders as

    ### <headline>
    <gist>
    ::figure{id="<32hex>" title="" subtitle="" caption="<note>"}

`title=""`, `subtitle=""` and `caption` are always written: the report
editor's chart frame falls back to the bundle's own meta for any attribute
left out, and the headline above the chart must not repeat inside it. The
gist line is left out when empty. Blocks are separated by one blank line
and the document carries no title line (the row's name is the title).

Parsing is tolerant, so the user can write around the blocks: every
`::figure` line with a 32-hex id is a block, keyed by that id; its span
reaches up to the `### ` heading directly above it when only plain lines
sit between (those lines are the gist), otherwise it is the directive line
alone. Everything outside a span is preserved verbatim on every write.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pydantic import BaseModel

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.services.agent.session_report import (
    ensure_session_report,
    session_report,
)
from pypsa_app.backend.services.figure_bundles import bundle_exists
from pypsa_app.backend.services.projects.workdir import read_report_file
from pypsa_app.backend.services.report import save_report

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession, Project, Report

_HEADING_RE = re.compile(r"^###\s+(?P<text>.*\S)\s*$")
_ANY_HEADING_RE = re.compile(r"^#{1,6}\s")
_DIRECTIVE_RE = re.compile(r"^::figure\{(?P<attrs>[^}]*)\}\s*$")
_ANY_DIRECTIVE_RE = re.compile(r"^::[A-Za-z]")
_FENCE_RE = re.compile(r"^\s*```")
_ATTR_RE = re.compile(r'(?P<key>[A-Za-z_][\w-]*)="(?P<value>(?:\\.|[^"\\])*)"')
_FIGURE_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_WHITESPACE_RE = re.compile(r"\s+")


class FindingsBlock(BaseModel):
    """One chart in Findings: its headline, gist and note, keyed by figure id."""

    figure_id: str
    headline: str
    gist: str
    note: str | None = None


class FindingsError(DomainError):
    """A block was refused: the figure is already in Findings, or is not a
    bundle of the project."""

    status_code = 422


class FindingNotFoundError(DomainError):
    """No block in Findings carries the figure id."""

    status_code = 404


@dataclass(frozen=True)
class _Span:
    start: int  # first line of the block
    end: int  # one past the directive line
    block: FindingsBlock


def _attr(value: str) -> str:
    """An attribute value fit for one directive line: whitespace collapsed,
    double quotes replaced, so the line stays one line and stays parseable."""
    return _WHITESPACE_RE.sub(" ", value).replace('"', "'").strip()


def _headline(value: str) -> str:
    """A headline fit for one heading line: leading `#` stripped so a model
    that writes its own heading marker does not nest one inside ours."""
    return _WHITESPACE_RE.sub(" ", value).strip().lstrip("#").strip()


def render_block(block: FindingsBlock) -> str:
    """The block's markdown, exactly the shape the module doc shows."""
    lines = [f"### {_headline(block.headline)}"]
    gist = _WHITESPACE_RE.sub(" ", block.gist).strip()
    if gist:
        lines.append(gist)
    note = _attr(block.note or "")
    lines.append(
        f'::figure{{id="{block.figure_id}" title="" subtitle="" caption="{note}"}}'
    )
    return "\n".join(lines)


def _parse_attrs(src: str) -> dict[str, str]:
    return {
        m.group("key"): m.group("value").replace('\\"', '"')
        for m in _ATTR_RE.finditer(src)
    }


def _is_plain(line: str) -> bool:
    """A line that may sit between a headline and its directive as gist."""
    return not (
        _ANY_HEADING_RE.match(line)
        or _ANY_DIRECTIVE_RE.match(line)
        or _FENCE_RE.match(line)
    )


def _spans(lines: list[str]) -> list[_Span]:
    spans: list[_Span] = []
    for index, line in enumerate(lines):
        match = _DIRECTIVE_RE.match(line)
        if match is None:
            continue
        attrs = _parse_attrs(match.group("attrs"))
        figure_id = attrs.get("id", "")
        if not _FIGURE_ID_RE.match(figure_id):
            continue
        # Walk upward over blank and plain lines to the heading, if any.
        start = index
        cursor = index - 1
        gist_lines: list[str] = []
        headline = ""
        while cursor >= 0:
            above = lines[cursor]
            if not above.strip():
                cursor -= 1
                continue
            heading = _HEADING_RE.match(above)
            if heading is not None:
                headline = heading.group("text")
                start = cursor
                break
            if not _is_plain(above):
                break
            gist_lines.insert(0, above.strip())
            cursor -= 1
        if not headline:
            start = index
            gist_lines = []
        # A span never reaches into the previous block.
        if spans and start < spans[-1].end:
            start = index
            headline = ""
            gist_lines = []
        note = attrs.get("caption") or None
        spans.append(
            _Span(
                start=start,
                end=index + 1,
                block=FindingsBlock(
                    figure_id=figure_id,
                    headline=headline,
                    gist=" ".join(gist_lines),
                    note=note,
                ),
            )
        )
    return spans


def parse_blocks(markdown: str) -> list[FindingsBlock]:
    """The blocks a Findings document holds, in document order."""
    return [span.block for span in _spans(markdown.splitlines())]


def _text(report: Report | None) -> str:
    if report is None:
        return ""
    return read_report_file(report.project, report.id)


def findings_text(db: Session, session: AgentSession) -> str:
    """The document as it stands, "" before the first write; never creates."""
    return _text(session_report(db, session))


def list_blocks(db: Session, session: AgentSession) -> list[FindingsBlock]:
    return parse_blocks(findings_text(db, session))


def _require_bundle(project: Project, figure_id: str) -> None:
    if not bundle_exists(project, figure_id):
        msg = f"{figure_id} is not a figure of this project"
        raise FindingsError(msg)


def _write(db: Session, session: AgentSession, text: str) -> Report:
    report = ensure_session_report(db, session)

    def conflict(_current: Report) -> Exception:
        msg = "Findings changed while writing; re-read and retry the change"
        return FindingsError(msg)

    return save_report(
        db,
        report,
        expected=report.updated_at,
        name=None,
        markdown=text,
        conflict=conflict,
    )


def _current(db: Session, session: AgentSession) -> tuple[str, list[_Span]]:
    """The document re-read from disk (the human editor may have saved) and
    its spans."""
    report = session_report(db, session)
    if report is not None:
        db.refresh(report)
    text = _text(report)
    return text, _spans(text.splitlines())


def _find(spans: list[_Span], figure_id: str) -> _Span:
    for span in spans:
        if span.block.figure_id == figure_id:
            return span
    msg = f"{figure_id} is not in Findings"
    raise FindingNotFoundError(msg)


def _splice(text: str, span: _Span, replacement: str | None) -> str:
    """The document with the span's lines replaced, or removed together
    with one adjacent blank line so no double blank remains."""
    lines = text.splitlines()
    if replacement is not None:
        return "\n".join(
            [*lines[: span.start], *replacement.splitlines(), *lines[span.end :]]
        )
    end = span.end
    if end < len(lines) and not lines[end].strip():
        end += 1
    elif span.start > 0 and not lines[span.start - 1].strip():
        return "\n".join([*lines[: span.start - 1], *lines[end:]])
    return "\n".join([*lines[: span.start], *lines[end:]])


def _finish(text: str) -> str:
    text = text.strip("\n")
    return text + "\n" if text else ""


def add_block(
    db: Session,
    session: AgentSession,
    *,
    figure_id: str,
    headline: str,
    gist: str = "",
    note: str | None = None,
) -> Report:
    """Append a block, refusing a figure already in Findings or unknown to
    the project. The first write creates the session's report row."""
    _require_bundle(session.project, figure_id)
    text, spans = _current(db, session)
    if any(span.block.figure_id == figure_id for span in spans):
        msg = f"{figure_id} is already in Findings; use replace_finding to change it"
        raise FindingsError(msg)
    block = render_block(
        FindingsBlock(figure_id=figure_id, headline=headline, gist=gist, note=note)
    )
    body = text.rstrip("\n")
    new_text = f"{body}\n\n{block}" if body else block
    return _write(db, session, _finish(new_text))


def replace_block(
    db: Session,
    session: AgentSession,
    figure_id: str,
    *,
    new_figure_id: str | None = None,
    headline: str | None = None,
    gist: str | None = None,
    note: str | None = None,
) -> Report:
    """Rewrite one block in place: a new figure id (a nicer chart drawn as a
    new bundle), new words, or both. A field left None keeps the block's
    current text; the same id or None keeps the chart (a redraw that kept
    its id already shows the new chart)."""
    text, spans = _current(db, session)
    span = _find(spans, figure_id)
    target = figure_id
    if new_figure_id is not None and new_figure_id != figure_id:
        _require_bundle(session.project, new_figure_id)
        if any(s.block.figure_id == new_figure_id for s in spans):
            msg = f"{new_figure_id} is already in Findings"
            raise FindingsError(msg)
        target = new_figure_id
    current = span.block
    block = FindingsBlock(
        figure_id=target,
        headline=current.headline if headline is None else headline,
        gist=current.gist if gist is None else gist,
        note=current.note if note is None else note,
    )
    return _write(db, session, _finish(_splice(text, span, render_block(block))))


def remove_block(db: Session, session: AgentSession, figure_id: str) -> Report:
    """Delete one block, leaving everything around it as it was."""
    text, spans = _current(db, session)
    span = _find(spans, figure_id)
    return _write(db, session, _finish(_splice(text, span, None)))

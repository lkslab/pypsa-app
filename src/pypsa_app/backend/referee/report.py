"""The report contract: typed Python spec for zygon's contracts/REPORT.schema.yaml.

report.md is a session's deliverable: one report row, five sections filled in
a fixed order, prose capped as bullets. `SECTIONS` transcribes the schema
(section order, bullet limits, figure specs, stage gates) so it exists
exactly once. `report_scaffold` renders the empty skeleton a fresh session's
report starts from, `check_report` is the pure oracle (text in, `Verdict`
out), and `repair_report` restores a missing heading without touching prose.

Ported from zygon's referee/check_report.py, replacing the loaded YAML dict
with the SECTIONS spec below and the print-based Report with Verdict.

Not ported from zygon, the --init/--repair CLI (callers own writing
report_scaffold()'s output to the report row).

The report's title lives on the `Report` row's own `name`, never in the
markdown body, so there is no H1 to check here.

Sections are matched by exact H2 heading text, never by an anchor. A slot's
only identity while unfilled is its `*TODO (<slot-id>): ...*` line (see
`_TODO_RE`), and filling it means deleting that line and writing the content
in the section. Bullet counts and figure counts are checked at section level,
not per slot, since nothing marks where inside a section one slot ends and
the next begins once the TODO line is gone.

A required figure is satisfied only by a `::plot{...}` or `::figure{...}`
directive line (Tasks 2/3's deterministic plot and custom-figure syntax),
deduped on the stripped line. A markdown image embed is not a figure, just
prose -- it carries no special exemption from the bullets-only check either.
"""

import re
import textwrap
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel, Field

from pypsa_app.backend.referee.citations import (
    TABLE_FILES,
    parse_refs,
    unresolved_refs,
)
from pypsa_app.backend.referee.verdict import Stage, Verdict

_SCAFFOLD_NOTE = (
    "the five sections below are the report contract. Bullets only; "
    "confirmed content lands in its section the turn it is confirmed "
    "(Results alone waits for the run). Each slot carries one "
    "*TODO (...): ...* line -- delete it once the slot is written, never "
    "claim a section is done while one of its TODO lines is still there."
)
_EXTRA_MARKER = '<!-- z:extra reason="..." -->'

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}(?=[^`]*$)|~{3,})")
_BULLET_RE = re.compile(r"^- \S")
_EXTRA_RE = re.compile(r'<!--\s*z:extra\s+reason\s*=\s*"([^"]*)"\s*-->')
_TODO_RE = re.compile(r"^\*TODO \(([a-z0-9-]+)\): .*\*$")
_DIRECTIVE_RE = re.compile(r"^::(plot|figure)\{.*\}\s*$")
_STAGE_ORDER: tuple[Stage, ...] = ("scoping", "pre-bundle", "post-oracle")
_H2_LEVEL = 2

# Provenance vocabulary for the policy registry, allowed only in the
# machine-facing refs comment, never in the report's visible text.
REGISTRY_MARKS = (
    "record_id",
    "targets.csv",
    "regulation.csv",
    "subsidies.csv",
    "assets.csv",
)
# Adds the word `registry` itself, checked only against the visible text.
JARGON_MARKS = (*REGISTRY_MARKS, "registry")
_REFS_TABLES = TABLE_FILES
_SOURCE_LINK_RE = re.compile(r"\]\(https?://")

# Inline entity references, e.g. `:run{id="..."}`. Distinct from the refs
# comment above, which cites a policy-registry row, not an app entity.
ENTITY_REF_KINDS: frozenset[str] = frozenset({"run", "network", "report"})
EntityRef = tuple[str, str]  # (kind, id) as written
# Returns the UNRESOLVED subset of the refs it is handed. The referee stays
# import-free of services, so a caller with a db injects this itself.
EntityResolver = Callable[[list[EntityRef]], set[EntityRef]]
_ENTITY_REF_RE = re.compile(
    r":(" + "|".join(sorted(ENTITY_REF_KINDS)) + r')\{id="([^"\n]*)"\}'
)


# ── contract spec ────────────────────────────────────────────────────────────
class BulletLimits(BaseModel):
    """Bullet-count and per-bullet word caps for one text slot."""

    min: int = 1
    max: int | None = None
    max_words: int | None = None


class SlotSpec(BaseModel):
    """One checked bullets slot: a section's own prose, or one paragraph.

    `id` is set for paragraphs (a section may carry several). A section's
    own prose slot instead reuses the enclosing SectionSpec's id, exactly as
    zygon's schema nests it.
    """

    id: str | None = None
    bullets: BulletLimits = Field(default_factory=BulletLimits)
    cites: str | None = None
    todo: str | None = None
    position: str | None = None  # "last" means this paragraph closes its section


class FigureSpec(BaseModel):
    """One required figure: a `::plot{...}`/`::figure{...}` directive line."""

    id: str
    shows: str = ""


class SectionSpec(BaseModel):
    """One H2 section of report.md: id, heading, and when it becomes due."""

    id: str
    heading: str
    required_from: Stage
    gated: bool = False
    prose: SlotSpec | None = None
    figures: list[FigureSpec] = Field(default_factory=list)
    paragraphs: list[SlotSpec] = Field(default_factory=list)


SECTIONS: tuple[SectionSpec, ...] = (
    SectionSpec(
        id="problem-statement",
        heading="## Problem Statement",
        required_from="pre-bundle",
        prose=SlotSpec(
            bullets=BulletLimits(min=3, max=8, max_words=20),
            todo=(
                "bullets ONLY, one short sentence per bullet, max 20 words. "
                "The user's question in the user's words, the decision "
                "behind it, and what counts as an answer. No modelling "
                "vocabulary here. Confirmed facts only; rewrite the list as "
                "agreement sharpens, never append a log."
            ),
        ),
    ),
    SectionSpec(
        id="modelling-ansatz",
        heading="## Modelling Ansatz",
        required_from="pre-bundle",
        prose=SlotSpec(
            bullets=BulletLimits(min=4, max=12, max_words=22),
            todo=(
                "bullets ONLY, every modelling agreement: the model (named "
                "plainly), country, topic, foresight mode and planning "
                "horizon(s), spatial/temporal resolution or named variant, "
                "the emissions cap or its explicit absence, signed-off "
                "techno-economic assumptions, methods cited. One confirmed "
                "agreement per bullet."
            ),
        ),
    ),
    SectionSpec(
        id="policy-context",
        heading="## Policy Context",
        required_from="pre-bundle",
        prose=SlotSpec(
            bullets=BulletLimits(min=3, max=8, max_words=24),
            cites="policy",
            todo=(
                "bullets ONLY, the targets, rules or subsidies that make "
                "this question live. Cite user-facing: each load-bearing "
                "fact carries a markdown link to its source. Say plainly "
                "when nothing covers this country or technology."
            ),
        ),
    ),
    SectionSpec(
        id="validation",
        heading="## Validation",
        required_from="pre-bundle",
        figures=[
            FigureSpec(
                id="assumptions",
                shows="the techno-economics the optimiser actually sees",
            ),
            FigureSpec(
                id="fleet",
                shows="the brownfield fleet on the map, what is already built, where",
            ),
            FigureSpec(
                id="grid",
                shows="the network the study runs on, nodes and corridors",
            ),
            FigureSpec(
                id="demand",
                shows="the demand time series the study will optimize against",
            ),
        ],
    ),
    SectionSpec(
        id="results",
        heading="## Results",
        required_from="post-oracle",
        gated=True,
        figures=[
            FigureSpec(
                id="result",
                shows="the run's own solved network",
            ),
            FigureSpec(
                id="capacity-map",
                shows="the run's optimised fleet on the map",
            ),
            FigureSpec(
                id="energy-flows",
                shows="the whole-system Sankey of at least one run",
            ),
            FigureSpec(
                id="dispatch-weeks",
                shows="how the run meets demand hour by hour",
            ),
        ],
        paragraphs=[
            SlotSpec(
                id="policy-read",
                bullets=BulletLimits(min=3, max=8, max_words=24),
                cites="policy",
                position="last",
                todo=(
                    "bullets ONLY, the run's headline numbers set against "
                    "this country's actual targets and rules. Directional, "
                    "not a verdict: say so."
                ),
            ),
        ],
    ),
)


def _due(stage: Stage, required_from: Stage) -> bool:
    return _STAGE_ORDER.index(stage) >= _STAGE_ORDER.index(required_from)


# ── scaffold ─────────────────────────────────────────────────────────────────
def _comment(body: str, indent: str = "") -> list[str]:
    """One HTML comment, wrapped. Invisible in the rendered report."""
    text = " ".join(body.split())
    wrapped = textwrap.wrap(text, width=72 - len(indent)) or [""]
    if len(wrapped) == 1:
        return [f"{indent}<!-- {wrapped[0]} -->"]
    return (
        [f"{indent}<!-- {wrapped[0]}"]
        + [f"{indent}{ln}" for ln in wrapped[1:-1]]
        + [f"{indent}{wrapped[-1]} -->"]
    )


def _todo_line(slot_id: str, text: str) -> str:
    """One visible TODO line: a slot's whole identity while unfilled."""
    return f"*TODO ({slot_id}): {text}*"


def _figure_todo(fig: FigureSpec) -> str:
    """The scaffold's instruction for one required figure slot."""
    return (
        f"{fig.shows} -- put one `::plot{{...}}` line here (render_plot "
        f'returns the exact line) or one `::figure{{id="..."}}` line from '
        f'create_figure, with a caption="..." attribute.'
    )


def _section_todos(sec: SectionSpec) -> list[tuple[str, str]]:
    """(slot_id, todo text) for every slot this section scaffolds, in order."""
    todos: list[tuple[str, str]] = []
    if sec.prose is not None:
        todos.append((sec.id, sec.prose.todo or ""))
    todos.extend((fig.id, _figure_todo(fig)) for fig in sec.figures)
    todos.extend((para.id or "", para.todo or "") for para in sec.paragraphs)
    return todos


def report_scaffold() -> str:
    """Render the empty skeleton a fresh session's report starts from.

    No title line: the report's name lives on the `Report` row, not in the
    markdown body.
    """
    out = _comment(f"z:scaffold -- {_SCAFFOLD_NOTE}")
    for sec in SECTIONS:
        out += ["", sec.heading, ""]
        out += [_todo_line(slot_id, text) for slot_id, text in _section_todos(sec)]
    return "\n".join(out).rstrip() + "\n"


# ── parsing ──────────────────────────────────────────────────────────────────
def _blank_fences(lines: list[str]) -> list[str]:
    """Blank every fenced block, delimiters included, keeping the line count.

    A fence closes on a run of its opener's character at least as long as
    the opener. One never closed runs to the end.
    """
    out: list[str] = []
    fence: str | None = None
    for line in lines:
        if fence is None:
            m = _FENCE_RE.match(line)
            if m:
                fence = m.group(1)
                out.append("")
                continue
            out.append(line)
            continue
        out.append("")
        if re.fullmatch(rf" {{0,3}}{re.escape(fence[0])}{{{len(fence)},}}\s*", line):
            fence = None
    return out


def _headings_of(lines: list[str]) -> list[tuple[int, int, str]]:
    """(index, level, text) for every real heading, not commented."""
    out: list[tuple[int, int, str]] = []
    for i, line in enumerate(_strip_comments(lines)):
        m = _HEADING_RE.match(line)
        if m:
            out.append((i, len(m.group(1)), m.group(2).strip()))
    return out


def _sections_of(
    lines: list[str], heads: list[tuple[int, int, str]]
) -> tuple[dict[str, tuple[int, int]], list[str]]:
    """{'## Title': (start, end)} line spans for every H2."""
    h2 = [(i, f"## {text}") for i, level, text in heads if level == _H2_LEVEL]
    spans: dict[str, tuple[int, int]] = {}
    for k, (i, head) in enumerate(h2):
        end = h2[k + 1][0] if k + 1 < len(h2) else len(lines)
        spans.setdefault(head, (i, end))
    return spans, [head for _, head in h2]


def _strip_comments(lines: list[str]) -> list[str]:
    """Blank out HTML comments, keeping the line count so indices stay valid."""
    out: list[str] = []
    inside = False
    for raw_line in lines:
        line = raw_line
        if inside:
            end = line.find("-->")
            if end < 0:
                out.append("")
                continue
            line, inside = line[end + 3 :], False
        while True:
            start = line.find("<!--")
            if start < 0:
                break
            end = line.find("-->", start + 4)
            if end < 0:
                line, inside = line[:start], True
                break
            line = line[:start] + " " + line[end + 3 :]
        out.append(line)
    return out


def _todo_index(lines: list[str]) -> dict[str, int]:
    """slot_id -> line index of its still-live TODO line, first match wins."""
    idx: dict[str, int] = {}
    for i, line in enumerate(lines):
        m = _TODO_RE.match(line)
        if m and m.group(1) not in idx:
            idx[m.group(1)] = i
    return idx


def _section_bullets(
    lines: list[str], span: tuple[int, int]
) -> tuple[list[int], list[str]]:
    """(per-bullet word counts, offending lines) for a section's whole body.

    TODO lines and directive lines are transparent to this scan, they carry
    no prose to check. Anything else, including a markdown image embed, is
    prose where bullets belong.
    """
    bullets: list[int] = []
    bad: list[str] = []
    for line in _strip_comments(lines[span[0] + 1 : span[1]]):
        skip = (
            _HEADING_RE.match(line) or _TODO_RE.match(line) or _DIRECTIVE_RE.match(line)
        )
        if not skip and line.strip():
            if _BULLET_RE.match(line):
                bullets.append(len(line.strip()[1:].split()))
            elif line[:1] in (" ", "\t") and bullets:
                bullets[-1] += len(line.split())
            else:
                bad.append(line.strip())
    return bullets, bad


# ── figure checks ────────────────────────────────────────────────────────────
def _figure_satisfactions(body: list[str]) -> int:
    """Count of distinct due figures satisfied in a section's body.

    A line satisfies a due figure only as a `::plot{...}`/`::figure{...}`
    directive; a markdown image embed is not a figure, just prose. Two
    identical directive lines count once, not twice, dedup is on the
    stripped line. A TODO line is never scanned, since its own instructional
    text names the directive syntax as an example, not a real one.
    """
    satisfied: set[str] = set()
    for line in _strip_comments(body):
        if _TODO_RE.match(line):
            continue
        if _DIRECTIVE_RE.match(line):
            satisfied.add(line.strip())
    return len(satisfied)


# ── the survey: per-section facts, computed once ────────────────────────────
def _section_text_slots(sec: SectionSpec) -> list[tuple[str, SlotSpec]]:
    """(slot_id, spec) for every checked text slot of a section."""
    out: list[tuple[str, SlotSpec]] = []
    if sec.prose is not None:
        out.append((sec.id, sec.prose))
    out.extend((para.id or "", para) for para in sec.paragraphs)
    return out


def _section_slot_ids(sec: SectionSpec) -> list[str]:
    """Every slot id (text and figure) belonging to this section."""
    return [i for i, _ in _section_text_slots(sec)] + [fig.id for fig in sec.figures]


def _bullets_needed(sec: SectionSpec) -> tuple[int, int | None, int | None]:
    """(total min bullets, total max bullets or None, per-bullet word cap)."""
    slots = [spec for _, spec in _section_text_slots(sec)]
    if not slots:
        return 0, None, None
    total_min = sum(s.bullets.min for s in slots)
    maxes = [s.bullets.max for s in slots]
    total_max = (
        sum(m for m in maxes if m is not None)
        if all(m is not None for m in maxes)
        else None
    )
    caps = [s.bullets.max_words for s in slots if s.bullets.max_words is not None]
    cap = min(caps) if caps else None
    return total_min, total_max, cap


@dataclass
class _SectionEntry:
    sec: SectionSpec
    span: tuple[int, int] | None
    open_todos: set[str] = field(default_factory=set)
    bullets: list[int] = field(default_factory=list)
    bad: list[str] = field(default_factory=list)
    fig_hits: int = 0


def _survey_sections(
    lines: list[str],
    spans: dict[str, tuple[int, int]],
    todo_idx: dict[str, int],
) -> list[_SectionEntry]:
    """Per-section facts: open TODOs, bullet counts, figure satisfactions."""
    out: list[_SectionEntry] = []
    for sec in SECTIONS:
        span = spans.get(sec.heading)
        entry = _SectionEntry(sec=sec, span=span)
        out.append(entry)
        if span is None:
            continue
        entry.open_todos = {
            slot_id
            for slot_id in _section_slot_ids(sec)
            if slot_id in todo_idx and span[0] < todo_idx[slot_id] < span[1]
        }
        entry.bullets, entry.bad = _section_bullets(lines, span)
        if sec.figures:
            body = lines[span[0] + 1 : span[1]]
            hits = _figure_satisfactions(body)
            open_figs = sum(1 for fig in sec.figures if fig.id in entry.open_todos)
            # each figure slot whose TODO line is still there is guaranteed
            # unfilled, whatever directives happen to sit elsewhere in the
            # section. Per-figure identity is gone, but a forgotten TODO
            # line still blocks that one slot.
            entry.fig_hits = min(hits, len(sec.figures) - open_figs)
    return out


def _section_complete(entry: _SectionEntry) -> bool:
    """Every text slot's TODO gone and its bullets at their minimum, every
    required figure satisfied."""
    if entry.span is None:
        return False
    slots = _section_text_slots(entry.sec)
    if slots:
        if any(slot_id in entry.open_todos for slot_id, _ in slots):
            return False
        total_min, _total_max, _cap = _bullets_needed(entry.sec)
        if len(entry.bullets) < total_min:
            return False
    return entry.fig_hits >= len(entry.sec.figures)


def _section_prose_written(entry: _SectionEntry) -> bool:
    """Any text slot's TODO deleted. Figures are exempt, they embed any turn."""
    if entry.span is None:
        return False
    slots = _section_text_slots(entry.sec)
    if not slots:
        return False
    return any(slot_id not in entry.open_todos for slot_id, _ in slots)


def _incomplete_detail(entry: _SectionEntry) -> str:
    if entry.span is None:
        return "section heading missing"
    parts = []
    slots = _section_text_slots(entry.sec)
    if slots:
        open_ids = sorted(
            slot_id for slot_id, _ in slots if slot_id in entry.open_todos
        )
        if open_ids:
            parts.append("TODO left: " + ", ".join(open_ids))
        else:
            total_min, _total_max, _cap = _bullets_needed(entry.sec)
            have = len(entry.bullets)
            if have < total_min:
                parts.append(f"{have}/{total_min} bullets")
    due_figs = len(entry.sec.figures)
    if due_figs and entry.fig_hits < due_figs:
        parts.append(f"figures {entry.fig_hits}/{due_figs}")
    return "; ".join(parts)


# ── the check ────────────────────────────────────────────────────────────────
def _check_headings(
    spans: dict[str, tuple[int, int]],
    order: list[str],
    contract: list[str],
    verdict: Verdict,
) -> None:
    missing = [h for h in contract if h not in spans]
    if missing:
        verdict.fail(
            "headings",
            "missing "
            + ", ".join(repr(h) for h in missing)
            + f" (contract order: {' / '.join(contract)})",
        )
        return
    seen = [h for h in order if h in contract]
    if seen != contract:
        verdict.fail(
            "headings",
            "out of contract order -- found "
            + " / ".join(seen)
            + f", want {' / '.join(contract)}",
        )
    else:
        verdict.ok("headings", f"{len(contract)} sections present, in contract order")


def _check_stray_headings(
    lines: list[str],
    heads: list[tuple[int, int, str]],
    contract: list[str],
    verdict: Verdict,
) -> None:
    for i, level, htext in heads:
        head = f"## {htext}"
        if level != _H2_LEVEL or head in contract:
            continue
        prev = lines[i - 1] if i else ""
        m = _EXTRA_RE.search(prev)
        if m and m.group(1).strip():
            verdict.ok("stray-h2", f"{head!r} extends the pattern: {m.group(1)}")
        else:
            verdict.fail(
                "stray-h2",
                f"{head!r} is not in the contract. Put {_EXTRA_MARKER} on "
                f"the line above it, or fold the content into a contract "
                f"section",
            )


def _check_format(survey: list[_SectionEntry], verdict: Verdict) -> None:
    """Bullets only, capped, holds wherever content exists, at every stage.

    A section with no text slot of its own (Validation) carries no bullet
    contract at all. Its figures are never scanned here.
    """
    for entry in survey:
        if entry.span is None or not _section_text_slots(entry.sec):
            continue
        heading = entry.sec.heading
        _total_min, total_max, cap = _bullets_needed(entry.sec)
        if entry.bad:
            verdict.fail(
                "bullets-only",
                f"{heading}: prose where bullets belong -- every line is "
                f"`- <one short sentence>`; first offender: "
                f"{entry.bad[0][:80]!r}",
            )
        long_ = [c for c in entry.bullets if cap and c > cap]
        if long_:
            verdict.fail(
                "bullet-too-long",
                f"{heading}: {len(long_)} bullet(s) over {cap} words "
                f"(longest: {max(long_)}) -- one short sentence per "
                f"bullet; split or cut",
            )
        if total_max and len(entry.bullets) > total_max:
            verdict.fail(
                "bullets-dump",
                f"{heading}: {len(entry.bullets)} bullets, max {total_max} "
                f"-- a record of agreement, not a dump; fold or cut",
            )


def _check_fill_order(survey: list[_SectionEntry], verdict: Verdict) -> None:
    """Only GATED sections (Results) may not run ahead of an unfinished section."""
    for k, entry in enumerate(survey):
        if not entry.sec.gated or not _section_prose_written(entry):
            continue
        first_open = next((e for e in survey[:k] if not _section_complete(e)), None)
        if first_open is not None:
            verdict.fail(
                "fill-order",
                f"{entry.sec.heading} has prose but {first_open.sec.heading} "
                f"is not done ({_incomplete_detail(first_open)}) -- "
                f"{entry.sec.heading} waits for the designed study and its "
                f"run; write the earlier sections first",
            )


def _check_due_slots(sec: SectionSpec, entry: _SectionEntry, verdict: Verdict) -> None:
    slots = _section_text_slots(sec)
    if not slots:
        return
    total_min, _total_max, _cap = _bullets_needed(sec)
    have = len(entry.bullets)
    open_ids = sorted(slot_id for slot_id, _ in slots if slot_id in entry.open_todos)
    if open_ids:
        verdict.fail(
            "prose-missing",
            f"{sec.heading} still carries a TODO line for "
            + ", ".join(open_ids)
            + f" -- delete it once the slot is written ({have}/{total_min} "
            f"bullets so far)",
        )
    elif have < total_min:
        verdict.fail(
            "prose-missing",
            f"{sec.heading} has {have} bullets, want at least {total_min} "
            f"-- the TODO line is gone but the writing is not there yet",
        )
    else:
        verdict.ok(f"prose-{sec.id}", f"{have} bullets")


def _check_citation_links(
    sec: SectionSpec, entry: _SectionEntry, body: list[str], verdict: Verdict
) -> None:
    """A filled `cites:` slot shows its sources as markdown links."""
    cites_required = any(spec.cites for _, spec in _section_text_slots(sec))
    if not cites_required or not entry.bullets:
        return
    stripped = "\n".join(_strip_comments(body))
    if not _SOURCE_LINK_RE.search(stripped):
        verdict.warn(
            "source-unlinked",
            f"{sec.heading}: no markdown source link -- cite each "
            f"load-bearing fact as [source name](source_url) from "
            f"the registry row, or say plainly that nothing covers it",
        )


def _check_due_figures(
    sec: SectionSpec, entry: _SectionEntry, verdict: Verdict
) -> None:
    due = len(sec.figures)
    if due == 0:
        return
    if entry.fig_hits >= due:
        verdict.ok(f"figures-{sec.id}", f"{entry.fig_hits}/{due} figures satisfied")
        return
    shows = "; ".join(fig.shows or fig.id for fig in sec.figures)
    open_fig_ids = sorted(fig.id for fig in sec.figures if fig.id in entry.open_todos)
    detail = (
        f"{len(open_fig_ids)} TODO line(s) still there: {', '.join(open_fig_ids)}"
        if open_fig_ids
        else "no ::plot/::figure directive line found"
    )
    verdict.fail(
        f"figures-{sec.id}",
        f"{sec.heading} needs {due} figures ({shows}) -- one `::plot{{...}}` "
        f"/ `::figure{{...}}` directive line per figure; found "
        f"{entry.fig_hits}: {detail}",
    )


def _check_closing_paragraph(
    sec: SectionSpec,
    span: tuple[int, int],
    body: list[str],
    entry: _SectionEntry,
    verdict: Verdict,
) -> None:
    for para in sec.paragraphs:
        if para.position != "last":
            continue
        pid = para.id or ""
        if pid in entry.open_todos:
            continue  # not written yet, nothing to check
        last_content = max(
            (span[0] + 1 + k for k, ln in enumerate(body) if _BULLET_RE.match(ln)),
            default=-1,
        )
        last_figure = max(
            (
                span[0] + 1 + k
                for k, ln in enumerate(body)
                if not _TODO_RE.match(ln) and _DIRECTIVE_RE.match(ln)
            ),
            default=-1,
        )
        if last_figure > last_content:
            verdict.warn(
                "policy-read-last",
                f"{pid!r} should close {sec.heading} -- a figure is embedded after it",
            )


def _check_stage_requirements(
    lines: list[str],
    survey: list[_SectionEntry],
    stage: Stage,
    verdict: Verdict,
) -> None:
    for entry in survey:
        sec, span = entry.sec, entry.span
        if not _due(stage, sec.required_from) or span is None:
            continue
        body = lines[span[0] + 1 : span[1]]

        _check_due_slots(sec, entry, verdict)
        _check_citation_links(sec, entry, body, verdict)
        _check_due_figures(sec, entry, verdict)
        _check_closing_paragraph(sec, span, body, entry, verdict)


def _check_registry_citations(
    lines: list[str],
    text: str,
    survey: list[_SectionEntry],
    stage: Stage,
    verdict: Verdict,
) -> None:
    """User-facing citations are markdown links, row ids stay in comments."""
    visible = "\n".join(_strip_comments(lines)).lower()
    leaked = [mark for mark in JARGON_MARKS if mark in visible]
    if leaked:
        verdict.fail(
            "registry-jargon",
            "internal registry vocabulary in the rendered report ("
            + ", ".join(leaked)
            + ") -- the reader has no reference for it. Cite as a markdown "
            "link [source name](source_url) from the row, and keep row "
            "ids in an HTML comment (e.g. <!-- refs: targets.csv "
            "<record_id> -->)",
        )
    policy = next((e for e in survey if e.sec.id == "policy-context"), None)
    if (
        policy is not None
        and _due(stage, policy.sec.required_from)
        and not any(mark in text for mark in REGISTRY_MARKS)
    ):
        verdict.warn(
            "registry-uncited",
            "no row provenance anywhere in report.md -- keep the "
            "load-bearing row ids in an HTML comment beside the policy "
            "bullets (e.g. <!-- refs: targets.csv <record_id> -->); the "
            "reader sees only the source links",
        )


def parse_entity_refs(text: str) -> list[EntityRef]:
    """[(kind, id)] from every `:run{id="..."}`/`:network{...}`/`:report{...}`
    directive in text, in order, duplicates kept. Same shape as `parse_refs`
    in citations.py. `:task{id="x"}` (an unknown kind) and `:run{}` (no id
    attribute) never match, they stay literal text."""
    return [ref for _, ref in parse_entity_ref_offsets(text)]


def parse_entity_ref_offsets(text: str) -> list[tuple[int, EntityRef]]:
    """`parse_entity_refs` with each match's offset in text."""
    return [(m.start(), (m[1], m[2])) for m in _ENTITY_REF_RE.finditer(text)]


def _check_entity_refs(
    text: str, entity_resolver: EntityResolver | None, verdict: Verdict
) -> None:
    """Every inline entity reference must resolve in the project.

    No refs at all means nothing recorded, not even a skip. Refs present but
    no injected resolver means one skip, since there is nothing to check
    against.
    """
    refs = parse_entity_refs(text)
    if not refs:
        return
    if entity_resolver is None:
        verdict.skip(
            "entity-ref-skip", "entity references were not checked against the project"
        )
        return
    for kind, entity_id in sorted(entity_resolver(refs)):
        verdict.fail(
            "entity-ref-unresolvable",
            f':{kind}{{id="{entity_id}"}} does not resolve to a {kind} in this project',
        )


def _check_refs(text: str, knowledge_root: Path | None, verdict: Verdict) -> None:
    """Every refs comment's row id must resolve against the policy registry."""
    good: list[tuple[str, str]] = []
    for table, record_id in parse_refs(text):
        if table not in _REFS_TABLES:
            verdict.fail(
                "refs-table",
                f"refs entry {table} {record_id!r} names a table outside "
                f"the policy registry -- valid tables are "
                f"{', '.join(_REFS_TABLES)}",
            )
            continue
        if not record_id:
            verdict.fail(
                "refs-table",
                f"refs entry {table!r} names no record id -- cite the "
                "specific row (e.g. <!-- refs: targets.csv <record_id> -->)",
            )
            continue
        good.append((table, record_id))

    unresolved = unresolved_refs(good, knowledge_root)
    if unresolved is None:
        verdict.skip(
            "refs-skip",
            "policy registry not available -- refs comments were not "
            "checked against it",
        )
        return
    for entry in unresolved:
        verdict.fail(
            "refs-unresolvable",
            f"refs entry {entry!r} does not match any row in the policy registry",
        )


def check_report(
    text: str,
    stage: Stage,
    knowledge_root: Path | None = None,
    entity_resolver: EntityResolver | None = None,
) -> Verdict:
    """Validate a report's markdown text against SECTIONS for the given stage.

    knowledge_root=None turns the refs-unresolvable check into a SKIP,
    entity_resolver=None turns entity-ref-unresolvable into a SKIP the same
    way. An empty string is checked like any other text, there is no
    report-missing case, the report row always has a body, even if it is "".
    Fenced blocks are blanked before any check, code is never report prose.
    """
    verdict = Verdict(checker="report")
    lines = _blank_fences(text.split("\n"))
    text = "\n".join(lines)
    heads = _headings_of(lines)
    spans, order = _sections_of(lines, heads)
    contract = [sec.heading for sec in SECTIONS]

    _check_headings(spans, order, contract, verdict)
    _check_stray_headings(lines, heads, contract, verdict)

    todo_idx = _todo_index(lines)
    survey = _survey_sections(lines, spans, todo_idx)

    _check_format(survey, verdict)
    _check_fill_order(survey, verdict)
    _check_stage_requirements(lines, survey, stage, verdict)
    _check_registry_citations(lines, text, survey, stage, verdict)
    _check_refs(text, knowledge_root, verdict)
    _check_entity_refs(text, entity_resolver, verdict)

    return verdict


# ── repair ───────────────────────────────────────────────────────────────────
def _ensure_heading(lines: list[str], sec: SectionSpec, contract: list[str]) -> bool:
    """Insert this section's heading in contract order if it is missing."""
    blanked = _blank_fences(lines)
    spans, _order = _sections_of(blanked, _headings_of(blanked))
    if sec.heading in spans:
        return False
    later = next(
        (spans[h] for h in contract[contract.index(sec.heading) + 1 :] if h in spans),
        None,
    )
    if later is None:
        lines += ["", sec.heading]
    else:
        lines[later[0] : later[0]] = [sec.heading, ""]
    return True


def repair_report(text: str) -> tuple[str, Verdict]:
    """Restore a section's missing heading in ``text``. Never touches prose.

    Returns the repaired text alongside the verdict -- the caller owns
    writing it back (to the report row, via `save_report`).
    """
    verdict = Verdict(checker="report")
    lines = text.split("\n")
    contract = [sec.heading for sec in SECTIONS]
    added = [sec.heading for sec in SECTIONS if _ensure_heading(lines, sec, contract)]

    if not added:
        verdict.ok("repair", "nothing missing")
        return text, verdict

    repaired = "\n".join(lines).rstrip() + "\n"
    verdict.ok("repair", "restored " + ", ".join(added))
    return repaired, verdict

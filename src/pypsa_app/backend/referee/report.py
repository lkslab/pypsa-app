"""The report contract: typed Python spec for zygon's contracts/REPORT.schema.yaml.

report.md is a session's deliverable: one title plus five sections, always in
the same order, prose filled as capped bullets. `SECTIONS` transcribes the
schema (section order, anchors, bullet limits, figure specs, stage gates) so
it exists exactly once. `report_scaffold` renders the empty skeleton a fresh
session starts from, `check_report` is the pure oracle (session dir in,
`Verdict` out), and `repair_report` restores missing headings/anchors without
touching prose.

Ported from zygon's referee/check_report.py, replacing the loaded YAML dict
with the SECTIONS spec below and the print-based Report with Verdict.

Not ported from zygon: the --init/--repair CLI (callers own writing
report_scaffold()'s output to disk).
"""

import json
import re
import textwrap
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from pypsa_app.backend.referee.citations import (
    TABLE_FILES,
    parse_refs,
    unresolved_refs,
)
from pypsa_app.backend.referee.verdict import Stage, Verdict

_TITLE_PLACEHOLDER = "<what the study is about>"
_TITLE_SCAFFOLD = f"# {_TITLE_PLACEHOLDER}"
_SCAFFOLD_NOTE = (
    "the five sections below are the report contract. Bullets only; "
    "confirmed content lands in its section the turn it is confirmed "
    "(Results alone waits for the run). Write around the z: anchors, never "
    "delete one, and delete a slot's TODO comment once the slot is written."
)
_EXTRA_MARKER = '<!-- z:extra reason="..." -->'

_EMBED_RE = re.compile(r"!\[[^\]]*\]\(([^)\s]+)\)")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_FENCE_RE = re.compile(r"^\s*```")
_BULLET_RE = re.compile(r"^- \S")
_EXTRA_RE = re.compile(r'<!--\s*z:extra\s+reason\s*=\s*"([^"]*)"\s*-->')
_MISSING = object()
_STAGE_ORDER: tuple[Stage, ...] = ("scoping", "pre-bundle", "post-oracle")
_H2_LEVEL = 2

# the registry the two policy slots are supposed to be grounded in. These
# marks are provenance vocabulary: expected in an HTML refs comment beside
# the policy bullets (machine-facing), forbidden in the visible text, since
# the reader has no reference for record ids or csv names. Visible
# citations are markdown links to the row's source_url.
REGISTRY_MARKS = (
    "energy_brockhaus",
    "record_id",
    "targets.csv",
    "regulation.csv",
    "subsidies.csv",
    "assets.csv",
)
JARGON_MARKS = (*REGISTRY_MARKS, "registry")
_REFS_TABLES = TABLE_FILES
_SOURCE_LINK_RE = re.compile(r"\]\(https?://")


# ── contract spec ────────────────────────────────────────────────────────────
class BulletLimits(BaseModel):
    """Bullet-count and per-bullet word caps for one text slot."""

    min: int = 1
    max: int | None = None
    max_words: int | None = None


class SlotSpec(BaseModel):
    """One checked bullets slot: a section's own prose, or one paragraph.

    `id`/`anchor` are set for paragraphs (a section may carry several). A
    section's own prose slot instead reuses the enclosing SectionSpec's id
    and anchor, exactly as zygon's schema nests it.
    """

    id: str | None = None
    anchor: str | None = None
    bullets: BulletLimits = Field(default_factory=BulletLimits)
    cites: str | None = None
    todo: str | None = None
    position: str | None = None  # "last" means this paragraph closes its section


class FigureSpec(BaseModel):
    """One required figure: embedded in its section, backed by meta.json."""

    id: str
    anchor: str
    plot_id: str
    params: dict[str, Any] = Field(default_factory=dict)
    source_cites_run: bool = False
    shows: str = ""


class SectionSpec(BaseModel):
    """One H2 section of report.md: id, heading, and when it becomes due.

    `anchor` is "" for a section with no prose of its own (Validation,
    Results carry only figures/paragraphs, each with their own anchor).
    """

    id: str
    heading: str
    required_from: Stage
    anchor: str = ""
    gated: bool = False
    prose: SlotSpec | None = None
    figures: list[FigureSpec] = Field(default_factory=list)
    paragraphs: list[SlotSpec] = Field(default_factory=list)


SECTIONS: tuple[SectionSpec, ...] = (
    SectionSpec(
        id="problem-statement",
        heading="## Problem Statement",
        required_from="pre-bundle",
        anchor="<!-- z:problem-statement -->",
        prose=SlotSpec(
            bullets=BulletLimits(min=3, max=8, max_words=20),
            todo=(
                "TODO(problem statement): bullets ONLY, one short sentence "
                "per bullet, max 20 words. The user's question in the "
                "user's words, the decision behind it, and what counts as "
                "an answer. No modelling vocabulary here. Confirmed facts "
                "only; rewrite the list as agreement sharpens, never "
                "append a log."
            ),
        ),
    ),
    SectionSpec(
        id="modelling-ansatz",
        heading="## Modelling Ansatz",
        required_from="pre-bundle",
        anchor="<!-- z:modelling-ansatz -->",
        prose=SlotSpec(
            bullets=BulletLimits(min=4, max=12, max_words=22),
            todo=(
                "TODO(modelling ansatz): bullets ONLY, every modelling "
                "agreement: the model (named plainly), country, topic, "
                "foresight mode and planning horizon(s), spatial/temporal "
                "resolution or named variant, the emissions cap or its "
                "explicit absence, signed-off techno-economic assumptions, "
                "methods cited. One confirmed agreement per bullet."
            ),
        ),
    ),
    SectionSpec(
        id="policy-context",
        heading="## Policy Context",
        required_from="pre-bundle",
        anchor="<!-- z:policy-context -->",
        prose=SlotSpec(
            bullets=BulletLimits(min=3, max=8, max_words=24),
            cites="energy_brockhaus",
            todo=(
                "TODO(policy context): bullets ONLY, the targets, rules or "
                "subsidies that make this question live. Cite user-facing: "
                "each load-bearing fact carries a markdown link to its "
                "source. Say plainly when nothing covers this country or "
                "technology."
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
                anchor="<!-- z:fig-assumptions -->",
                plot_id="assumptions",
                shows="the techno-economics the optimiser actually sees",
            ),
            FigureSpec(
                id="fleet",
                anchor="<!-- z:fig-fleet -->",
                plot_id="network_map",
                params={"layer": "fleet"},
                shows="the brownfield fleet on the map, what is already built, where",
            ),
            FigureSpec(
                id="grid",
                anchor="<!-- z:fig-grid -->",
                plot_id="network_map",
                params={"layer": "grid"},
                shows="the network the study runs on, nodes and corridors",
            ),
            FigureSpec(
                id="demand",
                anchor="<!-- z:fig-demand -->",
                plot_id="demand_validation",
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
                anchor="<!-- z:fig-result -->",
                plot_id="*",
                source_cites_run=True,
                shows="the run's own solved network, compared against the baseline",
            ),
            FigureSpec(
                id="capacity-map",
                anchor="<!-- z:fig-capacity-map -->",
                plot_id="network_map",
                params={"layer": "fleet", "optimised": True},
                source_cites_run=True,
                shows="the run's optimised fleet on the map",
            ),
            FigureSpec(
                id="energy-flows",
                anchor="<!-- z:fig-energy-flows -->",
                plot_id="energy_flows",
                shows="the whole-system Sankey of at least one run",
            ),
            FigureSpec(
                id="dispatch-weeks",
                anchor="<!-- z:fig-dispatch-weeks -->",
                plot_id="dispatch_weeks",
                source_cites_run=True,
                shows="how the run meets demand hour by hour",
            ),
        ],
        paragraphs=[
            SlotSpec(
                id="policy-read",
                anchor="<!-- z:results-policy-read -->",
                bullets=BulletLimits(min=3, max=8, max_words=24),
                cites="energy_brockhaus",
                position="last",
                todo=(
                    "TODO(policy read): bullets ONLY, the run's headline "
                    "numbers set against this country's actual targets and "
                    "rules. Directional, not a verdict: say so."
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


def _figure_todo(fig: FigureSpec) -> str:
    """The scaffold's instruction for one required figure slot."""
    if fig.plot_id == "*":
        call = "a library card of the run's solved network"
    else:
        call = f"card {fig.plot_id}"
        if fig.params:
            call += " with params " + json.dumps(fig.params)
    return (
        f"TODO({fig.id}): {fig.shows} -- render with the plot tool: {call}, "
        f"embed the figure here as `![<what it shows>](figures/<figure_id>)` "
        f"using the figure_id it returns, and follow it with one italic "
        f"caption line."
    )


def report_scaffold(title: str | None = None) -> str:
    """Render the empty skeleton a fresh session's report.md starts from."""
    out = [f"# {title}" if title else _TITLE_SCAFFOLD]
    out += _comment(f"z:scaffold -- {_SCAFFOLD_NOTE}")
    for sec in SECTIONS:
        out += ["", sec.heading]
        slots: list[tuple[str, str | None]] = []
        if sec.anchor and sec.prose is not None:
            slots.append((sec.anchor, sec.prose.todo))
        slots.extend((fig.anchor, _figure_todo(fig)) for fig in sec.figures)
        slots.extend((para.anchor or "", para.todo) for para in sec.paragraphs)
        for anchor, todo in slots:
            out.append(anchor)
            if todo:
                out += _comment(todo)
            out.append("")
        if slots:
            out.pop()  # the trailing blank -- sections are separated above
    return "\n".join(out).rstrip() + "\n"


def _all_anchors() -> list[tuple[str, str]]:
    """(slot id, anchor) for every anchor the contract defines, in order."""
    found: list[tuple[str, str]] = []
    for sec in SECTIONS:
        if sec.anchor:
            found.append((sec.id, sec.anchor))
        found.extend((fig.id, fig.anchor) for fig in sec.figures)
        found.extend(
            (para.id or "", para.anchor) for para in sec.paragraphs if para.anchor
        )
    return found


def _section_anchors(sec: SectionSpec) -> list[str]:
    """This section's anchors in contract order."""
    want = [sec.anchor] if sec.anchor else []
    want += [fig.anchor for fig in sec.figures]
    want += [para.anchor for para in sec.paragraphs if para.anchor]
    return want


# ── parsing ──────────────────────────────────────────────────────────────────
def _headings_of(lines: list[str]) -> list[tuple[int, int, str]]:
    """(index, level, text) for every real heading, not fenced, not commented."""
    out: list[tuple[int, int, str]] = []
    fenced = False
    for i, line in enumerate(_strip_comments(lines)):
        if _FENCE_RE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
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


def _slot_bullets(lines: list[str]) -> tuple[list[int], list[str]]:
    """(per-bullet word counts, offending lines) for a bullets-format slot."""
    bullets: list[int] = []
    bad: list[str] = []
    fenced = False
    for line in _strip_comments(lines):
        if _FENCE_RE.match(line):
            fenced = not fenced
            continue
        if fenced or _HEADING_RE.match(line):
            continue
        text = _EMBED_RE.sub(" ", line)
        if not text.strip():
            continue
        if _BULLET_RE.match(line):
            bullets.append(len(text.strip()[1:].split()))
        elif line[:1] in (" ", "\t") and bullets:
            bullets[-1] += len(text.split())
        else:
            bad.append(line.strip())
    return bullets, bad


def _slot_span(
    lines: list[str], span: tuple[int, int], anchor_idx: int, boundaries: list[int]
) -> list[str]:
    """Lines from just after an anchor to the next anchor/heading in section."""
    start, end = anchor_idx + 1, span[1]
    for b in boundaries:
        if anchor_idx < b < end:
            end = b
    return lines[start:end]


# ── figure checks ────────────────────────────────────────────────────────────
def _embeds_in(lines: list[str], sdir: Path) -> list[tuple[str, dict[str, Any] | None]]:
    """[(src, meta_or_None)] for every markdown image embed in these lines.

    A src that resolves outside sdir (`../` traversal, an absolute path) is
    never read: it comes back as unsatisfied (None) rather than echoing
    session-external content -- or an absolute path -- into a model-facing
    verdict message.
    """
    sdir_resolved = sdir.resolve()
    out: list[tuple[str, dict[str, Any] | None]] = []
    for line in _strip_comments(lines):
        for src in _EMBED_RE.findall(line):
            if src.startswith(("http://", "https://")):
                out.append((src, None))
                continue
            path = (sdir / src).resolve()
            if not path.is_relative_to(sdir_resolved):
                out.append((src, None))
                continue
            meta_path = path.parent / "meta.json"
            try:
                out.append((src, json.loads(meta_path.read_text())))
            except (OSError, json.JSONDecodeError):
                out.append((src, None))
    return out


def _figure_matches(
    meta: dict[str, Any], fig: FigureSpec, run_prefix: str | None
) -> str | None:
    """Why this embed does NOT satisfy the required figure, or None if it does."""
    got = meta.get("plot_id")
    if fig.plot_id not in ("*", got):
        return f"plot_id {got!r}"
    for key, value in fig.params.items():
        actual = (meta.get("params") or {}).get(key, _MISSING)
        if actual != value:
            shown = "absent" if actual is _MISSING else repr(actual)
            return f"{got}: params.{key} is {shown}, want {value!r}"
    if (
        fig.source_cites_run
        and run_prefix is not None
        and run_prefix not in json.dumps(meta.get("source"))
    ):
        return f"{got}: source does not cite {run_prefix}"
    return None


def _want_str(fig: FigureSpec) -> str:
    out = fig.plot_id if fig.plot_id != "*" else "any card"
    if fig.params:
        out += " " + json.dumps(fig.params)
    if fig.source_cites_run:
        out += " citing the run's network"
    return out


# ── the survey: per-section facts, computed once ────────────────────────────
def _text_slots(sec: SectionSpec) -> list[tuple[str, str, SlotSpec]]:
    """(slot_id, anchor, spec) for every checked text slot of a section."""
    out: list[tuple[str, str, SlotSpec]] = []
    if sec.anchor and sec.prose is not None:
        out.append((sec.id, sec.anchor, sec.prose))
    out.extend((para.id or "", para.anchor or "", para) for para in sec.paragraphs)
    return out


def _slot_min(spec: SlotSpec) -> int:
    return spec.bullets.min


@dataclass
class _SlotResult:
    id: str
    anchor: str
    spec: SlotSpec
    anchored: bool
    bullets: list[int]
    bad: list[str]

    @property
    def count(self) -> int:
        return len(self.bullets)


@dataclass
class _FigureResult:
    fig: FigureSpec
    hit: str | None
    reasons: list[str]
    skip_provenance: bool


@dataclass
class _SectionEntry:
    sec: SectionSpec
    span: tuple[int, int] | None
    slots: list[_SlotResult] = field(default_factory=list)
    figs: list[_FigureResult] = field(default_factory=list)


def _survey_sections(
    lines: list[str],
    spans: dict[str, tuple[int, int]],
    heads: list[tuple[int, int, str]],
    anchor_idx: dict[str, int],
    sdir: Path,
    run_prefix: str | None,
) -> list[_SectionEntry]:
    """Per-section facts: each text slot's bullets, each figure's match."""
    out: list[_SectionEntry] = []
    for sec in SECTIONS:
        span = spans.get(sec.heading)
        entry = _SectionEntry(sec=sec, span=span)
        out.append(entry)
        if span is None:
            continue
        body = lines[span[0] + 1 : span[1]]
        boundaries = [i for i in anchor_idx.values() if span[0] < i < span[1]]
        boundaries += [i for i, _, _ in heads if span[0] < i < span[1]]
        for slot_id, anchor, spec in _text_slots(sec):
            idx = anchor_idx.get(anchor)
            anchored = idx is not None and span[0] < idx < span[1]
            sl = (
                _slot_span(lines, span, idx, boundaries)
                if anchored and idx is not None
                else body
            )
            bullets, bad = _slot_bullets(sl)
            entry.slots.append(
                _SlotResult(
                    id=slot_id,
                    anchor=anchor,
                    spec=spec,
                    anchored=anchored,
                    bullets=bullets,
                    bad=bad,
                )
            )
        found = _embeds_in(body, sdir)
        for fig in sec.figures:
            if fig.source_cites_run and run_prefix is None:
                entry.figs.append(
                    _FigureResult(fig=fig, hit=None, reasons=[], skip_provenance=True)
                )
                continue
            hit: str | None = None
            reasons: list[str] = []
            for src, meta in found:
                if meta is None:
                    reasons.append(f"{src} has no readable sibling meta.json")
                    continue
                why = _figure_matches(meta, fig, run_prefix)
                if why is None:
                    hit = src
                    break
                reasons.append(why)
            entry.figs.append(
                _FigureResult(fig=fig, hit=hit, reasons=reasons, skip_provenance=False)
            )
    return out


def _section_complete(entry: _SectionEntry) -> bool:
    """Every text slot at its minimum, every required figure embedded (or skipped)."""
    if entry.span is None:
        return False
    return all(s.count >= _slot_min(s.spec) for s in entry.slots) and all(
        f.hit or f.skip_provenance for f in entry.figs
    )


def _section_prose_written(entry: _SectionEntry) -> bool:
    """Any prose at all. Figures are exempt: they embed any turn."""
    if entry.span is None:
        return False
    return any(s.count > 0 for s in entry.slots)


def _incomplete_detail(entry: _SectionEntry) -> str:
    if entry.span is None:
        return "section heading missing"
    parts = []
    for s in entry.slots:
        need, have = _slot_min(s.spec), s.count
        if have < need:
            parts.append(f"{s.id}: {have}/{need} bullets")
    missing = [f.fig.id for f in entry.figs if not (f.hit or f.skip_provenance)]
    if missing:
        parts.append("figures missing: " + ", ".join(missing))
    return "; ".join(parts)


# ── the check ────────────────────────────────────────────────────────────────
def _check_title(
    heads: list[tuple[int, int, str]], stage: Stage, verdict: Verdict
) -> None:
    h1 = next((t for _, level, t in heads if level == 1), None)
    if h1 is None:
        verdict.fail("title", "no H1 -- the first line names what the study is about")
    elif _TITLE_PLACEHOLDER in h1:
        if stage == "scoping":
            verdict.warn("title", f"title is still the scaffold placeholder ({h1!r})")
        else:
            verdict.fail(
                "title",
                f"title is still the scaffold placeholder ({h1!r}) -- "
                f"replace it with what the study is about",
            )
    else:
        verdict.ok("title", f"{h1!r}")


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


def _anchor_index(lines: list[str], verdict: Verdict) -> dict[str, int]:
    anchor_idx: dict[str, int] = {}
    for _slot_id, anchor in _all_anchors():
        hits = [i for i, ln in enumerate(lines) if anchor in ln]
        if len(hits) == 1:
            anchor_idx[anchor] = hits[0]
        elif len(hits) > 1:
            verdict.warn(
                "anchor-duplicate",
                f"{anchor} appears {len(hits)} times -- keep exactly one",
            )
            anchor_idx[anchor] = hits[0]
    return anchor_idx


def _check_format(survey: list[_SectionEntry], verdict: Verdict) -> None:
    """Bullets only, capped -- holds wherever content exists, at every stage."""
    for entry in survey:
        heading = entry.sec.heading
        for s in entry.slots:
            if not s.anchored:
                continue
            limits = s.spec.bullets
            if s.bad:
                verdict.fail(
                    "bullets-only",
                    f"{heading} slot {s.id!r}: prose where bullets belong "
                    f"-- every line is `- <one short sentence>`; first "
                    f"offender: {s.bad[0][:80]!r}",
                )
            cap = limits.max_words
            long_ = [c for c in s.bullets if cap and c > cap]
            if long_:
                verdict.fail(
                    "bullet-too-long",
                    f"{heading} slot {s.id!r}: {len(long_)} bullet(s) over "
                    f"{cap} words (longest: {max(long_)}) -- one short "
                    f"sentence per bullet; split or cut",
                )
            top = limits.max
            if top and len(s.bullets) > top:
                verdict.fail(
                    "bullets-dump",
                    f"{heading} slot {s.id!r}: {len(s.bullets)} bullets, "
                    f"max {top} -- a record of agreement, not a dump; fold "
                    f"or cut",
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
    for s in entry.slots:
        need, have = _slot_min(s.spec), s.count
        if not s.anchored:
            if have >= need:
                verdict.warn(
                    "anchor-missing",
                    f"{s.anchor} absent from {sec.heading} but the section "
                    f"has {have} bullets -- restore the line (or run "
                    f"repair_report) so the slot stays checkable",
                )
            else:
                verdict.fail(
                    "prose-missing",
                    f"{sec.heading} slot {s.id!r} is empty: {have} bullets, "
                    f"want {need}. Restore {s.anchor} and write it",
                )
            continue
        if have >= need:
            verdict.ok(f"prose-{s.id}", f"{have} bullets")
        else:
            verdict.fail(
                f"prose-{s.id}",
                f"{sec.heading} slot {s.id!r} has {have} bullets, want at "
                f"least {need} -- the anchor {s.anchor} is there, the "
                f"writing is not",
            )


def _check_citation_links(
    sec: SectionSpec, entry: _SectionEntry, body: list[str], verdict: Verdict
) -> None:
    """A filled `cites:` slot shows its sources as markdown links."""
    stripped = "\n".join(_strip_comments(body))
    for s in entry.slots:
        if s.spec.cites and s.count and not _SOURCE_LINK_RE.search(stripped):
            verdict.warn(
                "source-unlinked",
                f"{sec.heading}: no markdown source link -- cite each "
                f"load-bearing fact as [source name](source_url) from "
                f"the registry row, or say plainly that nothing covers it",
            )


def _check_due_figures(
    sec: SectionSpec, entry: _SectionEntry, text: str, verdict: Verdict
) -> None:
    for f in entry.figs:
        fig = f.fig
        if f.skip_provenance:
            verdict.skip(
                f"figure-{fig.id}",
                f"{sec.heading} needs {_want_str(fig)} -- provenance not "
                f"checked: no run exists yet",
            )
        elif f.hit:
            verdict.ok(f"figure-{fig.id}", f"{f.hit}")
        else:
            detail = (
                "; ".join(dict.fromkeys(f.reasons))
                if f.reasons
                else "no image embedded in the section"
            )
            verdict.fail(
                f"figure-{fig.id}",
                f"{sec.heading} needs {_want_str(fig)} embedded with "
                f"markdown image syntax and backed by its meta.json -- "
                f"found: {detail}",
            )
        if fig.anchor not in text:
            verdict.warn(
                "anchor-missing",
                f"{fig.anchor} absent -- restore the line (or run "
                f"repair_report) so the slot stays checkable",
            )


def _check_closing_paragraph(
    sec: SectionSpec,
    span: tuple[int, int],
    body: list[str],
    anchor_idx: dict[str, int],
    verdict: Verdict,
) -> None:
    for para in sec.paragraphs:
        if para.position != "last" or not para.anchor:
            continue
        idx = anchor_idx.get(para.anchor)
        if idx is None:
            continue
        last_embed = max(
            (span[0] + 1 + k for k, ln in enumerate(body) if _EMBED_RE.search(ln)),
            default=-1,
        )
        if last_embed > idx:
            verdict.warn(
                "policy-read-last",
                f"{para.id!r} should close {sec.heading} -- a figure is "
                f"embedded after it",
            )


def _check_stale_todos(sec: SectionSpec, body: list[str], verdict: Verdict) -> None:
    stale = [ln.strip() for ln in body if "TODO(" in ln]
    if stale:
        verdict.warn(
            "scaffold-todo",
            f"{sec.heading} still carries {len(stale)} scaffold TODO "
            f"comment(s) -- delete them once the slot is written",
        )


def _check_stage_requirements(
    lines: list[str],
    text: str,
    survey: list[_SectionEntry],
    stage: Stage,
    anchor_idx: dict[str, int],
    verdict: Verdict,
) -> None:
    for entry in survey:
        sec, span = entry.sec, entry.span
        if not _due(stage, sec.required_from) or span is None:
            continue
        body = lines[span[0] + 1 : span[1]]

        _check_due_slots(sec, entry, verdict)
        _check_citation_links(sec, entry, body, verdict)
        _check_due_figures(sec, entry, text, verdict)
        _check_closing_paragraph(sec, span, body, anchor_idx, verdict)
        _check_stale_todos(sec, body, verdict)


def _check_figure_index(sdir: Path, verdict: Verdict) -> None:
    """Figure indices are session-global, never reused."""
    figdir = sdir / "figures"
    if not figdir.is_dir():
        return
    by_idx: dict[int, list[str]] = {}
    for name in sorted(p.name for p in figdir.iterdir() if p.is_dir()):
        m = re.match(r"^(\d+)-", name)
        if m:
            by_idx.setdefault(int(m.group(1)), []).append(name)
    for idx, names in sorted(by_idx.items()):
        if len(names) > 1:
            verdict.warn(
                "figure-index-dup",
                f"figures/ has {len(names)} dirs with index {idx} "
                f"({', '.join(names)}) -- the figure index is "
                f"session-global: next is max existing + 1, never reused",
            )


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
    sdir: Path,
    stage: Stage,
    run_prefix: str | None = None,
    knowledge_root: Path | None = None,
) -> Verdict:
    """Validate sdir/report.md against SECTIONS for the given stage.

    run_prefix=None (the phase-2 default, before runspaces exist) turns
    every source_cites_run figure's check into a SKIP finding.
    knowledge_root=None turns the refs-unresolvable check into a SKIP.
    """
    verdict = Verdict(checker="report")
    report_path = sdir / "report.md"
    if not report_path.is_file():
        verdict.fail(
            "report-missing",
            "report.md does not exist -- write report_scaffold()'s output there first",
        )
        return verdict

    text = report_path.read_text()
    lines = text.split("\n")
    heads = _headings_of(lines)
    spans, order = _sections_of(lines, heads)
    contract = [sec.heading for sec in SECTIONS]

    _check_title(heads, stage, verdict)
    _check_headings(spans, order, contract, verdict)
    _check_stray_headings(lines, heads, contract, verdict)

    anchor_idx = _anchor_index(lines, verdict)
    survey = _survey_sections(lines, spans, heads, anchor_idx, sdir, run_prefix)

    _check_format(survey, verdict)
    _check_fill_order(survey, verdict)
    _check_stage_requirements(lines, text, survey, stage, anchor_idx, verdict)
    _check_figure_index(sdir, verdict)
    _check_registry_citations(lines, text, survey, stage, verdict)
    _check_refs(text, knowledge_root, verdict)

    return verdict


# ── repair ───────────────────────────────────────────────────────────────────
def _claim_preceding_block(
    lines: list[str], span: tuple[int, int], at: int, anchor: str
) -> bool:
    """Slide a just-inserted anchor above the paragraph block in front of it.

    Refuses when that block is the previous slot's only content -- better a
    misplaced anchor than a stolen paragraph. Returns True when real content
    (not just a scaffold TODO comment) was moved, so the caller can WARN.
    """
    top = at
    while top > span[0] + 1 and not lines[top - 1].strip():
        top -= 1
    block_end = top
    while top > span[0] + 1 and lines[top - 1].strip():
        top -= 1
    if top == block_end:  # nothing above but blanks
        return False
    block = lines[top:block_end]
    if any("<!-- z:" in ln for ln in block):  # never hop over another anchor
        return False
    prev = lines[top - 1] if top > span[0] + 1 else ""
    if "<!-- z:" in prev:  # that block is the prior slot's
        return False
    del lines[at : at + 2]  # the anchor and its blank line
    lines[top:top] = [anchor]
    bullets, bad = _slot_bullets(block)
    return bool(bullets or bad)


def _ensure_heading(lines: list[str], sec: SectionSpec, contract: list[str]) -> bool:
    """Insert this section's heading in contract order if it is missing."""
    spans, _order = _sections_of(lines, _headings_of(lines))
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


def _find_anchor_line(
    lines: list[str], span: tuple[int, int], anchor: str
) -> int | None:
    return next((i for i in range(span[0], span[1]) if anchor in lines[i]), None)


def _insert_anchor(
    lines: list[str], span: tuple[int, int], want: list[str], k: int
) -> str | None:
    """Insert want[k] into its slot, return the anchor if placement was guessed."""
    anchor = want[k]
    if not any(_find_anchor_line(lines, span, a) is not None for a in want):
        # the section's only slot: it heads the section's content
        lines[span[0] + 1 : span[0] + 1] = [anchor]
        return None
    at = next(
        (
            i
            for i in (_find_anchor_line(lines, span, a) for a in want[k + 1 :])
            if i is not None
        ),
        None,
    )
    if at is None:  # nothing later: section end
        at = span[1]
        while at > span[0] + 1 and not lines[at - 1].strip():
            at -= 1
    lines[at:at] = [anchor, ""]
    return anchor if _claim_preceding_block(lines, span, at, anchor) else None


def _ensure_anchors(lines: list[str], sec: SectionSpec) -> tuple[list[str], list[str]]:
    """Restore this section's missing anchors. Returns (added, guessed)."""
    added: list[str] = []
    guessed: list[str] = []
    want = _section_anchors(sec)
    for k, anchor in enumerate(want):
        if anchor in "\n".join(lines):
            continue
        spans, _order = _sections_of(lines, _headings_of(lines))
        span = spans[sec.heading]
        guess = _insert_anchor(lines, span, want, k)
        added.append(anchor)
        if guess is not None:
            guessed.append(guess)
    return added, guessed


def repair_report(sdir: Path) -> Verdict:
    """Restore missing headings and anchors into sdir/report.md. Never touches prose.

    A restored anchor goes where the contract says it belongs, immediately
    before the next anchor of that section that IS present, so the slot it
    delimits is the one the writer actually filled.
    """
    verdict = Verdict(checker="report")
    report_path = sdir / "report.md"
    if not report_path.is_file():
        verdict.fail("report-missing", "report.md does not exist")
        return verdict

    lines = report_path.read_text().split("\n")
    added: list[str] = []
    guessed: list[str] = []

    contract = [sec.heading for sec in SECTIONS]
    for sec in SECTIONS:
        if _ensure_heading(lines, sec, contract):
            added.append(sec.heading)
        sec_added, sec_guessed = _ensure_anchors(lines, sec)
        added += sec_added
        guessed += sec_guessed

    if not added:
        verdict.ok("repair", "nothing missing")
        return verdict

    report_path.write_text("\n".join(lines).rstrip() + "\n")
    verdict.ok("repair", "restored " + ", ".join(added))
    if guessed:
        verdict.warn(
            "repair-placement",
            "placement guessed for "
            + ", ".join(guessed)
            + " -- each was put above the paragraph that preceded the next "
            "anchor. Read those slots back; if the prose landed in the "
            "wrong one, move the anchor line yourself",
        )
    return verdict

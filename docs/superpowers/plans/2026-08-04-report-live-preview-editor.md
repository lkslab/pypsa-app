# Report Live Preview Editor Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the report's per-block editing islands with the Obsidian model: one CodeMirror 6 document with three modes (Reading, Live Preview, Source), charts as reveal-on-caret row widgets, over the existing `ReportContent` JSON as a projection.

**Architecture:** The server keeps `ReportContent` JSON; `document.ts` is the single file that maps it to and from a closed markdown dialect. A CM6 editor holds the text as working truth while editing, parsing back into the existing `update()`/autosave chain. Widgets render real React chart components through a portal registry so one React tree serves the whole app. The reading view is the existing rendered document, moved to fractional-width rows.

**Tech Stack:** React 19, TypeScript, CodeMirror 6 (`@codemirror/state`, `view`, `language`, `commands`, `autocomplete`, `lang-markdown`), vitest + jsdom, Puppeteer harness, FastAPI + pydantic v2 backend.

**Spec:** `docs/superpowers/specs/2026-08-04-report-live-preview-editor-design.md` — read it first; the dialect, the reveal principle, and the deletion list live there.

## Global Constraints

- NEVER run `git push`. NEVER add a Claude co-author line to commits. NEVER post GitHub comments.
- Python commands run through `uv run`.
- Comments and docstrings: short and precise. Never join clauses with a dash, semicolon, or colon.
- Frontend work happens in `frontend/app/`. `npm run build` runs tsc, the whole vitest suite, and writes the bundle the served app reads. It must pass at the end of every task.
- Backend tests: `uv run pytest tests/ -x -q` from the repo root. Only Tasks 1 and 2 touch Python.
- The pptr harness runs from `frontend/app/`: `PUPPETEER_CACHE_DIR="$PWD/.pptr-browsers" node .pptr-report.mjs`. It needs `npm run build` first. No port can be bound in the sandbox; the harness already uses `pipe: true` and request interception.
- Commit on `main` directly. One commit per task minimum.
- The caret-traversal code currently uncommitted in the working tree (`caret.tsx`, `caret.test.ts`, `caret-nav.test.tsx`, and edits to `Block.tsx`, `Section.tsx`, `SlashMenu.tsx`, `FenceEditor.tsx`, `ReportDocument.tsx`, `.pptr-report.mjs`) is SUPERSEDED by this plan but stays in place until Task 12 deletes it. Do not build on the caret chain; do not remove it early either, the suite depends on it until the sweep.

---

### Task 1: Backend — ReportContent v2 (fractional widths, kpis folded into sections)

**Files:**
- Modify: `src/pypsa_app/backend/schemas/report.py`
- Modify: `src/pypsa_app/backend/services/report.py`
- Test: `tests/test_report_content_v2.py` (create)

**Interfaces:**
- Produces: `ReportContent` with `version: Literal[2]`, no `kpis` field, `BlockWidth = float (0 < w <= 1)`, `KpiBlock.width: float = 1.0`. A `mode="before"` validator upcasts v1 blobs. Task 2 regenerates frontend types from this.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_report_content_v2.py`:

```python
"""The v1 to v2 upcast: widths become fractions, hero kpis become a section."""

import pytest
from pydantic import ValidationError

from pypsa_app.backend.schemas.report import ReportContent


def _chart(width: str | float = "half") -> dict:
    return {
        "type": "chart",
        "id": "b1",
        "statistic": "capex",
        "viz": "bar",
        "width": width,
    }


def _kpi(**extra) -> dict:
    return {"type": "kpi", "id": "k1", "title": "Cost", "statistic": "system_cost", **extra}


def test_v1_widths_become_fractions() -> None:
    content = ReportContent.model_validate(
        {
            "version": 1,
            "kpis": [],
            "sections": [
                {"id": "s1", "title": "A", "blocks": [_chart("half"), _chart("full")]}
            ],
        }
    )
    assert content.version == 2
    assert [b.width for b in content.sections[0].blocks] == [0.5, 1.0]


def test_v1_hero_kpis_fold_into_a_leading_headlines_section() -> None:
    content = ReportContent.model_validate(
        {
            "version": 1,
            "kpis": [_kpi(), _kpi() | {"id": "k2"}],
            "sections": [{"id": "s1", "title": "A", "blocks": []}],
        }
    )
    first = content.sections[0]
    assert first.title == "Headlines"
    assert [b.id for b in first.blocks] == ["k1", "k2"]
    assert all(b.width == 0.33 for b in first.blocks)
    assert content.sections[1].id == "s1"


def test_v1_kpi_inside_a_section_gets_full_width() -> None:
    content = ReportContent.model_validate(
        {
            "version": 1,
            "kpis": [],
            "sections": [{"id": "s1", "title": "A", "blocks": [_kpi()]}],
        }
    )
    assert content.sections[0].blocks[0].width == 1.0


def test_v1_text_widths_upcast_too() -> None:
    content = ReportContent.model_validate(
        {
            "version": 1,
            "kpis": [],
            "sections": [
                {
                    "id": "s1",
                    "title": "A",
                    "blocks": [{"type": "text", "id": "t1", "text": "x", "width": "half"}],
                }
            ],
        }
    )
    assert content.sections[0].blocks[0].width == 0.5


def test_v2_passes_through_untouched() -> None:
    v2 = {
        "version": 2,
        "sections": [{"id": "s1", "title": "A", "blocks": [_chart(0.25)]}],
    }
    content = ReportContent.model_validate(v2)
    assert content.sections[0].blocks[0].width == 0.25


def test_blob_without_version_reads_as_v1() -> None:
    content = ReportContent.model_validate(
        {"kpis": [], "sections": [{"id": "s1", "title": "A", "blocks": [_chart("full")]}]}
    )
    assert content.version == 2
    assert content.sections[0].blocks[0].width == 1.0


@pytest.mark.parametrize("bad", [0, 0.0, 1.5, -0.5])
def test_widths_outside_the_unit_interval_are_rejected(bad: float) -> None:
    with pytest.raises(ValidationError):
        ReportContent.model_validate(
            {"version": 2, "sections": [{"id": "s", "title": "A", "blocks": [_chart(bad)]}]}
        )
```

- [ ] **Step 2: Run the tests, expect failure**

Run: `uv run pytest tests/test_report_content_v2.py -x -q`
Expected: FAIL (v1 widths are strings, `kpis` still a field, version is 1).

- [ ] **Step 3: Implement the schema change**

In `src/pypsa_app/backend/schemas/report.py`, replace the `BlockWidth` line and the three width-bearing spots, add the validator, and drop `kpis`:

```python
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

BlockWidth = Annotated[float, Field(gt=0, le=1)]

_V1_WIDTHS = {"half": 0.5, "full": 1.0}
```

`ChartBlock.width: BlockWidth = 1.0`, `TextBlock.width: BlockWidth = 1.0`, and `KpiBlock` gains `width: BlockWidth = 1.0` after `unit`.

`ReportContent` becomes:

```python
class ReportContent(BaseModel):
    """The whole document. Versioned, since a stored blob outlives this code."""

    version: Literal[2] = 2
    sections: list[Section] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _upcast_v1(cls, data: Any) -> Any:
        """Widths become fractions and the hero row becomes an ordinary section."""
        if not isinstance(data, dict) or data.get("version", 1) != 1:
            return data

        def up(block: Any, default: float | None = None) -> Any:
            if not isinstance(block, dict):
                return block
            block = dict(block)
            if block.get("width") in _V1_WIDTHS:
                block["width"] = _V1_WIDTHS[block["width"]]
            elif default is not None and "width" not in block:
                block["width"] = default
            return block

        sections = [
            {**s, "blocks": [up(b) for b in s.get("blocks", [])]}
            for s in data.get("sections", [])
            if isinstance(s, dict)
        ]
        kpis = [up(k, default=0.33) for k in data.get("kpis", [])]
        if kpis:
            sections = [{"id": "headlines", "title": "Headlines", "blocks": kpis}, *sections]
        return {"version": 2, "sections": sections}
```

- [ ] **Step 4: Update the default template**

In `src/pypsa_app/backend/services/report.py`: `_bar(...)` gets `width=0.5`. In `default_report_content()`, delete the `kpis=[...]` argument and prepend a section to `sections`:

```python
Section(
    id=uuid4().hex[:8],
    title="Headlines",
    blocks=[
        KpiBlock(
            type="kpi",
            id=uuid4().hex[:8],
            title="Optimal Capacity",
            statistic="optimal_capacity",
            unit="MW",
            width=0.33,
        ),
        KpiBlock(
            type="kpi",
            id=uuid4().hex[:8],
            title="System Cost",
            statistic="system_cost",
            unit="EUR",
            width=0.33,
        ),
        KpiBlock(
            type="kpi",
            id=uuid4().hex[:8],
            title="Curtailment",
            statistic="curtailment",
            unit="MWh",
            width=0.33,
        ),
    ],
),
```

Also fix the energy-balance and cost charts in the template: any `width="full"` becomes `width=1.0`, any `width="half"` becomes `width=0.5`.

- [ ] **Step 5: Run the new tests, then the whole backend suite**

Run: `uv run pytest tests/test_report_content_v2.py -x -q` — expect PASS.
Run: `uv run pytest tests/ -x -q` — expect PASS. If report service tests reference `kpis` or string widths, update them to the v2 shape rather than weakening assertions.

- [ ] **Step 6: Commit**

```bash
git add src/pypsa_app/backend/schemas/report.py src/pypsa_app/backend/services/report.py tests/test_report_content_v2.py
git commit -m "feat(backend): report content v2 with fractional widths, hero kpis fold into a section"
```

---

### Task 2: Regenerate API types and absorb the width/kpis fallout in the frontend

**Files:**
- Modify: `frontend/app/src/lib/api/schema.d.ts` (generated)
- Modify: `frontend/app/src/features/reports/blocks.ts`
- Modify: `frontend/app/src/features/reports/source.ts`
- Modify: `frontend/app/src/features/reports/source.test.ts`
- Modify: `frontend/app/src/features/reports/Block.tsx`
- Modify: `frontend/app/src/features/reports/Section.tsx`
- Modify: `frontend/app/src/features/reports/ReportDocument.tsx`
- Modify: `frontend/app/src/features/reports/ReportView.tsx`
- Modify: `frontend/app/src/features/reports/BlockDialog.tsx`
- Modify: `frontend/app/src/features/reports/caret.tsx` and `caret.test.ts` (kpis references only; file dies in Task 12)
- Modify: `frontend/app/.pptr-report.mjs` (fixture to v2)

**Interfaces:**
- Consumes: Task 1's schema.
- Produces: a green frontend where `width` is `number`, `content.kpis` no longer exists anywhere, and the pptr fixture serves v2 blobs. Later tasks assume `BlockWidth` is `number` and `newChartBlock()` defaults `width: 0.5`, `newKpiBlock()` defaults `width: 0.33`, `newTextBlock()` defaults `width: 1`.

- [ ] **Step 1: Regenerate `schema.d.ts` offline**

From the repo root (the backend stack is usually down; this is the proven substitute — see memory `regenerate-api-schema-offline`):

```bash
SNAKEDISPATCH_BACKENDS=local=http://localhost:9000 uv run --frozen python -c "
import json, pathlib; from pypsa_app.backend.main import app
pathlib.Path('frontend/app/.openapi.json').write_text(json.dumps(app.openapi()))"
cd frontend/app && npx openapi-typescript .openapi.json -o src/lib/api/schema.d.ts && rm .openapi.json
```

Expect one harmless drift hunk on `root__get`. Verify with `git diff src/lib/api/schema.d.ts | grep -c width` that widths turned numeric.

- [ ] **Step 2: Run tsc to enumerate the fallout**

Run: `npx tsc --noEmit -p tsconfig.app.json`
Expected: errors everywhere `"half"`/`"full"` or `content.kpis` is used. The next steps clear them file by file.

- [ ] **Step 3: `blocks.ts`**

- `newChartBlock` default `width: 0.5`. `newKpiBlock` gains `width: 0.33`. `newTextBlock` returns `width: 1`.
- `defaultContent()` becomes v2: `version: 2`, no `kpis` key, a leading `Headlines` section holding the three kpis with `width: 0.33`, chart helper `width: 0.5`, the energy-balance chart `width: 1`. Mirror Task 1's template exactly, the file's own comment says the demo is the one that looks wrong if they drift.

- [ ] **Step 4: `source.ts` and `source.test.ts`**

Serialize (both types, emit only when off-default):

```ts
if (block.width !== undefined && block.width !== 1) lines.push(`width: ${block.width}`)
```

Chart branch keeps `viz` unconditionally, drops its old `width` push. Kpi branch adds the same width line. Parse replaces the `"half"/"full"` check:

```ts
const width = found.width === undefined ? 1 : Number(found.width)
if (!Number.isFinite(width) || width <= 0 || width > 1) return null
```

Both branches return `width`. Update `source.test.ts` fixtures accordingly: expected fences read `width: 0.5`, a chart with `width: 1` emits no width line, `width: 2` and `width: 0` parse to null, a kpi round-trips `width: 0.33`.

- [ ] **Step 5: Renderers and dialog**

- `Block.tsx`: `block.width === "full"` → `block.width === 1` (the h-88/h-72 chooser and the toolbar label/icon).
- `Section.tsx` `BlockSlot`: `full = ... block.width === 1 : true`.
- `ReportDocument.tsx`: delete the hero row JSX, `removeKpi`, the `kpis` const, and the `onAddKpi` prop end to end. `onToggleWidth` toggles `1 ↔ 0.5`.
- `ReportView.tsx`: delete `onAddKpi` wiring and the `sectionId === null` branch of `submitBlock` (kpis live in sections now; `Editing.sectionId` stays `string`). "New report" content becomes `{ version: 2, sections: [] }`.
- `BlockDialog.tsx`: `Form.width: number`; the Half/Full `ToggleGroup` becomes a fraction input:

```tsx
<Input
  type="number"
  min={0.1}
  max={1}
  step={0.05}
  value={form.width}
  onChange={(e) => {
    const w = Number(e.target.value)
    if (Number.isFinite(w)) set("width", Math.min(1, Math.max(0.1, w)))
  }}
/>
```

  Show it for kpi blocks too (they carry width now).
- `caret.tsx` `stopKeys`: drop the `content.kpis` loop line; fix `caret.test.ts`'s fixture to a v2 shape (kpis as a first section). Minimal touch, the files die in Task 12.

- [ ] **Step 6: pptr fixture to v2**

In `.pptr-report.mjs`: `kpi()` gains `width: 0.33`; `chart()` takes numeric widths (`0.5`, `1`); `template()` becomes `{ version: 2, sections: [ {id: "sec-hero", title: "Headlines", blocks: [k1,k2,k3]}, ...the three existing sections ] }`. Update the counts the harness asserts: contents rail `toc?.length === 4`, composers `=== 4`, delete-section restores `4` sections, the reload section list includes `Headlines`, and the metric-edit phase reads `putCalls.at(-1)?.content?.sections?.[0]?.blocks` instead of `content.kpis`.

- [ ] **Step 7: Build and run the harness**

Run: `cd frontend/app && npm run build` — expect tsc green and all vitest files passing (fix any remaining width literals the compiler finds, e.g. in `blocks.test.ts`).
Run: `PUPPETEER_CACHE_DIR="$PWD/.pptr-browsers" node .pptr-report.mjs` — expect every phase PASS.

- [ ] **Step 8: Commit**

```bash
git add -A frontend/app src/pypsa_app/backend/static/app
git commit -m "feat(frontend): adopt report content v2, widths as fractions"
```

---

### Task 3: `rows.ts` — the packing rule

**Files:**
- Create: `frontend/app/src/features/reports/rows.ts`
- Test: `frontend/app/src/features/reports/rows.test.ts`

**Interfaces:**
- Produces: `packRows<T extends { width?: number | null }>(items: T[]): T[][]` — consumed by the reading view (Task 6) and the editor's row field (Task 8).

- [ ] **Step 1: Write the failing tests**

```ts
import { describe, expect, it } from "vitest"
import { packRows } from "./rows"

const w = (width: number) => ({ width })

describe("packRows", () => {
  it("pairs two halves", () => {
    expect(packRows([w(0.5), w(0.5)])).toEqual([[w(0.5), w(0.5)]])
  })

  it("puts three thirds in one row", () => {
    expect(packRows([w(0.33), w(0.33), w(0.33)])).toEqual([[w(0.33), w(0.33), w(0.33)]])
  })

  it("wraps on overflow", () => {
    expect(packRows([w(0.5), w(0.5), w(0.5)])).toEqual([[w(0.5), w(0.5)], [w(0.5)]])
  })

  it("a full-width item owns its row", () => {
    expect(packRows([w(0.5), w(1), w(0.5)])).toEqual([[w(0.5)], [w(1)], [w(0.5)]])
  })

  it("missing width means full", () => {
    expect(packRows([{}, w(0.5)])).toEqual([[{}], [w(0.5)]])
  })

  it("empty in, empty out", () => {
    expect(packRows([])).toEqual([])
  })
})
```

- [ ] **Step 2: Run to verify failure**

Run: `npx vitest run src/features/reports/rows.test.ts` — FAIL, module missing.

- [ ] **Step 3: Implement**

```ts
/**
 * Consecutive blocks share a row while their widths fit. The one layout rule,
 * used identically by the reading view and the editor's widgets, so the two
 * views cannot disagree about what sits beside what.
 */
export function packRows<T extends { width?: number | null }>(items: T[]): T[][] {
  const rows: T[][] = []
  let row: T[] = []
  let sum = 0
  for (const item of items) {
    const width = item.width ?? 1
    // Epsilon so three 0.33s survive floating point.
    if (row.length && sum + width > 1 + 1e-9) {
      rows.push(row)
      row = []
      sum = 0
    }
    row.push(item)
    sum += width
  }
  if (row.length) rows.push(row)
  return rows
}
```

- [ ] **Step 4: Run tests** — PASS.

- [ ] **Step 5: Commit**

```bash
git add frontend/app/src/features/reports/rows.ts frontend/app/src/features/reports/rows.test.ts
git commit -m "feat(frontend): row packing rule for fractional block widths"
```

---

### Task 4: `document.ts` — scan, serialize, parse (fresh ids)

**Files:**
- Create: `frontend/app/src/features/reports/document.ts`
- Test: `frontend/app/src/features/reports/document.test.ts`

**Interfaces:**
- Consumes: `parseFence`, `serializeFence` from `./source`; block types and `newId` from `./blocks`.
- Produces (Tasks 5, 7, 8, 9 depend on these exact names):
  - `type DocToken = { kind: "heading"; from: number; to: number; title: string } | { kind: "fence"; from: number; to: number; text: string; block: ChartBlock | KpiBlock | null } | { kind: "prose"; from: number; to: number; text: string }`
  - `scanDocument(text: string): DocToken[]` — offsets are character positions into `text` (CM6 native).
  - `serializeDocument(content: ReportContent): string`
  - `parseDocument(text: string, prev: ReportContent): ReportContent` — in this task `prev` is accepted but unused (ids always fresh); Task 5 adds reconciliation.

- [ ] **Step 1: Write the failing tests**

```ts
import { describe, expect, it } from "vitest"
import type { ReportContent } from "./blocks"
import { parseDocument, scanDocument, serializeDocument } from "./document"

const content = (): ReportContent => ({
  version: 2,
  sections: [
    {
      id: "hero",
      title: "Headlines",
      blocks: [
        { type: "kpi", id: "k1", title: "Cost", statistic: "system_cost", agg: "sum", unit: "EUR", width: 0.33, parameters: {} },
      ],
    },
    {
      id: "s1",
      title: "Capacity",
      blocks: [
        { type: "text", id: "t1", text: "Coal is out by 2035.", width: 1 },
        { type: "chart", id: "b1", title: "", statistic: "capex", viz: "bar", width: 0.5, parameters: {} },
        { type: "chart", id: "b2", title: "", statistic: "opex", viz: "bar", width: 0.5, parameters: {} },
      ],
    },
  ],
})

describe("serializeDocument", () => {
  it("emits headings, prose and fences in order, blank-line separated", () => {
    const text = serializeDocument(content())
    expect(text).toBe(
      [
        "## Headlines",
        "",
        "```kpi\nstatistic: system_cost\nagg: sum\ntitle: Cost\nunit: EUR\nwidth: 0.33\n```",
        "",
        "## Capacity",
        "",
        "Coal is out by 2035.",
        "",
        "```chart\nstatistic: capex\nviz: bar\nwidth: 0.5\n```",
        "",
        "```chart\nstatistic: opex\nviz: bar\nwidth: 0.5\n```",
        "",
      ].join("\n"),
    )
  })

  it("an untitled leading section emits no heading line", () => {
    const text = serializeDocument({
      version: 2,
      sections: [{ id: "s0", title: "", blocks: [{ type: "text", id: "t", text: "Preamble.", width: 1 }] }],
    })
    expect(text.startsWith("Preamble.")).toBe(true)
  })
})

describe("scanDocument", () => {
  it("tokenizes headings, fences and prose with correct offsets", () => {
    const text = "## A\n\nProse line.\n\n```chart\nstatistic: capex\nviz: bar\n```\n"
    const tokens = scanDocument(text)
    expect(tokens.map((t) => t.kind)).toEqual(["heading", "prose", "fence"])
    const [h, p, f] = tokens
    expect(text.slice(h.from, h.to)).toBe("## A")
    expect(text.slice(p.from, p.to)).toBe("Prose line.")
    expect(f.kind === "fence" && f.block?.statistic).toBe("capex")
  })

  it("an unterminated fence is prose", () => {
    const tokens = scanDocument("```chart\nstatistic: capex\n")
    expect(tokens.map((t) => t.kind)).toEqual(["prose"])
  })

  it("a fence that does not parse still tokenizes as a fence with a null block", () => {
    const tokens = scanDocument("```chart\nstatistic: nonsense\n```\n")
    expect(tokens).toHaveLength(1)
    expect(tokens[0].kind === "fence" && tokens[0].block).toBeNull()
  })

  it("prose keeps interior blank lines as one token", () => {
    const tokens = scanDocument("One.\n\nTwo.\n")
    expect(tokens).toHaveLength(1)
    expect(tokens[0].kind === "prose" && tokens[0].text).toBe("One.\n\nTwo.")
  })
})

describe("parseDocument", () => {
  it("round-trips its own serialization, ids aside", () => {
    const original = content()
    const parsed = parseDocument(serializeDocument(original), original)
    const strip = (c: ReportContent) =>
      c.sections?.map((s) => ({
        title: s.title,
        blocks: s.blocks?.map(({ id: _id, ...rest }) => rest),
      }))
    expect(strip(parsed)).toEqual(strip(original))
  })

  it("content before the first heading becomes an untitled section", () => {
    const parsed = parseDocument("Preamble.\n\n## A\n", content())
    expect(parsed.sections?.[0]?.title).toBe("")
    expect(parsed.sections?.[0]?.blocks?.[0]).toMatchObject({ type: "text", text: "Preamble." })
    expect(parsed.sections?.[1]?.title).toBe("A")
  })

  it("an unparseable fence drops out of the parsed document", () => {
    const parsed = parseDocument("## A\n\n```chart\nstatistic: nonsense\n```\n", content())
    expect(parsed.sections?.[0]?.blocks).toEqual([])
  })

  it("unknown syntax folds into prose verbatim", () => {
    const parsed = parseDocument("## A\n\n> quoted\n| cell |\n", content())
    expect(parsed.sections?.[0]?.blocks?.[0]).toMatchObject({ text: "> quoted\n| cell |" })
  })

  it("a heading-only document yields an empty section", () => {
    const parsed = parseDocument("## Alone\n", content())
    expect(parsed.sections).toEqual([expect.objectContaining({ title: "Alone", blocks: [] })])
  })
})
```

Note the serialize test pins the exact fence layout `serializeFence` produces after Task 2 (kpi emits `agg`, then `title` when off-default, then `unit`, then `width`). If the field order in `source.ts` differs, fix the TEST to match `source.ts`, never the reverse — `source.ts` is the fence authority.

- [ ] **Step 2: Run to verify failure** — module missing.

- [ ] **Step 3: Implement**

```ts
/**
 * The whole report as one markdown text, and back. The only file that knows the
 * mapping, so a future move to stored markdown replaces this file and the schema
 * and nothing else.
 *
 * The dialect is closed. Headings open sections, fences are blocks, everything
 * else is prose kept verbatim inside a text block. Unknown syntax is never
 * rejected and never special.
 */
import type { Block, ChartBlock, KpiBlock, ReportContent, Section } from "./blocks"
import { newId } from "./blocks"
import { parseFence, serializeFence } from "./source"

export type DocToken =
  | { kind: "heading"; from: number; to: number; title: string }
  | { kind: "fence"; from: number; to: number; text: string; block: ChartBlock | KpiBlock | null }
  | { kind: "prose"; from: number; to: number; text: string }

const HEADING = /^## (.*)$/
const FENCE_OPEN = /^```(chart|kpi)\s*$/

export function scanDocument(text: string): DocToken[] {
  const tokens: DocToken[] = []
  const lines = text.split("\n")
  // Offsets per line, so tokens carry CM6 positions.
  const starts: number[] = []
  let at = 0
  for (const line of lines) {
    starts.push(at)
    at += line.length + 1
  }

  let prose: { from: number; lines: string[] } | null = null
  const flushProse = (endLine: number) => {
    if (!prose) return
    // Trim blank edges but keep interior blanks: one prose run is one block.
    const kept = prose.lines
    let a = 0
    let b = kept.length
    while (a < b && !kept[a].trim()) a++
    while (b > a && !kept[b - 1].trim()) b--
    if (a < b) {
      const from = starts[lineOf(prose.from)] + 0
      void from
      const firstLine = lineOf(prose.from) + a
      const lastLine = lineOf(prose.from) + b - 1
      tokens.push({
        kind: "prose",
        from: starts[firstLine],
        to: starts[lastLine] + lines[lastLine].length,
        text: kept.slice(a, b).join("\n"),
      })
    }
    prose = null
    void endLine
  }
  const lineOf = (offset: number) => starts.findIndex((s) => s === offset)

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i]
    const heading = HEADING.exec(line)
    if (heading) {
      flushProse(i)
      tokens.push({ kind: "heading", from: starts[i], to: starts[i] + line.length, title: heading[1].trim() })
      continue
    }
    if (FENCE_OPEN.test(line)) {
      const close = lines.findIndex((l, j) => j > i && l.trim() === "```")
      if (close !== -1) {
        flushProse(i)
        const fenceText = lines.slice(i, close + 1).join("\n")
        tokens.push({
          kind: "fence",
          from: starts[i],
          to: starts[close] + lines[close].length,
          text: fenceText,
          block: parseFence(fenceText),
        })
        i = close
        continue
      }
      // No closing fence: it is prose like anything else unrecognised.
    }
    if (!prose) prose = { from: starts[i], lines: [] }
    prose.lines.push(line)
  }
  flushProse(lines.length)
  return tokens
}
```

The `lineOf`/`flushProse` bookkeeping above is the fiddly part; simplify it if a cleaner equivalent passes the offset test — the test is the contract, not this exact code. Then:

```ts
export function serializeDocument(content: ReportContent): string {
  const parts: string[] = []
  for (const section of content.sections ?? []) {
    if (section.title) parts.push(`## ${section.title}`)
    for (const block of section.blocks ?? []) {
      if (block.type === "text") {
        const text = (block.text ?? "").trim()
        if (text) parts.push(text)
      } else {
        parts.push(serializeFence(block))
      }
    }
  }
  return parts.length ? parts.join("\n\n") + "\n" : ""
}

/** A parsed block before it has an id. */
export interface ParsedBlock {
  block: Omit<Block, "id"> & { id: string }
  /** Canonical source, the reconciliation key. */
  source: string
}

interface ParsedSection {
  title: string
  blocks: ParsedBlock[]
}

function toSections(tokens: DocToken[]): ParsedSection[] {
  const sections: ParsedSection[] = []
  let current: ParsedSection | null = null
  const open = () => current ?? (current = { title: "", blocks: [] })
  for (const token of tokens) {
    if (token.kind === "heading") {
      if (current) sections.push(current)
      current = { title: token.title, blocks: [] }
    } else if (token.kind === "fence") {
      if (token.block) open().blocks.push({ block: { ...token.block }, source: serializeFence(token.block) })
    } else {
      open().blocks.push({
        block: { type: "text", id: "", text: token.text, width: 1 },
        source: token.text,
      })
    }
  }
  if (current) sections.push(current)
  return sections
}

export function parseDocument(text: string, prev: ReportContent): ReportContent {
  void prev
  const sections: Section[] = toSections(scanDocument(text)).map((section) => ({
    id: newId(),
    title: section.title,
    blocks: section.blocks.map((b) => ({ ...b.block, id: newId() }) as Block),
  }))
  return { version: 2, sections }
}
```

- [ ] **Step 4: Run the tests** — PASS. If the exact serialize fixture fails on fence field order, align the test with `serializeFence`'s real output.

- [ ] **Step 5: Commit**

```bash
git add frontend/app/src/features/reports/document.ts frontend/app/src/features/reports/document.test.ts
git commit -m "feat(frontend): whole-report markdown round trip, ids not yet stable"
```

---

### Task 5: Id and section reconciliation

**Files:**
- Modify: `frontend/app/src/features/reports/document.ts`
- Test: `frontend/app/src/features/reports/document.test.ts` (extend)

**Interfaces:**
- Produces: `parseDocument(text, prev)` now returns stable ids, and `annotateDocument(text: string, prev: ReportContent): AnnotatedFence[]` where `type AnnotatedFence = { from: number; to: number; id: string; block: ChartBlock | KpiBlock }` — Task 9's `replaceBlock` and any id-to-range lookup use it.

- [ ] **Step 1: Write the failing tests (append a describe block)**

```ts
describe("id reconciliation", () => {
  const doc = () => serializeDocument(content())

  it("an untouched document keeps every id", () => {
    const parsed = parseDocument(doc(), content())
    expect(parsed).toEqual(content())
  })

  it("typing inside a fence keeps its id", () => {
    const edited = doc().replace("statistic: capex", "statistic: revenue")
    const parsed = parseDocument(edited, content())
    const blocks = parsed.sections![1].blocks!
    expect(blocks[1]).toMatchObject({ id: "b1", statistic: "revenue" })
    expect(blocks[2].id).toBe("b2")
  })

  it("reordering two fences keeps ids with their text", () => {
    const capex = "```chart\nstatistic: capex\nviz: bar\nwidth: 0.5\n```"
    const opex = "```chart\nstatistic: opex\nviz: bar\nwidth: 0.5\n```"
    const swapped = doc().replace(capex, "@@").replace(opex, capex).replace("@@", opex)
    const blocks = parseDocument(swapped, content()).sections![1].blocks!
    expect(blocks[1]).toMatchObject({ id: "b2", statistic: "opex" })
    expect(blocks[2]).toMatchObject({ id: "b1", statistic: "capex" })
  })

  it("editing prose keeps the text block's id", () => {
    const parsed = parseDocument(doc().replace("2035", "2040"), content())
    expect(parsed.sections![1].blocks![0]).toMatchObject({ id: "t1", text: "Coal is out by 2040." })
  })

  it("a deleted and differently retyped fence mints a new id", () => {
    const edited = doc().replace(
      "```chart\nstatistic: capex\nviz: bar\nwidth: 0.5\n```",
      "```kpi\nstatistic: capex\nagg: sum\n```",
    )
    const blocks = parseDocument(edited, content()).sections![1].blocks!
    expect(blocks[1].type).toBe("kpi")
    expect(["b1", "b2", "t1", "k1"]).not.toContain(blocks[1].id)
  })

  it("renaming a section keeps its id by position", () => {
    const parsed = parseDocument(doc().replace("## Capacity", "## Kapazität"), content())
    expect(parsed.sections![1]).toMatchObject({ id: "s1", title: "Kapazität" })
  })
})

describe("annotateDocument", () => {
  it("maps ids to fence ranges", () => {
    const text = serializeDocument(content())
    const fences = annotateDocument(text, content())
    expect(fences.map((f) => f.id)).toEqual(["k1", "b1", "b2"])
    const b1 = fences[1]
    expect(text.slice(b1.from, b1.to)).toContain("statistic: capex")
  })
})
```

Add `annotateDocument` to the import list at the top of the test file.

- [ ] **Step 2: Run to verify the new tests fail** (ids are random today).

- [ ] **Step 3: Implement reconciliation**

Replace `parseDocument` and add the annotator in `document.ts`:

```ts
/** Consume-in-order multimap, so duplicate keys pair first-to-first. */
class Pool<T> {
  private map = new Map<string, T[]>()
  add(key: string, value: T) {
    const list = this.map.get(key) ?? []
    list.push(value)
    this.map.set(key, list)
  }
  take(key: string): T | undefined {
    return this.map.get(key)?.shift()
  }
}

const blockKey = (block: Block): string =>
  block.type === "text" ? `text ${(block.text ?? "").trim()}` : `${block.type} ${serializeFence(block)}`

/**
 * Exact-content matches anchor first, then what is left pairs by type in
 * document order. Getting this wrong reassigns ids per keystroke and remounts
 * every chart, so it stays a pure function under heavy test.
 */
function reconcileBlocks(parsed: ParsedBlock[], prevBlocks: Block[]): Block[] {
  const exact = new Pool<Block>()
  for (const block of prevBlocks) exact.add(blockKey(block), block)

  const resolved: (Block | null)[] = parsed.map((p) => {
    const match = exact.take(blockKey(p.block as Block))
    return match ? ({ ...p.block, id: match.id } as Block) : null
  })

  const claimed = new Set(resolved.filter(Boolean).map((b) => b!.id))
  const leftovers = new Pool<Block>()
  for (const block of prevBlocks) if (!claimed.has(block.id)) leftovers.add(block.type, block)

  return resolved.map((block, i) => {
    if (block) return block
    const fallback = leftovers.take(parsed[i].block.type)
    return { ...parsed[i].block, id: fallback?.id ?? newId() } as Block
  })
}

function reconcileSections(parsed: ParsedSection[], prev: ReportContent): Section[] {
  const prevSections = prev.sections ?? []
  const byTitle = new Pool<Section>()
  for (const section of prevSections) byTitle.add(section.title, section)

  const matched: (Section | undefined)[] = parsed.map((p) => byTitle.take(p.title))
  const claimed = new Set(matched.filter(Boolean).map((s) => s!.id))
  const rest = prevSections.filter((s) => !claimed.has(s.id))

  return parsed.map((section, i) => {
    const old = matched[i] ?? rest.shift()
    return {
      id: old?.id ?? newId(),
      title: section.title,
      blocks: reconcileBlocks(section.blocks, old?.blocks ?? []),
    }
  })
}

export function parseDocument(text: string, prev: ReportContent): ReportContent {
  return { version: 2, sections: reconcileSections(toSections(scanDocument(text)), prev) }
}

export interface AnnotatedFence {
  from: number
  to: number
  id: string
  block: ChartBlock | KpiBlock
}

/** Fence ranges with the ids parseDocument would assign, for range-by-id lookups. */
export function annotateDocument(text: string, prev: ReportContent): AnnotatedFence[] {
  const tokens = scanDocument(text)
  const parsed = parseDocument(text, prev)
  const ids = (parsed.sections ?? []).flatMap((s) => (s.blocks ?? []).map((b) => b.id))
  let i = 0
  const out: AnnotatedFence[] = []
  for (const token of tokens) {
    if (token.kind === "heading") continue
    if (token.kind === "fence" && !token.block) continue
    const id = ids[i++]
    if (token.kind === "fence" && token.block) out.push({ from: token.from, to: token.to, id, block: token.block })
  }
  return out
}
```

Note `reconcileBlocks` pairs leftovers by type in order — the anchor-based diff the spec calls LCS. Cross-section moves mint a new id (reconciliation is per section); accepted, cut/paste of a chart refetches nothing because the data cache keys on `specKey`, not id.

- [ ] **Step 4: Run the whole document test file** — PASS, including the Task 4 cases.

- [ ] **Step 5: Commit**

```bash
git add frontend/app/src/features/reports/document.ts frontend/app/src/features/reports/document.test.ts
git commit -m "feat(frontend): stable block and section ids across reparses"
```

---

### Task 6: Reading view on packRows

**Files:**
- Modify: `frontend/app/src/features/reports/Section.tsx`
- Test: existing suite plus the pptr harness (layout is visual; no new unit test beyond what rows.test.ts already proves)

**Interfaces:**
- Consumes: `packRows` from Task 3.

- [ ] **Step 1: Replace the grid with rows**

In `Section.tsx`, the blocks container changes from the two-column grid to packed rows. Replace the `<div className="grid grid-cols-1 gap-x-8 gap-y-10 md:grid-cols-2">…</div>` with:

```tsx
<div className="flex flex-col gap-y-10">
  {packRows(blocks).map((row, rowIndex) => (
    <div key={row[0].id} className="flex flex-col gap-8 md:flex-row">
      {row.map((block, i) => (
        <BlockSlot
          key={block.id}
          networkId={networkId}
          sectionId={section.id}
          block={block}
          index={blocks.indexOf(block)}
          editable={editable}
          actions={blockActions(block)}
          style={{ flexBasis: `${(block.width ?? 1) * 100}%` }}
        />
      ))}
      {void rowIndex}
    </div>
  ))}
  {editable && (
    <BlockTail … unchanged … />
  )}
</div>
```

`BlockSlot` takes a `style` prop, applies it with `className={cn("relative min-w-0 md:flex-grow-0", dragging && "opacity-40")}` on md and drops its old `md:col-span-2` logic. Keep the dnd wiring exactly as it is (left/right edges still make sense within a row); it dies in Task 12, not here. Import `packRows` from `./rows`.

- [ ] **Step 2: Build and eyeball**

Run: `npm run build`, then the pptr harness. Every phase must still PASS (the harness asserts counts and text, not grid classes). Take the harness's `report-top.png` screenshot and check: three kpis across the Headlines section, the capacity pair side by side, energy balance full width.

- [ ] **Step 3: Commit**

```bash
git add -A frontend/app src/pypsa_app/backend/static/app
git commit -m "feat(frontend): reading view lays blocks out by fractional row packing"
```

---

### Task 7: CodeMirror editor in Source mode, with the mode toggle

**Files:**
- Create: `frontend/app/src/features/reports/ReportEditor.tsx`
- Modify: `frontend/app/src/features/reports/ReportView.tsx`
- Modify: `frontend/app/src/features/reports/Toc.tsx` (add `TocList`)
- Modify: `frontend/app/package.json` (new deps)
- Test: `frontend/app/src/features/reports/report-editor.test.tsx`

**Interfaces:**
- Consumes: `serializeDocument`, `parseDocument` (Tasks 4-5).
- Produces: `<ReportEditor ref content update networkId mode onEditBlock />` with `mode: "live" | "source"` (live behaves as source until Task 8) and `ReportEditorHandle = { replaceBlock(block: ChartBlock | KpiBlock): void; jumpToSection(index: number): void }` (`replaceBlock` lands in Task 9, declare the type now). `ReportView` gains mode state `"read" | "live" | "source"`.

- [ ] **Step 1: Install dependencies**

```bash
cd frontend/app && npm install @codemirror/state @codemirror/view @codemirror/language @codemirror/commands @codemirror/autocomplete @codemirror/lang-markdown
```

- [ ] **Step 2: Write the failing test**

CM6's `EditorView` needs DOM measurement jsdom lacks, so unit tests target state and wiring, not pixels. The integrated editor is the pptr harness's job.

```tsx
/**
 * The editor's contract with the document: text in, parsed content out, and
 * inbound resets only when the content did not originate here.
 */
import { render, screen, waitFor } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import type { ReportContent } from "./blocks"
import { serializeDocument } from "./document"
import { ReportEditor } from "./ReportEditor"

const content = (): ReportContent => ({
  version: 2,
  sections: [{ id: "s1", title: "Capacity", blocks: [{ type: "text", id: "t1", text: "Coal.", width: 1 }] }],
})

describe("ReportEditor", () => {
  it("mounts with the serialized document", () => {
    render(<ReportEditor networkId="n1" content={content()} update={vi.fn()} mode="source" onEditBlock={vi.fn()} />)
    expect(document.querySelector(".cm-content")?.textContent).toContain("## Capacity")
  })

  it("parses an edit into update, debounced, once", async () => {
    const update = vi.fn()
    render(<ReportEditor networkId="n1" content={content()} update={update} mode="source" onEditBlock={vi.fn()} />)
    const view = (document.querySelector(".cm-content") as HTMLElement & { cmView?: unknown })
    // Dispatch through the EditorView the component exposes for tests.
    const editor = (globalThis as Record<string, unknown>).__reportEditorView as import("@codemirror/view").EditorView
    editor.dispatch({ changes: { from: editor.state.doc.length, insert: "More.\n" } })
    await waitFor(() => expect(update).toHaveBeenCalledTimes(1), { timeout: 2000 })
    const next = update.mock.calls[0][0](content())
    expect(serializeDocument(next)).toContain("More.")
    void view
  })

  it("adopts an inbound content change it did not produce", async () => {
    const { rerender } = render(
      <ReportEditor networkId="n1" content={content()} update={vi.fn()} mode="source" onEditBlock={vi.fn()} />,
    )
    const adopted: ReportContent = {
      version: 2,
      sections: [{ id: "x", title: "Theirs", blocks: [] }],
    }
    rerender(<ReportEditor networkId="n1" content={adopted} update={vi.fn()} mode="source" onEditBlock={vi.fn()} />)
    await waitFor(() => expect(document.querySelector(".cm-content")?.textContent).toContain("## Theirs"))
  })
})
void screen
```

If `EditorView` fails to mount under jsdom, add to the top of the test file the standard two stubs and keep going; do not fight further, the pptr harness covers rendering:

```ts
Range.prototype.getClientRects = () => ({ length: 0, item: () => null, [Symbol.iterator]: [][Symbol.iterator] }) as never
Range.prototype.getBoundingClientRect = () => new DOMRect()
```

- [ ] **Step 3: Run to verify failure** — component missing.

- [ ] **Step 4: Implement `ReportEditor.tsx`**

```tsx
/**
 * The report as one editable text. Opening serializes once; from then on the
 * editor text is the working truth and every pause parses it back into the
 * document's update flow. The only inbound path is a content object this
 * component did not emit itself, which is a 409 adoption or a report switch,
 * and那 resets the whole state.
 */
import { forwardRef, useEffect, useImperativeHandle, useRef } from "react"
import { EditorState, Compartment } from "@codemirror/state"
import { EditorView, keymap, lineNumbers } from "@codemirror/view"
import { defaultKeymap, history, historyKeymap } from "@codemirror/commands"
import { markdown } from "@codemirror/lang-markdown"
import type { ChartBlock, KpiBlock, ReportContent } from "./blocks"
import { annotateDocument, parseDocument, scanDocument, serializeDocument } from "./document"
import { serializeFence } from "./source"

export interface ReportEditorHandle {
  replaceBlock(block: ChartBlock | KpiBlock): void
  jumpToSection(index: number): void
}

interface Props {
  networkId: string
  content: ReportContent
  update: (fn: (content: ReportContent) => ReportContent) => void
  mode: "live" | "source"
  onEditBlock: (block: ChartBlock | KpiBlock) => void
}

const PARSE_DEBOUNCE = 300

/** Document-like type, not code-like: the editor must read as the report. */
const theme = EditorView.theme({
  "&": { height: "100%", fontSize: "0.875rem" },
  ".cm-content": { fontFamily: "inherit", maxWidth: "72rem", margin: "0 auto", padding: "2rem" },
  ".cm-scroller": { lineHeight: "1.65", overflow: "auto" },
  "&.cm-focused": { outline: "none" },
})

export const ReportEditor = forwardRef<ReportEditorHandle, Props>(function ReportEditor(
  { content, update, mode, onEditBlock },
  ref,
) {
  const host = useRef<HTMLDivElement>(null)
  const viewRef = useRef<EditorView | null>(null)
  const modeCompartment = useRef(new Compartment())
  // The last content this editor emitted. Inbound props equal to it are echoes
  // of our own parse and must not reset the document under the caret.
  const emitted = useRef<ReportContent | null>(null)
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const latest = useRef(content)
  latest.current = content

  useEffect(() => {
    const parseNow = (view: EditorView) => {
      const next = parseDocument(view.state.doc.toString(), latest.current)
      emitted.current = next
      update(() => next)
    }
    const view = new EditorView({
      parent: host.current!,
      state: EditorState.create({
        doc: serializeDocument(latest.current),
        extensions: [
          history(),
          keymap.of([...defaultKeymap, ...historyKeymap]),
          markdown(),
          EditorView.lineWrapping,
          theme,
          modeCompartment.current.of([]),
          EditorView.updateListener.of((u) => {
            if (!u.docChanged) return
            if (timer.current) clearTimeout(timer.current)
            timer.current = setTimeout(() => parseNow(u.view), PARSE_DEBOUNCE)
          }),
        ],
      }),
    })
    viewRef.current = view
    if (import.meta.env.MODE === "test") (globalThis as Record<string, unknown>).__reportEditorView = view
    return () => {
      if (timer.current) clearTimeout(timer.current)
      view.destroy()
      viewRef.current = null
    }
    // Mount once; content changes flow through the adoption effect below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // Live gets the widget extensions in Task 8; until then the modes only differ
  // in the gutter.
  useEffect(() => {
    viewRef.current?.dispatch({
      effects: modeCompartment.current.reconfigure(mode === "source" ? [lineNumbers()] : []),
    })
  }, [mode])

  useEffect(() => {
    const view = viewRef.current
    if (!view || content === emitted.current) return
    view.dispatch({
      changes: { from: 0, to: view.state.doc.length, insert: serializeDocument(content) },
    })
  }, [content])

  useImperativeHandle(ref, () => ({
    replaceBlock(block) {
      const view = viewRef.current
      if (!view) return
      const fence = annotateDocument(view.state.doc.toString(), latest.current).find((f) => f.id === block.id)
      if (!fence) return
      view.dispatch({ changes: { from: fence.from, to: fence.to, insert: serializeFence(block) } })
    },
    jumpToSection(index) {
      const view = viewRef.current
      if (!view) return
      const headings = scanDocument(view.state.doc.toString()).filter((t) => t.kind === "heading")
      const target = headings[index]
      if (target) {
        view.dispatch({
          selection: { anchor: target.from },
          effects: EditorView.scrollIntoView(target.from, { y: "start" }),
        })
        view.focus()
      }
    },
  }))

  void onEditBlock // consumed by the widget layer in Task 9
  return <div ref={host} className="h-full" data-report-editor />
})
```

Fix the stray non-ASCII character in the comment above (`那`) to "and that" when transcribing — it is a plan typo, not intended content.

- [ ] **Step 5: Wire the mode into `ReportView.tsx`**

- State: `const [mode, setMode] = useState<"read" | "live" | "source">("live")`, and derive `const effectiveMode = editable ? mode : "read"`.
- Import `lazy` React `ReportEditor` (`const ReportEditor = lazy(() => import("./ReportEditor").then(m => ({ default: m.ReportEditor })))`) so CM6 stays out of the main chunk, plus `TocList` from `./Toc`.
- In the toolbar, before the Print button, a `ToggleGroup` (already imported by BlockDialog, same ui path) visible when `editable`:

```tsx
<ToggleGroup
  value={[effectiveMode]}
  onValueChange={(v) => v[0] && setMode(v[0] as typeof mode)}
  className="print:hidden"
>
  <ToggleGroupItem value="read" aria-label="Reading view">Read</ToggleGroupItem>
  <ToggleGroupItem value="live" aria-label="Live preview">Live</ToggleGroupItem>
  <ToggleGroupItem value="source" aria-label="Source mode">Source</ToggleGroupItem>
</ToggleGroup>
```

- The body becomes: `effectiveMode === "read"` renders the existing `<ReportDocument … />` unchanged; otherwise:

```tsx
<Suspense fallback={<Spinner />}>
  <div className="flex h-full min-h-0">
    <div className="min-w-0 flex-1">
      <ReportEditor
        ref={editorRef}
        networkId={networkId}
        content={report.content}
        update={draft.update}
        mode={effectiveMode}
        onEditBlock={(block) => setEditing({ block, sectionId: "", isNew: false })}
      />
    </div>
    <TocList
      sections={report.content.sections ?? []}
      onJump={(index) => editorRef.current?.jumpToSection(index)}
    />
  </div>
</Suspense>
```

- `const editorRef = useRef<ReportEditorHandle>(null)` with a type-only import.
- Print button: `onClick={() => { setMode("read"); requestAnimationFrame(() => window.print()) }}` so print always sees the reading view.
- `submitBlock` routes by mode: when `effectiveMode !== "read"` and the block is not new, call `editorRef.current?.replaceBlock(next)` instead of `draft.update`, then `setEditing(null)`.

- [ ] **Step 6: Add `TocList` to `Toc.tsx`**

A dumb sibling of the existing observer-driven `Toc`, same look, no spy:

```tsx
/** The contents list for the editor modes, where there are no h2 anchors to observe. */
export function TocList({
  sections,
  onJump,
}: {
  sections: { id: string; title: string }[]
  onJump: (index: number) => void
}) {
  if (sections.length < 2) return null
  return (
    <nav aria-label="Report contents" className="sticky top-0 hidden w-44 shrink-0 self-start p-8 pl-0 xl:block print:hidden">
      <p className="mb-2 font-mono text-[0.6875rem] tracking-wide text-muted-foreground uppercase">Contents</p>
      <ul className="flex flex-col">
        {sections.map((section, index) => (
          <li key={section.id}>
            <button
              type="button"
              onClick={() => onJump(index)}
              className="w-full truncate border-l border-border px-2 py-1 text-left text-xs text-muted-foreground hover:text-foreground"
            >
              {section.title || "Untitled"}
            </button>
          </li>
        ))}
      </ul>
    </nav>
  )
}
```

Match the existing `Toc`'s class vocabulary when transcribing (read `Toc.tsx` first and reuse its exact classes for the rail).

- [ ] **Step 7: Build, test, harness**

Run: `npm run build` — tsc green, vitest green including `report-editor.test.tsx`.
Harness: the default mode for editable reports is now Live (which still renders as text until Task 8), so the existing phases that clicked into the rendered document will fail. Add ONE temporary line to `.pptr-report.mjs` right after the first `goto`, before the first assertions:

```js
await page.evaluate(() => [...document.querySelectorAll("button")].find((b) => b.getAttribute("aria-label") === "Reading view")?.click())
await sleep(400)
```

Every existing phase then runs against Reading and must PASS. Add one new phase at the end: toggle to Source, assert `.cm-content` text contains `## Headlines` and a `` ```chart `` fence; toggle Live, type `\n\n## Typed by hand\n` at the document end via `page.keyboard`, wait 1600ms, assert a PUT carried a section titled `Typed by hand`; toggle Reading and assert the heading renders. Screenshot `report-source.png`.

- [ ] **Step 8: Commit**

```bash
git add -A frontend/app src/pypsa_app/backend/static/app
git commit -m "feat(frontend): the report as one editable text, read live and source modes"
```

---

### Task 8: Live Preview — row widgets with reveal-on-caret

**Files:**
- Create: `frontend/app/src/features/reports/widgets.tsx`
- Modify: `frontend/app/src/features/reports/ReportEditor.tsx`
- Test: `frontend/app/src/features/reports/widgets.test.ts`

**Interfaces:**
- Consumes: `scanDocument`, `packRows`, `parseFence` outputs inside tokens.
- Produces:
  - `computeRows(text: string): RowSpec[]` with `type RowSpec = { from: number; to: number; key: string; blocks: (ChartBlock | KpiBlock)[] }` — pure, exported for tests.
  - `rowDecorations(registry: WidgetRegistry): Extension` — a StateField building `Decoration.replace({ widget, block: true })` per row not containing the selection head.
  - `class WidgetRegistry` with `mount/unmount/subscribe/snapshot` and a React `<WidgetPortals registry networkId onEditBlock onSource />` component.

- [ ] **Step 1: Write the failing tests (pure and state-level, no EditorView)**

```ts
import { EditorState } from "@codemirror/state"
import { describe, expect, it } from "vitest"
import { computeRows, rowDecorations, WidgetRegistry } from "./widgets"

const DOC = [
  "## Capacity",
  "",
  "Prose stays prose.",
  "",
  "```chart\nstatistic: capex\nviz: bar\nwidth: 0.5\n```",
  "",
  "```chart\nstatistic: opex\nviz: bar\nwidth: 0.5\n```",
  "",
  "```chart\nstatistic: supply\nviz: bar\n```",
  "",
].join("\n")

describe("computeRows", () => {
  it("packs adjacent half fences into one row, full into its own", () => {
    const rows = computeRows(DOC)
    expect(rows).toHaveLength(2)
    expect(rows[0].blocks.map((b) => b.statistic)).toEqual(["capex", "opex"])
    expect(rows[1].blocks.map((b) => b.statistic)).toEqual(["supply"])
  })

  it("row ranges cover first fence start to last fence end", () => {
    const [row] = computeRows(DOC)
    expect(DOC.slice(row.from, row.to)).toMatch(/^```chart[\s\S]*opex[\s\S]*```$/)
  })

  it("an unparseable fence never joins a row", () => {
    const rows = computeRows("```chart\nstatistic: nope\n```\n\n```chart\nstatistic: capex\nviz: bar\n```\n")
    expect(rows).toHaveLength(1)
    expect(rows[0].blocks[0].statistic).toBe("capex")
  })
})

describe("rowDecorations", () => {
  const state = (doc: string, anchor = 0) =>
    EditorState.create({ doc, selection: { anchor }, extensions: [rowDecorations(new WidgetRegistry())] })

  const hiddenRanges = (s: EditorState) => {
    const out: [number, number][] = []
    for (const field of (s as unknown as { values: unknown[] }).values as never[]) void field
    // Read through the public facet instead of internals:
    return out
  }
  void hiddenRanges

  it("hides every row when the caret is elsewhere", () => {
    const s = state(DOC, 0)
    const rows = computeRows(DOC)
    // The field is provided as decorations; assert via its exported probe.
    expect(rowsHiddenIn(s)).toEqual(rows.map((r) => [r.from, r.to]))
  })

  it("reveals the row the caret is inside, both fences of it", () => {
    const rows = computeRows(DOC)
    const inside = rows[0].from + 5
    expect(rowsHiddenIn(state(DOC, inside))).toEqual([[rows[1].from, rows[1].to]])
  })
})
```

Export a small probe from `widgets.tsx` for the test: `rowsHiddenIn(state: EditorState): [number, number][]` that reads the field's DecorationSet with `iter()`. Import it in the test.

- [ ] **Step 2: Run to verify failure.**

- [ ] **Step 3: Implement `widgets.tsx`**

```tsx
/**
 * Chart and metric rows in Live Preview. The reveal unit is the row: caret
 * outside renders the row as one widget, caret inside removes the widget and
 * both fences are ordinary text. The rendered and editable states never
 * coexist, so there is no seam between side-by-side charts.
 *
 * Widgets carry no React roots of their own. Each mounts an empty host div and
 * a registry lifts it into the app's tree through createPortal, so charts keep
 * the query client, carrier colors and theme they have everywhere else.
 */
import { useSyncExternalStore } from "react"
import { createPortal } from "react-dom"
import { StateField, type EditorState, type Extension, RangeSet } from "@codemirror/state"
import { Decoration, type DecorationSet, EditorView, WidgetType } from "@codemirror/view"
import type { ChartBlock, KpiBlock } from "./blocks"
import { Block } from "./Block"
import { scanDocument } from "./document"
import { packRows } from "./rows"

export interface RowSpec {
  from: number
  to: number
  key: string
  blocks: (ChartBlock | KpiBlock)[]
}

export function computeRows(text: string): RowSpec[] {
  const fences = scanDocument(text).filter((t) => t.kind === "fence" && t.block !== null)
  // Adjacent means nothing but blank text between two fences: scan already
  // guarantees that, because any prose in between would be its own token
  // between them in document order. Group maximal consecutive fence runs.
  const runs: (typeof fences)[] = []
  let run: typeof fences = []
  let lastTo = -1
  for (const fence of fences) {
    const gapHasContent = run.length > 0 && /\S/.test(textBetween(text, lastTo, fence.from))
    if (run.length && gapHasContent) {
      runs.push(run)
      run = []
    }
    run.push(fence)
    lastTo = fence.to
  }
  if (run.length) runs.push(run)

  const seen = new Map<string, number>()
  return runs.flatMap((tokens) =>
    packRows(tokens.map((t) => ({ token: t, width: (t.kind === "fence" && t.block?.width) || 1 }))).map((row) => {
      const first = row[0].token
      const last = row[row.length - 1].token
      const body = row.map((r) => (r.token.kind === "fence" ? r.token.text : "")).join(" ")
      const n = (seen.get(body) ?? 0) + 1
      seen.set(body, n)
      return {
        from: first.from,
        to: last.to,
        key: `${body}#${n}`,
        blocks: row.map((r) => (r.token.kind === "fence" ? r.token.block! : (null as never))),
      }
    }),
  )
}

const textBetween = (text: string, from: number, to: number) => text.slice(Math.max(0, from), Math.max(0, to))

export class WidgetRegistry {
  private hosts = new Map<string, { el: HTMLElement; row: RowSpec }>()
  private listeners = new Set<() => void>()
  private cache: { el: HTMLElement; row: RowSpec }[] = []

  mount(row: RowSpec, el: HTMLElement) {
    this.hosts.set(row.key, { el, row })
    this.emit()
  }
  unmount(key: string, el: HTMLElement) {
    if (this.hosts.get(key)?.el === el) {
      this.hosts.delete(key)
      this.emit()
    }
  }
  subscribe = (fn: () => void) => {
    this.listeners.add(fn)
    return () => this.listeners.delete(fn)
  }
  snapshot = () => this.cache
  private emit() {
    this.cache = [...this.hosts.values()]
    for (const fn of this.listeners) fn()
  }
}

class RowWidget extends WidgetType {
  constructor(
    readonly row: RowSpec,
    readonly registry: WidgetRegistry,
  ) {
    super()
  }
  eq(other: RowWidget) {
    return other.row.key === this.row.key
  }
  toDOM() {
    const el = document.createElement("div")
    el.className = "cm-report-row"
    this.registry.mount(this.row, el)
    return el
  }
  destroy(el: HTMLElement) {
    this.registry.unmount(this.row.key, el)
  }
  ignoreEvent() {
    return true
  }
  get estimatedHeight() {
    return 320
  }
}

export function rowDecorations(registry: WidgetRegistry): Extension {
  const build = (state: EditorState): DecorationSet => {
    const head = state.selection.main.head
    const rows = computeRows(state.doc.toString()).filter((r) => head < r.from || head > r.to)
    return Decoration.set(
      rows.map((row) => Decoration.replace({ widget: new RowWidget(row, registry), block: true }).range(row.from, row.to)),
    )
  }
  return StateField.define<DecorationSet>({
    create: build,
    update(deco, tr) {
      if (tr.docChanged || tr.selection) return build(tr.state)
      return deco
    },
    provide: (f) => EditorView.decorations.from(f),
  })
}

/** Test probe: which ranges the field currently hides. */
export function rowsHiddenIn(state: EditorState): [number, number][] {
  const out: [number, number][] = []
  for (const [, field] of Object.entries(state)) void field
  const deco = state.facet(EditorView.decorations)
  for (const source of deco) {
    const set = typeof source === "function" ? RangeSet.empty : source
    const iter = (set as DecorationSet).iter()
    while (iter.value) {
      out.push([iter.from, iter.to])
      iter.next()
    }
  }
  return out
}

export function WidgetPortals({
  registry,
  networkId,
  onEditBlock,
  onSource,
}: {
  registry: WidgetRegistry
  networkId: string
  onEditBlock: (block: ChartBlock | KpiBlock) => void
  onSource: (row: RowSpec) => void
}) {
  const hosts = useSyncExternalStore(registry.subscribe, registry.snapshot)
  return (
    <>
      {hosts.map(({ el, row }) =>
        createPortal(
          <div className="flex gap-8 py-2">
            {row.blocks.map((block, i) => (
              <div key={`${row.key}-${i}`} className="min-w-0" style={{ flexBasis: `${(block.width ?? 1) * 100}%` }}>
                <Block
                  networkId={networkId}
                  block={block}
                  onEdit={() => onEditBlock(block)}
                  onSource={() => onSource(row)}
                />
              </div>
            ))}
          </div>,
          el,
          row.key,
        ),
      )}
    </>
  )
}
```

Two notes for the implementer. First, `rowsHiddenIn` reading through the facet is deliberate — if the facet plumbing makes it awkward, export the `StateField` instance itself and read `state.field(field)` directly; adjust the probe, keep the tests' assertions. Second, `onSource` on `Block` does not exist yet — add an optional `onSource?: () => void` to `BlockActions` in `Block.tsx`, rendered in `ChartContent` and `KpiTile` as the existing `Code` icon `ToolbarButton` labelled `Edit source` where the old `Edit as markdown` button sits (keep the old button too until Task 12; they coexist behind different props).

- [ ] **Step 4: Wire into `ReportEditor.tsx`**

- Create one `registry` per component instance (`useRef(new WidgetRegistry())`).
- The mode compartment for `live` becomes `[rowDecorations(registry.current), revealKeymap]` instead of `[]`.
- `revealKeymap` guarantees arrows enter hidden rows even where CM6's own cursor motion would skip:

```ts
const revealKeymap = keymap.of([
  {
    key: "ArrowDown",
    run: (view) => stepIntoRow(view, 1),
  },
  {
    key: "ArrowUp",
    run: (view) => stepIntoRow(view, -1),
  },
])

function stepIntoRow(view: EditorView, dir: 1 | -1): boolean {
  const { head } = view.state.selection.main
  const line = view.state.doc.lineAt(head)
  const edge = dir === 1 ? line.to : line.from
  const rows = computeRows(view.state.doc.toString())
  const target = rows.find((r) => (dir === 1 ? r.from >= edge && r.from <= edge + 1 : r.to <= edge && r.to >= edge - 1))
  if (!target) return false
  view.dispatch({
    selection: { anchor: dir === 1 ? target.from : target.to },
    scrollIntoView: true,
  })
  return true
}
```

- Render the portals beside the host div: `<WidgetPortals registry={registry.current} networkId={networkId} onEditBlock={onEditBlock} onSource={(row) => viewRef.current?.dispatch({ selection: { anchor: row.from }, scrollIntoView: true })} />`. Focus the view after the dispatch so the reveal is immediately editable.
- Remove the `void onEditBlock` line from Task 7.

- [ ] **Step 5: Run the tests, then build**

Run: `npx vitest run src/features/reports/widgets.test.ts` — PASS.
Run: `npm run build` — green.

- [ ] **Step 6: Extend the pptr harness's editor phase**

Replace Task 7's minimal editor phase with the full Live phase (keep the temporary Reading toggle for the legacy phases):

```js
// --- Live Preview: widgets render, the caret reveals a row ---
putCalls = []
await page.evaluate(() => [...document.querySelectorAll("button")].find((b) => b.getAttribute("aria-label") === "Live preview")?.click())
await sleep(1200)
const liveCanvases = await page.evaluate(() => document.querySelectorAll("canvas").length)
check("live preview draws the charts as widgets", liveCanvases >= 5, `${liveCanvases} canvases`)

// Click the prose after the capacity pair, walk up into the row.
await page.evaluate(() => {
  const view = document.querySelector(".cm-content")
  view?.dispatchEvent(new MouseEvent("mousedown", { bubbles: true }))
})
// Position the caret at document start, then arrow down until a fence reveals.
await page.click(".cm-content")
await page.keyboard.press("Control+Home")
let revealed = false
for (let i = 0; i < 30 && !revealed; i++) {
  await page.keyboard.press("ArrowDown")
  await sleep(80)
  revealed = await page.evaluate(() => document.body.innerText.includes("```chart"))
}
const canvasesRevealed = await page.evaluate(() => document.querySelectorAll("canvas").length)
check("arrowing into a chart row reveals its fences", revealed && canvasesRevealed < liveCanvases,
  `${liveCanvases} -> ${canvasesRevealed} canvases`)
await page.screenshot({ path: join(SHOTS, "report-live-reveal.png") })

// Walk out again: the widget returns, nothing saved by walking.
await page.keyboard.press("Control+Home")
await sleep(1600)
const canvasesBack = await page.evaluate(() => document.querySelectorAll("canvas").length)
check("leaving the row re-renders the widget without saving", canvasesBack === liveCanvases && putCalls.length === 0,
  `${canvasesBack} canvases, ${putCalls.length} PUTs`)
```

Run the harness; all phases PASS. Inspect `report-live-reveal.png`: two fences as text where the pair was, other charts still drawn.

- [ ] **Step 7: Commit**

```bash
git add -A frontend/app src/pypsa_app/backend/static/app
git commit -m "feat(frontend): live preview rows, charts render until the caret arrives"
```

---

### Task 9: Widget toolbar routing — BlockDialog edits land in the text

**Files:**
- Modify: `frontend/app/src/features/reports/Block.tsx` (the `onSource` action from Task 8 if not already added)
- Modify: `frontend/app/src/features/reports/ReportView.tsx`
- Test: extend `frontend/app/src/features/reports/report-editor.test.tsx`

**Interfaces:**
- Consumes: `ReportEditorHandle.replaceBlock` (declared Task 7, exercised here), `annotateDocument` (Task 5).

- [ ] **Step 1: Write the failing test (append)**

```tsx
it("replaceBlock swaps one fence in place", async () => {
  const withChart: ReportContent = {
    version: 2,
    sections: [
      {
        id: "s1",
        title: "A",
        blocks: [
          { type: "chart", id: "b1", title: "", statistic: "capex", viz: "bar", width: 0.5, parameters: {} },
        ],
      },
    ],
  }
  const ref = createRef<ReportEditorHandle>()
  render(<ReportEditor ref={ref} networkId="n1" content={withChart} update={vi.fn()} mode="source" onEditBlock={vi.fn()} />)
  ref.current!.replaceBlock({ ...withChart.sections![0].blocks![0], viz: "line" } as never)
  await waitFor(() => expect(document.querySelector(".cm-content")?.textContent).toContain("viz: line"))
  expect(document.querySelector(".cm-content")?.textContent).not.toContain("viz: bar")
})
```

Import `createRef` and the `ReportEditorHandle` type.

- [ ] **Step 2: Run — fails only if `replaceBlock` was stubbed; Task 7 already implemented it, so this may PASS immediately. Either way the test now pins the behaviour.**

- [ ] **Step 3: Route `submitBlock` by mode in `ReportView.tsx`** (if not fully done in Task 7's step 5): editing an existing block while `effectiveMode !== "read"` goes through `editorRef.current?.replaceBlock(next)`; a NEW chart from the section-header flow only exists in read-adjacent surfaces until Task 12, leave that path on `draft.update`.

- [ ] **Step 4: pptr — an edit through the dialog reaches the text and the save**

Append to the Live phase:

```js
putCalls = []
const editOpened = await page.evaluate(() => {
  const b = [...document.querySelectorAll(".cm-report-row button")].find((x) => x.getAttribute("aria-label") === "Edit block")
  if (!b) return false
  b.click()
  return true
})
await sleep(600)
// Flip the viz in the dialog and save.
await page.evaluate(() => {
  const dialog = document.querySelector("[role=dialog]")
  const line = [...(dialog?.querySelectorAll("button") ?? [])].find((b) => /^Line$/i.test(b.innerText.trim()))
  line?.click()
})
await page.evaluate(() => {
  const dialog = document.querySelector("[role=dialog]")
  const save = [...(dialog?.querySelectorAll("button") ?? [])].find((b) => /^Save$/.test(b.innerText.trim()))
  save?.click()
})
await sleep(1600)
check("a dialog edit lands in the text and saves once",
  editOpened && putCalls.length === 1 &&
    JSON.stringify(putCalls.at(-1)?.content).includes('"viz":"line"'),
  `${putCalls.length} PUTs`)
```

Run the harness — PASS.

- [ ] **Step 5: Commit**

```bash
git add -A frontend/app src/pypsa_app/backend/static/app
git commit -m "feat(frontend): block dialog edits write through the editor text"
```

---

### Task 10: Slash autocomplete in the editor

**Files:**
- Create: `frontend/app/src/features/reports/autocomplete.ts`
- Modify: `frontend/app/src/features/reports/ReportEditor.tsx`
- Test: `frontend/app/src/features/reports/autocomplete.test.ts`

**Interfaces:**
- Consumes: `STATISTICS`, `statisticLabel`, `newChartBlock`, `newKpiBlock` from `./blocks`; `serializeFence` from `./source`.
- Produces: `slashSource(context: CompletionContext): CompletionResult | null`, exported; wired via `autocompletion({ override: [slashSource] })` in the editor's base extensions.

- [ ] **Step 1: Write the failing tests**

```ts
import { CompletionContext } from "@codemirror/autocomplete"
import { EditorState } from "@codemirror/state"
import { describe, expect, it } from "vitest"
import { slashSource } from "./autocomplete"

const complete = (doc: string, pos = doc.length) =>
  slashSource(new CompletionContext(EditorState.create({ doc }), pos, false))

describe("slashSource", () => {
  it("offers commands for a slash at line start", () => {
    const result = complete("/sup")
    expect(result).not.toBeNull()
    expect(result!.options.map((o) => o.label)).toContain("Chart · Supply")
  })

  it("filters by substring, not subsequence", () => {
    const labels = complete("/cap")!.options.map((o) => o.label)
    expect(labels).toContain("Chart · Capex")
    expect(labels).not.toContain("Chart · Prices")
  })

  it("ignores a slash mid-line", () => {
    expect(complete("see http://x /sup")).toBeNull()
  })

  it("a chart insert is a full fence", () => {
    const supply = complete("/supply")!.options.find((o) => o.label === "Chart · Supply")!
    expect(supply.apply).toMatch(/^```chart\nstatistic: supply\nviz: bar\nwidth: 0.5\n```$/)
  })

  it("a section insert is a heading", () => {
    const section = complete("/sec")!.options.find((o) => o.label === "Section")!
    expect(section.apply).toBe("## New section")
  })
})
```

- [ ] **Step 2: Run — module missing.**

- [ ] **Step 3: Implement**

```ts
/**
 * The slash menu, editor-native. A "/" at line start filters the same commands
 * the old SlashMenu offered, and picking one drops a fence or a heading into
 * the text where the parser will find it.
 */
import type { CompletionContext, CompletionResult } from "@codemirror/autocomplete"
import { STATISTICS, newChartBlock, newKpiBlock, statisticLabel } from "./blocks"
import { serializeFence } from "./source"

interface SlashCommand {
  label: string
  apply: string
}

const strip = ({ id: _id, ...rest }: ReturnType<typeof newChartBlock>) => ({ ...rest, id: "" })
void strip

const COMMANDS: SlashCommand[] = [
  { label: "Text", apply: "" },
  { label: "Section", apply: "## New section" },
  ...STATISTICS.flatMap((statistic) => [
    { label: `Chart · ${statisticLabel(statistic)}`, apply: serializeFence(newChartBlock({ statistic, parameters: {} })) },
    { label: `Metric · ${statisticLabel(statistic)}`, apply: serializeFence(newKpiBlock({ statistic, title: statisticLabel(statistic) })) },
  ]),
]

/**
 * Substring, not fuzzy: over these labels "cap" subsequence-matches nearly
 * everything, which reads as no filtering at all. Same reasoning the old menu
 * documented.
 */
export function slashSource(context: CompletionContext): CompletionResult | null {
  const line = context.state.doc.lineAt(context.pos)
  const match = context.matchBefore(/\/[\w-]*/)
  if (!match || match.from !== line.from) return null
  const query = context.state.sliceDoc(match.from + 1, context.pos).toLowerCase()
  const options = COMMANDS.filter((c) => c.label.toLowerCase().includes(query)).map((c) => ({
    label: c.label,
    apply: c.apply,
  }))
  if (!options.length) return null
  return { from: match.from, options, filter: false }
}
```

The fences `serializeFence` emits here carry the block ids `newChartBlock` minted, which never reach the document — `parseFence` ignores unknown lines? It does NOT: an `id:` line would fail the allowlist and kill the fence. `serializeFence` never emits ids (check `source.ts` — it does not), so this is fine as written; the `strip` helper above is dead, delete it when transcribing.

- [ ] **Step 4: Wire in `ReportEditor.tsx`**

Add to the base extensions (both modes): `autocompletion({ override: [slashSource], icons: false })` imported from `@codemirror/autocomplete`, and `slashSource` from `./autocomplete`.

- [ ] **Step 5: Run tests and build** — both green.

- [ ] **Step 6: pptr — a chart typed by slash**

Append to the Live phase: focus the editor end (`Control+End`), type `\n/supply`, wait 400ms, assert an autocomplete option list is visible (`.cm-tooltip-autocomplete`), press Enter, wait 1600ms, assert the last PUT's document gained a `supply` chart and a new canvas appeared. Reuse the canvas-count pattern from Task 8's phase.

- [ ] **Step 7: Commit**

```bash
git add -A frontend/app src/pypsa_app/backend/static/app
git commit -m "feat(frontend): slash commands inside the editor"
```

---

### Task 11: Prose live preview

**Files:**
- Create: `frontend/app/src/features/reports/prose-preview.ts`
- Modify: `frontend/app/src/features/reports/ReportEditor.tsx`
- Test: `frontend/app/src/features/reports/prose-preview.test.ts`

**Interfaces:**
- Consumes: the `markdown()` language already in the editor (its lezer tree drives the decorations).
- Produces: `prosePreview: Extension` added to the live compartment only.

- [ ] **Step 1: Write the failing tests**

State-level, via an exported probe like Task 8's:

```ts
import { EditorState } from "@codemirror/state"
import { markdown } from "@codemirror/lang-markdown"
import { describe, expect, it } from "vitest"
import { proseDecorationsIn, prosePreviewField } from "./prose-preview"

const state = (doc: string, anchor = doc.length) =>
  EditorState.create({ doc, selection: { anchor }, extensions: [markdown(), prosePreviewField] })

describe("prose preview", () => {
  it("hides bold markers when the caret is outside the run", () => {
    const s = state("The **coal** exit.\n", 0)
    const hidden = proseDecorationsIn(s).filter((d) => d.hidden)
    expect(hidden.map((d) => s.doc.sliceString(d.from, d.to))).toEqual(["**", "**"])
  })

  it("shows the markers when the caret is inside", () => {
    const doc = "The **coal** exit.\n"
    const s = state(doc, doc.indexOf("coal"))
    expect(proseDecorationsIn(s).filter((d) => d.hidden)).toEqual([])
  })

  it("styles a heading line and hides its marker", () => {
    const s = state("## Capacity\n\nProse.\n", 20)
    const decos = proseDecorationsIn(s)
    expect(decos.some((d) => d.hidden && s.doc.sliceString(d.from, d.to) === "## ")).toBe(true)
  })

  it("never decorates inside a chart fence", () => {
    const s = state("```chart\nstatistic: capex\nviz: bar\n```\n", 0)
    expect(proseDecorationsIn(s)).toEqual([])
  })
})
```

- [ ] **Step 2: Run — module missing.**

- [ ] **Step 3: Implement**

Walk the lezer tree over the whole doc in a `StateField` (documents are reports, not novels; skip viewport optimization until it measurably matters):

```ts
/**
 * Markdown that reads as its meaning until the caret arrives. Markers hide and
 * content styles when the selection is outside the node, literal text when
 * inside. The same reveal rule the chart rows follow.
 */
import { syntaxTree } from "@codemirror/language"
import { RangeSetBuilder, StateField, type EditorState } from "@codemirror/state"
import { Decoration, type DecorationSet, EditorView } from "@codemirror/view"

const hide = Decoration.replace({})
const mark = (cls: string) => Decoration.mark({ class: cls })

const STYLES: Record<string, string> = {
  StrongEmphasis: "cm-rp-strong",
  Emphasis: "cm-rp-em",
  InlineCode: "cm-rp-code",
  ATXHeading2: "cm-rp-h2",
}

function build(state: EditorState): DecorationSet {
  const { from: selFrom, to: selTo } = state.selection.main
  const builder = new RangeSetBuilder<Decoration>()
  const touched = (from: number, to: number) => selFrom <= to && selTo >= from

  syntaxTree(state).iterate({
    enter(node) {
      if (node.name === "FencedCode") return false
      if (touched(node.from, node.to)) return undefined
      const style = STYLES[node.name]
      if (node.name === "StrongEmphasis" || node.name === "Emphasis") {
        const width = node.name === "StrongEmphasis" ? 2 : 1
        builder.add(node.from, node.from + width, hide)
        builder.add(node.from + width, node.to - width, mark(style))
        builder.add(node.to - width, node.to, hide)
        return false
      }
      if (node.name === "InlineCode") {
        builder.add(node.from, node.from + 1, hide)
        builder.add(node.from + 1, node.to - 1, mark(style))
        builder.add(node.to - 1, node.to, hide)
        return false
      }
      if (node.name === "ATXHeading2") {
        builder.add(node.from, Math.min(node.from + 3, node.to), hide)
        builder.add(Math.min(node.from + 3, node.to), node.to, mark(style))
        return false
      }
      if (node.name === "ListMark" && state.doc.sliceString(node.from, node.to) === "-") {
        builder.add(node.from, node.to, Decoration.replace({ widget: bullet }))
      }
      return undefined
    },
  })
  return builder.finish()
}

import { WidgetType } from "@codemirror/view"
class Bullet extends WidgetType {
  toDOM() {
    const s = document.createElement("span")
    s.textContent = "•"
    return s
  }
}
const bullet = new Bullet()

export const prosePreviewField = StateField.define<DecorationSet>({
  create: build,
  update(deco, tr) {
    if (tr.docChanged || tr.selection) return build(tr.state)
    return deco
  },
  provide: (f) => EditorView.decorations.from(f),
})

export const prosePreviewTheme = EditorView.theme({
  ".cm-rp-strong": { fontWeight: "600" },
  ".cm-rp-em": { fontStyle: "italic" },
  ".cm-rp-code": { fontFamily: "var(--font-mono, monospace)", fontSize: "0.9em" },
  ".cm-rp-h2": { fontSize: "1.125rem", fontWeight: "500", letterSpacing: "-0.01em" },
})

export const prosePreview = [prosePreviewField, prosePreviewTheme]

/** Test probe. */
export function proseDecorationsIn(state: EditorState): { from: number; to: number; hidden: boolean }[] {
  const out: { from: number; to: number; hidden: boolean }[] = []
  const iter = state.field(prosePreviewField).iter()
  while (iter.value) {
    out.push({ from: iter.from, to: iter.to, hidden: iter.value.spec.widget === undefined && !iter.value.spec.class })
    iter.next()
  }
  return out
}
```

Move the `import { WidgetType }` line to the top when transcribing. Links: leave undecorated in this pass — the subset renders them plainly and a follow-up can hide the parentheses; note it in the commit message rather than half-shipping.

- [ ] **Step 4: Wire into the live compartment** (`ReportEditor.tsx`): live mode extensions become `[rowDecorations(registry.current), revealKeymap, prosePreview]`.

- [ ] **Step 5: Run tests and build** — green. pptr: in the Live phase, after typing prose with `**coal**`, assert `document.body.innerText` does NOT contain `**coal**` while the caret sits elsewhere but DOES contain `coal`. One check, appended.

- [ ] **Step 6: Commit**

```bash
git add -A frontend/app src/pypsa_app/backend/static/app
git commit -m "feat(frontend): prose live preview, markers reveal at the caret"
```

---

### Task 12: The deletion sweep and the harness rewrite

**Files:**
- Delete: `caret.tsx`, `caret.test.ts`, `caret-nav.test.tsx`, `FenceEditor.tsx`, `fence-editor.test.tsx`, `SlashMenu.tsx`, `slash-menu.test.tsx`, `text-block.test.tsx`, `dnd.ts` (all under `frontend/app/src/features/reports/`)
- Modify: `Block.tsx`, `Section.tsx`, `ReportDocument.tsx`, `ReportView.tsx`, `.pptr-report.mjs`

**Interfaces:**
- Consumes: everything above being proven by the harness. This task removes the superseded editing surfaces so Reading is truly read-only.

- [ ] **Step 1: Strip `Block.tsx`**

- `TextContent` loses the draft state, `SlashTextarea`, `useCaretStop`, click-to-edit and the insert props: it renders markdown, full stop.
- `ChartContent`/`KpiTile` lose the `editing` state, the `FenceEditor` slot, the caret hooks, and the `Edit as markdown` button; `onSource` (Task 8) stays. `onChange` disappears from `BlockActions` along with `onInsertAfter`, `onInsertSectionAfter`, `onToggleWidth`, `onRemove`.
- `BlockActions` ends up: `{ onEdit?: () => void; onSource?: () => void }`.

- [ ] **Step 2: Strip `Section.tsx`**

Title renders as plain text (no `Input`), no `AddBlockMenu`, no delete button, no drag handle, no `BlockTail`, no dnd imports, no `useEdgeDraggable` — `BlockSlot` becomes a plain flex child div. The `editable` prop disappears from `Section` and `BlockSlot`.

- [ ] **Step 3: Strip `ReportDocument.tsx` and `ReportView.tsx`**

- `ReportDocument`: remove the dnd monitor effect, the `CaretProvider` wrap, `update`, `onAddBlock`, `onAddSection`, `onEditBlock` and the whole `blockActions` editing surface. Props shrink to `{ networkId, reportName, content }` plus whatever the Toc needs. Keep the Refresh/PNG/Fullscreen affordances by passing `{}` actions.
- `ReportView`: `addBlockToSection` and the section-header add flow go; `BlockDialog` opens only from widget toolbars (`isNew` handling for charts goes with it); `submitBlock` is only the `replaceBlock` route now.

- [ ] **Step 4: Delete the files**

```bash
cd frontend/app/src/features/reports
git rm caret.tsx caret.test.ts caret-nav.test.tsx FenceEditor.tsx fence-editor.test.tsx SlashMenu.tsx slash-menu.test.tsx text-block.test.tsx dnd.ts
```

`git rm` fails on the never-committed caret files; plain `rm` those. Also remove the `use-edge-drag` import if nothing else in the app uses it — check with grep first; it is shared shell code, delete only the reports usage.

- [ ] **Step 5: Rewrite the pptr harness structure**

Drop the temporary opening Reading toggle from Task 7. The harness's final shape:

1. Cold mount (Live is the default): charts drew as widgets, one batch, EditorToc lists 4 sections.
2. Toggle Reading: kpi values, section order, contents rail, scroll-spy, print phases — the existing code, unchanged.
3. Toggle Live: the reveal phase (Task 8), the dialog-edit phase (Task 9), the slash phase (Task 10), the bold-preview check (Task 11), plus one typed-heading save.
4. Source mode: raw text assertions.
5. Conflict phase: `conflictNext = true`, make an edit, assert the toast and that the editor now shows the server's document (`Changed elsewhere` name in the header, adopted text in `.cm-content`).
6. Reload phase: unchanged reading-mode assertions.

Delete the phases that tested deleted surfaces: composer prose, slash-in-composer, fence flip via toolbar, metric fence flip, caret traversal.

- [ ] **Step 6: Full verification**

```bash
cd frontend/app && npm run build
PUPPETEER_CACHE_DIR="$PWD/.pptr-browsers" node .pptr-report.mjs
cd ../.. && uv run pytest tests/ -x -q
```

All green, no page errors beyond the fixture's intentional 400/409. Read `report-live-reveal.png` and `report-source.png` with your own eyes before calling it done.

- [ ] **Step 7: Commit**

```bash
git add -A frontend/app src/pypsa_app/backend/static/app
git commit -m "feat(frontend): reading view is read only, editing islands removed"
```

---

## Known ceilings carried from the spec

- Blocks cannot nest inside other markdown constructs; `###` is prose.
- Undo history is lost passing through Reading mode, and on 409 adoption.
- Cross-section cut/paste of a fence mints a new block id (data cache is unaffected; keyed by spec, not id).
- Half-width text blocks from upcast data normalize to full width on their first editor round-trip (the dialect has no prose width syntax).
- Adjacent text blocks merge on parse.

## Self-review notes (already applied)

- Task 4's serialize fixture is subordinate to `source.ts`'s real fence field order.
- Task 8's `rowsHiddenIn` probe may read the exported StateField directly if the facet route is awkward; the assertions stand.
- Task 10's dead `strip` helper and Task 7's stray non-ASCII comment character are flagged inline for the transcriber.

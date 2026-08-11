# Report Live Preview editor

2026-08-04. Status: agreed in brainstorming, awaiting spec review.

## Goal

Replace the report's per-block editing islands with the Obsidian model: one
document, one caret, one undo stack, three views over the same text.

- **Source** — the whole report as raw markdown, always.
- **Live Preview** — rendered, except where the caret is: the region under the
  caret shows as markdown source, everything else as its rendered form. This is
  the default editing mode.
- **Reading** — the rendered document, never source, never editable.

The per-block work shipped earlier (fence flipping via toolbar, caret traversal
across islands) is superseded and deleted where noted below.

## Settled decisions

| Question | Decision |
|---|---|
| Editor engine | CodeMirror 6, Live Preview via block `Decoration.replace` |
| Storage | Projection. Server keeps `ReportContent` JSON, markdown is generated for the editor and parsed back. `document.ts` is the only file that knows the mapping. |
| Side-by-side blocks | Yes, in the editor too. Consecutive fences pack into a row while widths sum to ≤ 1. Caret anywhere inside a row reveals the whole row as source. |
| Width syntax | Fractions. `width: 0.5`, float, 0 < w ≤ 1, default 1. Backend enum becomes float, `ReportContent.version` bumps to 2 with a `mode="before"` upcast. |
| Hero metrics | Dropped as a concept. `content.kpis` is removed from the schema; the upcast folds v1 kpis into a leading `## Headlines` section with `width: 0.33`. A metric is a block wherever it lives. |
| Reading mode | The existing rendered view, made truly read-only. Editing chrome (click-to-edit text, inline title inputs, tail composers, drag-and-drop, add buttons) is deleted, not hidden. |
| Report name | Stays in the view header, not in the document text. Matches Obsidian, where the note title is not part of the body. |

## The one principle

**Caret inside → markdown source. Caret outside → rendered.**

The same rule governs a chart row, a `**bold**` run, a heading, a bullet. One
mechanism (selection-aware decorations), one behaviour to learn. The reveal
unit for fences is the *row*, not the single fence, so the rendered widget and
an editable fence never coexist and there is no ambiguous seam between two
side-by-side charts.

## The markdown dialect

A closed subset, as `markdown.tsx` already establishes for prose. Nothing else
is markup; unrecognised lines are prose, stored verbatim inside a text block
and rendered as the literal characters. Nothing an author types is ever lost,
it just isn't special.

```
## Capacity                    ← section boundary (## only; # is not used)

Coal is out by 2035.           ← contiguous prose run = one text block,
                                  blank lines inside the run included

```chart
statistic: optimal_capacity
viz: bar
width: 0.5
```
```chart                       ← widths 0.5 + 0.5 ≤ 1: same row
statistic: installed_capacity
viz: bar
width: 0.5
```
```

- `## Heading` opens a section. Content before the first `##` becomes a
  leading section with an empty title, which the reading view renders without
  a heading row.
- A contiguous run of non-fence, non-heading lines is one text block. Parse
  therefore merges adjacent text blocks; the round-trip property is
  `serialize(parse(s))` idempotent after one normalizing pass, and
  `parse(serialize(c), c) ≡ c` exactly for any `c` the parser itself produced.
- Fences are today's `source.ts` grammar with `width` as a float. `kpi`
  fences gain `width` (backend adds the field).
- Row packing: consecutive fence blocks accumulate while Σwidth ≤ 1; a text
  block, heading, or overflow starts a new row. Text blocks with width < 1
  pack by the same rule.

## Architecture

Two rendering surfaces over one document, per mode:

```
                 ReportContent (JSON, server truth)
                      │  serializeDocument        ▲ parseDocument
                      ▼                           │ (debounced, id-reconciled)
Reading mode     ReportDocument (existing,   CodeMirror EditorState
                 read-only, rows.ts layout)  (working truth while editing)
                                                  │
                                    Live: widget + preview decorations ON
                                    Source: decorations OFF (Compartment)
```

### New files

- **`document.ts`** — pure. `serializeDocument(content): string` and
  `parseDocument(text, prev: ReportContent): ReportContent`. Owns the dialect
  above and id reconciliation. The only file that knows markdown ⇄ JSON, so a
  future move to stored markdown replaces this file and the schema, nothing
  else.
- **`rows.ts`** — pure. Blocks → row groups by the packing rule. Used by both
  the editor's widget field and the reading view's layout, so the two views
  cannot disagree about rows.
- **`ReportEditor.tsx`** — the CM6 host. One `EditorView`. A `StateField`
  recomputes row ranges on `docChanged` and visibility on `selectionSet`,
  emitting `Decoration.replace({block: true})` per row whose range does not
  contain the selection head. An `updateListener` debounces ~300 ms into
  `parseDocument` → the existing `update()` → the existing autosave chain in
  `use-report.ts` (its 800 ms debounce, save chaining, and concurrency token
  unchanged).
- **`widgets.tsx`** — the row widget. `toDOM` renders an empty host `div`;
  a portal registry lifts each host into the React tree via `createPortal`,
  so chart widgets live under the app's providers (QueryClient, carrier
  colors) and are real `ChartContent`/`KpiTile` renders. `eq()` compares
  block ids + fence texts + widths, so typing prose elsewhere never remounts
  a chart.
- **`autocomplete.ts`** — the slash menu as a CM6 completion source: `/` at
  line start offers the same command list `SlashMenu.tsx` holds today and
  inserts a fence or heading.

### Modes

A three-state control in the report header: Reading, Live, Source. Default is
Live for an editable report, Reading forced when `readOnly` (demo) or the
viewer may not write. Live ↔ Source is a `Compartment` reconfigure on the same
`EditorState`, so undo history survives. Switching to Reading unmounts the
editor; switching back re-serializes from `content` (undo history is lost at
that boundary; accepted). Print forces Reading.

### Identity reconciliation (in `document.ts`)

Parsed blocks carry no ids. Match against `prev`:

1. Exact fence-text (or text-block-text) equality — the overwhelming
   per-keystroke case, unmoved blocks match trivially.
2. LCS over the remainder, so an edited fence keeps its id by position.
3. Unmatched → `newId()`.

Sections match by title equality then LCS, same scheme. Getting this wrong
reassigns ids on every keystroke and remounts every chart; it is the
correctness core of the feature alongside the round-trip, and both live in
pure functions.

### Data flow rules

- Opening the editor serializes once. From then on the editor text is the
  working truth; nothing flows editor-ward on ordinary saves.
- The only inbound path is 409 adoption: serialize the server's document,
  create a fresh `EditorState`, accept losing the caret. The current UI loses
  the draft there too.
- A fence that stops parsing mid-edit stays in the text (it is just lines) but
  drops out of the parsed document until it parses again. The block's content
  is never lost because the text is the truth while editing. In Live Preview
  an unparseable fence renders as source with a destructive underline and a
  short message, like `FenceEditor` does today. It never blocks typing or
  saving the rest.

## Backend change

`schemas/report.py`:

- `BlockWidth` → `float` with `0 < width <= 1`, default `1.0`. `KpiBlock`
  gains `width: float = 1.0`.
- `ReportContent.version: Literal[2] = 2`, plus a `model_validator
  (mode="before")` upcasting v1 blobs: `half → 0.5`, `full → 1.0`, and
  `kpis` folded into a leading `## Headlines` section with `width: 0.33`,
  then `kpis` removed.
- No alembic migration. `content` is a JSON column; old rows upcast on read
  forever and the next save writes v2.
- `services/report.py` default template updated to the new shape.
- `npm run gen:api` regenerates the frontend types.

## Frontend changes outside the editor

- **`ReportDocument.tsx` / `Section.tsx`** — reading view only. The hero row
  is deleted (kpis are blocks). Section's two-column grid becomes rows.ts
  flex rows honouring fractional widths. All editing chrome goes: inline
  title `Input`, `AddBlockMenu`, tail composer, add-metric and add-section
  buttons, drag-and-drop wiring.
- **Block toolbar** in Live Preview widgets: Refresh, Edit (opens
  `BlockDialog`, which then dispatches the re-serialized fence back into the
  editor text), Fullscreen, Download PNG. Delete, width, and reorder are text
  operations now.
- **`BlockDialog.tsx`** — kept, reached from the widget toolbar. Width
  control becomes a fraction input.
- **`Toc.tsx`** — unchanged for Reading. In Live/Source it reads sections
  from the parsed content and scrolls the editor to the heading's position.
- **Statistics batching (`stat-batcher.ts`, `specKey`)** — unchanged; widgets
  render the same query hooks.

### Deletions

- `caret.tsx`, `caret.test.ts`, `caret-nav.test.tsx` (this session's
  traversal — superseded).
- `FenceEditor.tsx`, `fence-editor.test.tsx` (the editor is the fence
  experience).
- `SlashTextarea` and `SlashMenu.tsx` (replaced by the CM6 completion
  source; `blockForCommand` and the command list move to `autocomplete.ts`).
- `dnd.ts` and the reports' use of `use-edge-drag` (reorder is cut/paste).
- `TextContent` draft editing and `BlockTail` in `Block.tsx`/`Section.tsx`,
  with `text-block.test.tsx` and `slash-menu.test.tsx` (their surviving
  concerns — commit-on-blur semantics, command list — move to the editor and
  autocomplete tests).
- The pptr traversal and fence-flip phases, replaced by editor phases.

The sweep happens in stage 7, after the editor is proven. Until then the old
editing chrome coexists with the new modes so no stage regresses editing.

New dependencies: `@codemirror/state`, `@codemirror/view`,
`@codemirror/language`, `@codemirror/commands`, `@codemirror/autocomplete`,
`@codemirror/lang-markdown`. Lazy-loaded with the report chunk.

## Prose live preview

Last stage, separable. Selection-aware mark decorations over the existing
subset only: `**bold**`, `*italic*`, `` `code` ``, links, `- ` bullets,
`## ` headings. Markers hidden and content styled when the caret is outside
the run, literal text when inside. No new syntax.

## Error handling summary

| Failure | Behaviour |
|---|---|
| Unparseable fence mid-edit | Renders as source with destructive underline; rest of document saves normally |
| Chart data error | Unchanged — widget hosts the existing ChartContent error states |
| 409 conflict | Adopt server document, fresh editor state, toast as today |
| Round-trip drift | Prevented by property test, not handled at runtime |

## Testing

- **`document.test.ts`** — the heaviest file. Round-trip property over
  generated documents (`parse(serialize(c), c) ≡ c`, serialize∘parse
  idempotent). Id stability: typing inside a fence keeps its id; reordering
  two fences keeps ids with their text; delete-and-retype mints a new id.
  Unknown lines fold into text verbatim. v2 fixtures only.
- **`rows.test.ts`** — packing: 0.5/0.5 pairs; 0.33×3 in one row;
  0.5/0.5/0.5 wraps; text/heading breaks a row; Σ > 1 wraps.
- **Editor tests (jsdom)** — reveal on caret entry/exit, one undo stack
  across blocks, debounced parse calls `update` once per pause, unparseable
  fence shows its message.
- **Backend** — table-driven upcast test: v1 widths, kpi fold, v2
  passthrough.
- **pptr harness** — new editor phases: toggle to Live; type a heading and
  see the section appear in the Toc; move the caret into a chart row and see
  two fences (canvas count drops), edit one, move out, one PUT with the
  fraction width; toggle Source and see raw markdown; Reading and print
  phases still pass. Screenshot: a revealed row beside a rendered one.

## Staged delivery

Each stage ships green on its own:

1. Backend width float + kpi fold + `gen:api`.
2. `document.ts` + `rows.ts`, pure, fully tested.
3. Reading view on rows.ts, hero row rendered as ordinary blocks (visible
   change: fractional layout). Editing chrome stays for now.
4. CM6 editor in Source mode + mode toggle (visible change: the single text
   field for the full report).
5. Live Preview row widgets + autocomplete.
6. Prose live preview decorations.
7. Deletion sweep (old editing chrome, superseded files) + pptr rewrite.
   Reading becomes truly read-only here.

## Known ceilings

- Blocks cannot nest inside other constructs (a chart in a blockquote, a
  metric in a table cell). `###` renders as prose, not as a Toc-anchored
  sub-section.
- Undo history is lost when passing through Reading mode.
- 409 adoption loses the caret position.
- Adjacent text blocks merge on parse (normalization, not data loss).

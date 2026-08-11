/**
 * Chart and metric rows in Live Preview. The reveal unit is the row. A caret
 * outside renders the row as one widget, a caret inside removes the widget and
 * leaves both fences as ordinary text. The rendered and editable states never
 * coexist, so there is no seam between side-by-side charts.
 *
 * Widgets carry no React roots of their own. Each mounts an empty host div and
 * a registry lifts it into the app's tree through createPortal, so charts keep
 * the query client, carrier colors and theme they have everywhere else.
 */
import { useSyncExternalStore } from "react"
import { createPortal } from "react-dom"
import { Facet, StateField, type EditorState, type Extension, type Text } from "@codemirror/state"
import { Decoration, type DecorationSet, EditorView, WidgetType } from "@codemirror/view"
import type { ChartBlock, KpiBlock } from "./blocks"
import { Block } from "./Block"
import { scanDocument, type DocToken } from "./document"
import { packRows } from "./rows"

export interface RowSpec {
  from: number
  to: number
  /** Identical content gives an identical key, so typing elsewhere never remounts a chart. */
  key: string
  blocks: (ChartBlock | KpiBlock)[]
}

type Fence = Omit<Extract<DocToken, { kind: "fence" }>, "block"> & { block: ChartBlock | KpiBlock }

export function computeRows(text: string, tokens: DocToken[] = scanDocument(text)): RowSpec[] {
  const fences = tokens.filter((t): t is Fence => t.kind === "fence" && t.block !== null)

  // A run is fences with nothing but blank space between them. Anything else in
  // the gap closes the run, so prose is never packed beside a chart.
  const runs: Fence[][] = []
  let run: Fence[] = []
  let end = 0
  for (const fence of fences) {
    if (run.length && /\S/.test(text.slice(end, fence.from))) {
      runs.push(run)
      run = []
    }
    run.push(fence)
    end = fence.to
  }
  if (run.length) runs.push(run)

  // Two byte-identical rows still need different keys, so occurrences count.
  const seen = new Map<string, number>()
  return runs.flatMap((tokens) =>
    packRows(tokens.map((token) => ({ token, width: token.block.width ?? 1 }))).map((row) => {
      const body = row.map((r) => r.token.text).join("\n")
      const n = (seen.get(body) ?? 0) + 1
      seen.set(body, n)
      return {
        from: row[0].token.from,
        to: row[row.length - 1].token.to,
        key: `${body}#${n}`,
        blocks: row.map((r) => r.token.block),
      }
    }),
  )
}

/**
 * One parse per document version, shared by everything that needs it. The reveal
 * follows the caret as much as the text, so the decorations rebuild on selection
 * changes too — and CodeMirror hands those the very same immutable Text, which is
 * what makes this cache hit instead of reparsing on every arrow key.
 */
const parses = new WeakMap<Text, { text: string; tokens: DocToken[]; rows: RowSpec[] }>()

export function docParse(doc: Text) {
  let parse = parses.get(doc)
  if (!parse) {
    const text = doc.toString()
    const tokens = scanDocument(text)
    parse = { text, tokens, rows: computeRows(text, tokens) }
    parses.set(doc, parse)
  }
  return parse
}

/** Where widget hosts are collected for the React side to portal into. */
export class WidgetRegistry {
  private hosts = new Map<string, { el: HTMLElement; row: RowSpec }>()
  private listeners = new Set<() => void>()
  // useSyncExternalStore compares snapshots by identity, so the array is cached.
  private cache: { el: HTMLElement; row: RowSpec }[] = []

  mount(row: RowSpec, el: HTMLElement) {
    this.hosts.set(row.key, { el, row })
    this.emit()
  }

  unmount(key: string, el: HTMLElement) {
    if (this.hosts.get(key)?.el !== el) return
    this.hosts.delete(key)
    this.emit()
  }

  subscribe = (fn: () => void) => {
    this.listeners.add(fn)
    return () => {
      this.listeners.delete(fn)
    }
  }

  snapshot = () => this.cache

  private emit() {
    this.cache = [...this.hosts.values()]
    for (const fn of this.listeners) fn()
  }
}

/** The registry a view mounts hosts into, so the field itself stays one instance. */
const orphaned = new WidgetRegistry()
const registryFacet = Facet.define<WidgetRegistry, WidgetRegistry>({
  combine: (values) => values[0] ?? orphaned,
})

class RowWidget extends WidgetType {
  row: RowSpec
  registry: WidgetRegistry

  constructor(row: RowSpec, registry: WidgetRegistry) {
    super()
    this.row = row
    this.registry = registry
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

  /** The charts own their pointer, so CM6 must not read clicks in here as caret moves. */
  ignoreEvent() {
    return true
  }

  get estimatedHeight() {
    return 320
  }
}

const build = (state: EditorState): DecorationSet => {
  const registry = state.facet(registryFacet)
  const head = state.selection.main.head
  return Decoration.set(
    docParse(state.doc)
      .rows.filter((row) => head < row.from || head > row.to)
      .map((row) =>
        Decoration.replace({ widget: new RowWidget(row, registry), block: true }).range(row.from, row.to),
      ),
  )
}

/** Exported so a test can read the reveal without a view. */
export const rowField = StateField.define<DecorationSet>({
  create: build,
  update(deco, tr) {
    // The reveal follows the caret as much as the text, so both rebuild it.
    if (tr.docChanged || tr.selection) return build(tr.state)
    return deco
  },
  provide: (f) => EditorView.decorations.from(f),
})

export const rowDecorations = (registry: WidgetRegistry): Extension => [registryFacet.of(registry), rowField]

/**
 * A fence that describes no block cannot be a widget, so it stays the text it is
 * and says why. Unlike the rows themselves this is not reveal-gated, since the
 * caret being inside is exactly when the message is worth reading.
 */
const BROKEN = Decoration.line({
  class: "cm-rp-broken",
  attributes: { title: "not a valid chart or metric fence" },
})

const buildBroken = (state: EditorState): DecorationSet =>
  Decoration.set(
    docParse(state.doc).tokens.flatMap((token) => {
      if (token.kind !== "fence" || token.block) return []
      const lines = []
      for (let pos = token.from; pos <= token.to; ) {
        const line = state.doc.lineAt(pos)
        lines.push(BROKEN.range(line.from))
        pos = line.to + 1
      }
      return lines
    }),
  )

const brokenField = StateField.define<DecorationSet>({
  create: buildBroken,
  update: (deco, tr) => (tr.docChanged ? buildBroken(tr.state) : deco),
  provide: (f) => EditorView.decorations.from(f),
})

export const brokenFences: Extension = [
  brokenField,
  EditorView.theme({
    ".cm-rp-broken": {
      textDecoration: "underline wavy var(--destructive)",
      textUnderlineOffset: "3px",
    },
  }),
]

/** Test probe: which line numbers the field marks unparseable. */
export function brokenLinesIn(state: EditorState): number[] {
  const out: number[] = []
  const iter = state.field(brokenField).iter()
  while (iter.value) {
    out.push(state.doc.lineAt(iter.from).number)
    iter.next()
  }
  return out
}

/** Test probe: which ranges the field currently hides. */
export function rowsHiddenIn(state: EditorState): [number, number][] {
  const out: [number, number][] = []
  const iter = state.field(rowField).iter()
  while (iter.value) {
    out.push([iter.from, iter.to])
    iter.next()
  }
  return out
}

export function WidgetPortals({
  registry,
  networkIds,
  onEditBlock,
  onSource,
}: {
  registry: WidgetRegistry
  networkIds: string[]
  /** By position, not by value: the row a widget holds is only a key by the time it is clicked. */
  onEditBlock: (row: RowSpec, index: number) => void
  onSource: (row: RowSpec, index: number) => void
}) {
  const hosts = useSyncExternalStore(registry.subscribe, registry.snapshot)
  return (
    <>
      {hosts.map(({ el, row }) =>
        createPortal(
          <div
            className="flex gap-8 py-2"
            // The widget swallows CM6's own click handling, so without this the
            // browser drops the caret on the text beside the row and nothing
            // reveals. A press on the block itself is a request for its source;
            // one on a control, or inside a chart's plot, is not.
            onMouseDown={(e) => {
              const target = e.target as HTMLElement
              if (target.closest("button, a, canvas, .js-plotly-plot")) return
              e.preventDefault()
              const index = Array.from(e.currentTarget.children).findIndex((c) => c.contains(target))
              onSource(row, Math.max(0, index))
            }}
          >
            {row.blocks.map((block, i) => (
              <div key={`${row.key}-${i}`} className="min-w-0" style={{ flexBasis: `${(block.width ?? 1) * 100}%` }}>
                <Block
                  networkIds={networkIds}
                  block={block}
                  onEdit={() => onEditBlock(row, i)}
                  onSource={() => onSource(row, i)}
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

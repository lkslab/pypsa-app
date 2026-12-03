/**
 * `::chart{...}`, an atom leaf node carrying a whole inline chart definition plus frame attrs,
 * with `chartAttrsFromLine` and `chartLine` as its line parser and serializer.
 */
import { Node, PasteRule } from "@tiptap/core"
import type { Node as ProseMirrorNode } from "@tiptap/pm/model"
import type { MarkdownToken, MarkdownTokenizer } from "@tiptap/core"
import { ReactNodeViewRenderer } from "@tiptap/react"
import { CHART_ATTRS } from "@/features/charts"
import { LEAF_LINE, formatLeafLine, parseAttrs, parseLeafLine } from "@/lib/directive"
import { ChartNodeView } from "../ChartNodeView"
import { OPAQUE_NAME } from "./opaque-block"

export interface ChartDirectiveOptions {
  /** The project the chart renders against; the node view reads it. */
  projectId?: string
  /** Reads the report's current title; set only on the editable mount, which is where "Add to map" shows. */
  getReportName?: () => string | undefined
  /** Reads the report's slug for "Adjust in chat"; set only on the editable mount. */
  getReportSlug?: () => string | undefined
}

export const CHART_NAME = "chartDirective"

const NAMED_ATTRS: readonly string[] = CHART_ATTRS

/** The attrs of one `::chart{...}` line, null for anything else. */
export function chartAttrsFromLine(text: string): Record<string, string> | null {
  const parsed = parseLeafLine(text)
  return parsed?.name === "chart" ? parsed.attrs : null
}

// The backend's `parse_leaf_lines` pattern for `::chart`, applied per line.
const CHART_SOURCE_LINE = /^::chart(?:\{.*\})?[ \t]*\r?$/

function sourceChartLines(text: string): number {
  return text.split("\n").filter((line) => CHART_SOURCE_LINE.test(line)).length
}

/**
 * The 1-based ordinal of the chart node at `pos`, counted like the backend counts `::chart` lines:
 * a line-anchored `::chart` inside a code block or an opaque block counts too.
 */
export function chartOrdinal(doc: ProseMirrorNode, pos: number): number {
  let ordinal = 0
  doc.descendants((node, at) => {
    if (at > pos) return false
    if (node.type.name === CHART_NAME) ordinal += 1
    else if (node.type.name === "codeBlock") ordinal += sourceChartLines(node.textContent)
    else if (node.type.name === OPAQUE_NAME)
      ordinal += sourceChartLines(String(node.attrs.raw ?? ""))
    return true
  })
  return ordinal
}

/** One directive line from its attrs; a bare `::chart` when there are none. */
export function chartLine(attrs: Record<string, string>): string {
  return formatLeafLine("chart", attrs)
}

/**
 * A line's attrs as the node's: the named ones by key (null when absent), every other attr kept in `params`.
 */
export function chartNodeAttrs(attrs: Record<string, string>): Record<string, unknown> {
  const params: Record<string, string> = {}
  const node: Record<string, unknown> = Object.fromEntries(NAMED_ATTRS.map((key) => [key, null]))
  for (const [key, value] of Object.entries(attrs)) {
    if (NAMED_ATTRS.includes(key)) node[key] = value
    else params[key] = value
  }
  node.params = params
  return node
}

/** The node's attrs flattened back to a line's: the named ones present, then `params`. */
export function chartLineAttrs(attrs: Record<string, unknown>): Record<string, string> {
  const flat: Record<string, string> = {}
  for (const key of NAMED_ATTRS) {
    const value = attrs[key]
    if (value !== null && value !== undefined) flat[key] = String(value)
  }
  const params = (attrs.params ?? {}) as Record<string, string>
  for (const [key, value] of Object.entries(params)) flat[key] = value
  return flat
}

// A whole pasted `::chart{...}` line.
const PASTE_CHART = /^::chart\{.*\}$/

/** Block tokenizer for `::chart{...}` lines; every other `::name` line is the opaque block's. */
export const chartTokenizer: MarkdownTokenizer = {
  name: CHART_NAME,
  level: "block",

  start(src: string) {
    const match = /^::chart\b/m.exec(src.slice(1))
    return match ? match.index + 1 : -1
  },

  tokenize(src: string): MarkdownToken | undefined {
    const match = LEAF_LINE.exec(src)
    if (!match || match[1] !== "chart") return undefined
    return { type: CHART_NAME, raw: match[0], attributes: parseAttrs(match[2] ?? "") }
  },
}

export const ChartDirective = Node.create<ChartDirectiveOptions>({
  name: CHART_NAME,
  group: "block",
  atom: true,
  content: "",
  selectable: true,

  addOptions() {
    return { projectId: undefined }
  },

  addAttributes() {
    return {
      ...Object.fromEntries(NAMED_ATTRS.map((key) => [key, { default: null }])),
      params: { default: {} },
    }
  },

  parseHTML() {
    return [{ tag: `div[data-type="${CHART_NAME}"]` }]
  },

  renderHTML() {
    return ["div", { "data-type": CHART_NAME }]
  },

  addNodeView() {
    return ReactNodeViewRenderer(ChartNodeView, { trackNodeViewPosition: true })
  },

  // A plain-text paste skips the markdown path and lands in a paragraph, so reparse it here.
  addPasteRules() {
    return [
      new PasteRule({
        find: (text: string) => {
          const match = PASTE_CHART.exec(text)
          return match ? [{ index: match.index, text: match[0] }] : null
        },
        handler: ({ state, chain, range, match }) => {
          // `find` only sees the pasted substring, so require it to span the whole text block.
          const $from = state.doc.resolve(range.from)
          if (range.from !== $from.start() || range.to !== $from.end()) return null

          const parsed = this.editor.markdown?.parse(match[0])
          const node = parsed?.content?.[0]
          if (!node) return null
          chain().deleteRange(range).insertContentAt(range.from, node)
          return undefined
        },
      }),
    ]
  },

  markdownTokenName: CHART_NAME,
  markdownTokenizer: chartTokenizer,

  parseMarkdown: (token, helpers) =>
    helpers.createNode(
      CHART_NAME,
      chartNodeAttrs((token.attributes ?? {}) as Record<string, string>),
      [],
    ),

  renderMarkdown: (node) =>
    chartLine(chartLineAttrs((node.attrs ?? {}) as Record<string, unknown>)),
})

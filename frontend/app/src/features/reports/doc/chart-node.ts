/**
 * `::chart{...}`, an atom leaf node carrying a whole inline chart definition plus frame attrs,
 * with `chartAttrsFromLine` and `chartLine` as its line parser and serializer.
 */
import { Node } from "@tiptap/core"
import { ReactNodeViewRenderer } from "@tiptap/react"
import { CHART_ATTRS } from "@/features/charts"
import { formatAttrs, parseAttrs } from "@/lib/directive-attrs"
import { ChartNodeView } from "../ChartNodeView"

export interface ChartDirectiveOptions {
  /** The project the chart renders against; the node view reads it. */
  projectId?: string
}

export const CHART_NAME = "chartDirective"

const NAMED_ATTRS: readonly string[] = CHART_ATTRS

const DIRECTIVE_LINE = /^::chart\{(.*)\}$/

/** The attrs of one `::chart{...}` line, null for anything else. */
export function chartAttrsFromLine(text: string): Record<string, string> | null {
  const match = DIRECTIVE_LINE.exec(text.trim())
  return match ? parseAttrs(match[1]) : null
}

/** One directive line from its attrs; a bare `::chart` when there are none. */
export function chartLine(attrs: Record<string, string>): string {
  const formatted = formatAttrs(attrs)
  return formatted ? `::chart{${formatted}}` : "::chart"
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

  markdownTokenName: CHART_NAME,

  parseMarkdown: (token, helpers) =>
    helpers.createNode(CHART_NAME, chartNodeAttrs((token.attributes ?? {}) as Record<string, string>), []),

  renderMarkdown: (node) => chartLine(chartLineAttrs((node.attrs ?? {}) as Record<string, unknown>)),
})

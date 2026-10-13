/**
 * `::chart{...}`, an atom leaf node carrying a whole inline chart definition (`source`,
 * `form`, `networks`, `query`, the last two as their raw JSON strings) plus frame attrs. The
 * leaf directive grammar itself lives in `unknown-directive.ts`, shared with
 * the unknown-directive fallback. The React view it renders through
 * (`ChartNodeView.tsx`) lives one level up, since it needs JSX.
 */
import { Node } from "@tiptap/core"
import { ReactNodeViewRenderer } from "@tiptap/react"
import { ChartNodeView } from "../ChartNodeView"
import { formatAttrs } from "@/lib/directive-attrs"

export interface ChartDirectiveOptions {
  /** The project the chart renders against; the node view reads it. */
  projectId?: string
}

export const CHART_NAME = "chartDirective"

// Directive order, as the backend writes it.
const NAMED_ATTRS = ["source", "form", "networks", "query", "title", "subtitle", "caption", "credit", "width"] as const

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

  // Any brace attr outside NAMED_ATTRS is bucketed into `params` rather than dropped, so a round trip through the editor
  // preserves it.
  parseMarkdown: (token, helpers) => {
    const attributes = (token.attributes ?? {}) as Record<string, string>
    const params: Record<string, string> = {}
    const attrs: Record<string, unknown> = { params }
    for (const [key, value] of Object.entries(attributes)) {
      if ((NAMED_ATTRS as readonly string[]).includes(key)) {
        attrs[key] = value
      } else {
        params[key] = value
      }
    }
    return helpers.createNode(CHART_NAME, attrs, [])
  },

  renderMarkdown: node => {
    const attrs = (node.attrs ?? {}) as Record<string, unknown>
    const flat: Record<string, string> = {}
    for (const key of NAMED_ATTRS) {
      const value = attrs[key]
      if (value !== null && value !== undefined) {
        flat[key] = String(value)
      }
    }
    const params = (attrs.params ?? {}) as Record<string, string>
    for (const [key, value] of Object.entries(params)) {
      flat[key] = value
    }
    const formatted = formatAttrs(flat)
    return `::chart${formatted ? `{${formatted}}` : ""}`
  },
})

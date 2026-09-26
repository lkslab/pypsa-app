/**
 * `::plot{...}` - an atom leaf node for a chart. `kind` and `network` are the
 * only attrs a plot strictly needs, the other five named frame attrs and any
 * further brace attribute (bucketed into `params`) are optional. The leaf
 * directive grammar itself (the `::name{...}` tokenizer, shared with
 * `figureDirective` and the `unknownDirective` fallback) lives in
 * `unknown-directive.ts`. The React view it renders through
 * (`PlotNodeView.tsx`) lives one level up, since it needs JSX.
 *
 * `fresh` is editor-only state, not a directive attr: the slash menu's Chart
 * item sets it to open the pill's params popover the instant the node lands.
 * It's absent from `NAMED_ATTRS`, so `renderMarkdown` never writes it and
 * `parseMarkdown` never reads it back, a saved-and-reloaded report always
 * gets the schema default (`false`) instead of reopening the popover.
 */
import { Node } from "@tiptap/core"
import { ReactNodeViewRenderer } from "@tiptap/react"
import { PlotNodeView } from "../PlotNodeView"
import { formatAttrs } from "@/lib/directive-attrs"

export const PLOT_NAME = "plotDirective"

const NAMED_ATTRS = ["kind", "network", "width", "title", "subtitle", "caption", "source"] as const

export const PlotDirective = Node.create({
  name: PLOT_NAME,
  group: "block",
  atom: true,
  content: "",
  selectable: true,

  addAttributes() {
    return {
      kind: { default: null },
      network: { default: null },
      width: { default: null },
      title: { default: null },
      subtitle: { default: null },
      caption: { default: null },
      source: { default: null },
      params: { default: {} },
      fresh: { default: false },
    }
  },

  parseHTML() {
    return [{ tag: `div[data-type="${PLOT_NAME}"]` }]
  },

  renderHTML() {
    return ["div", { "data-type": PLOT_NAME }]
  },

  addNodeView() {
    return ReactNodeViewRenderer(PlotNodeView, { trackNodeViewPosition: true })
  },

  markdownTokenName: PLOT_NAME,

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
    return helpers.createNode(PLOT_NAME, attrs, [])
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
    return `::plot${formatted ? `{${formatted}}` : ""}`
  },
})

/**
 * `::figure{...}` - an atom leaf node referencing a project figure by id. The
 * leaf directive grammar itself lives in `unknown-directive.ts`, shared with
 * `plotDirective` and the unknown-directive fallback. The React view it
 * renders through (`FigureNodeView.tsx`) lives one level up, since it needs
 * JSX — see `plot-node.ts`'s matching comment.
 */
import { Node } from "@tiptap/core"
import { ReactNodeViewRenderer } from "@tiptap/react"
import { FigureNodeView } from "../FigureNodeView"
import { formatAttrs } from "./directive-attrs"

export const FIGURE_NAME = "figureDirective"

const NAMED_ATTRS = ["id", "width", "title", "subtitle", "caption", "source"] as const

export const FigureDirective = Node.create({
  name: FIGURE_NAME,
  group: "block",
  atom: true,
  content: "",
  selectable: true,

  addAttributes() {
    return {
      id: { default: null },
      width: { default: null },
      title: { default: null },
      subtitle: { default: null },
      caption: { default: null },
      source: { default: null },
    }
  },

  parseHTML() {
    return [{ tag: `div[data-type="${FIGURE_NAME}"]` }]
  },

  renderHTML() {
    return ["div", { "data-type": FIGURE_NAME }]
  },

  addNodeView() {
    return ReactNodeViewRenderer(FigureNodeView, { trackNodeViewPosition: true })
  },

  markdownTokenName: FIGURE_NAME,

  parseMarkdown: (token, helpers) => {
    const attributes = (token.attributes ?? {}) as Record<string, string>
    const attrs: Record<string, unknown> = {}
    for (const key of NAMED_ATTRS) {
      if (key in attributes) {
        attrs[key] = attributes[key]
      }
    }
    return helpers.createNode(FIGURE_NAME, attrs, [])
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
    const formatted = formatAttrs(flat)
    return `::figure${formatted ? `{${formatted}}` : ""}`
  },
})

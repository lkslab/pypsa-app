/**
 * `:run{id="…"}` / `:network{…}` / `:report{…}` - a single-colon inline atom
 * referencing another entity in the project, the inline sibling of the
 * `::name{...}` leaf directive grammar in `unknown-directive.ts`. Unlike that
 * grammar's block-level tokenizer, this one runs at marked's inline level, so
 * it only ever matches within already-tokenized inline text (never inside a
 * code span, which marked's own tokenizer claims first) and never intercepts
 * a `::plot{...}` line, that's a block token before inline tokenizing ever
 * starts. A reference naming no non-empty `id`, or a kind this app doesn't
 * know, is left for marked's default inline text handling, so `:run{}` and
 * `:task{id="x"}` stay literal instead of becoming a node with an empty id.
 * The React view it renders through (`EntityRefNodeView.tsx`) lives one level
 * up, since it needs JSX.
 */
import { Node } from "@tiptap/core"
import type { MarkdownToken, MarkdownTokenizer } from "@tiptap/core"
import { ReactNodeViewRenderer } from "@tiptap/react"
import { EntityRefNodeView } from "../EntityRefNodeView"
import { formatAttrs, parseAttrs } from "@/lib/directive-attrs"

export const ENTITY_REF_NAME = "entityRef"

const ENTITY_REF = /^:(run|network|report)\{([^}\n]*)\}/

export const entityRefTokenizer: MarkdownTokenizer = {
  name: ENTITY_REF_NAME,
  level: "inline",

  start(src: string) {
    const match = /:(run|network|report)\{/.exec(src)
    return match ? match.index : -1
  },

  tokenize(src: string): MarkdownToken | undefined {
    const match = ENTITY_REF.exec(src)
    if (!match) {
      return undefined
    }
    const [raw, kind, body] = match
    const { id } = parseAttrs(body)
    if (!id) {
      return undefined
    }
    return { type: ENTITY_REF_NAME, raw, attributes: { kind, id } }
  },
}

export const EntityRefNode = Node.create({
  name: ENTITY_REF_NAME,
  inline: true,
  group: "inline",
  atom: true,
  content: "",
  selectable: true,

  addAttributes() {
    return {
      kind: { default: null },
      id: { default: null },
    }
  },

  parseHTML() {
    return [{ tag: `span[data-type="${ENTITY_REF_NAME}"]` }]
  },

  renderHTML() {
    return ["span", { "data-type": ENTITY_REF_NAME }]
  },

  addNodeView() {
    return ReactNodeViewRenderer(EntityRefNodeView, { as: "span" })
  },

  markdownTokenName: ENTITY_REF_NAME,
  markdownTokenizer: entityRefTokenizer,

  parseMarkdown: (token, helpers) => {
    const kind = (token.attributes?.kind ?? "") as string
    const id = (token.attributes?.id ?? "") as string
    return helpers.createNode(ENTITY_REF_NAME, { kind, id })
  },

  renderMarkdown: node => {
    const attrs = (node.attrs ?? {}) as { kind?: string; id?: string }
    return `:${attrs.kind}{${formatAttrs({ id: attrs.id ?? "" })}}`
  },
})

/** `:run{id="…"}` / `:network{…}` / `:report{…}`, an inline atom referencing another project entity. */
import { Node } from "@tiptap/core"
import type { MarkdownToken, MarkdownTokenizer } from "@tiptap/core"
import { ReactNodeViewRenderer } from "@tiptap/react"
import { EntityRefNodeView } from "../EntityRefNodeView"
import { REF_KINDS } from "@/components/references/kinds"
import { entityRefPattern, formatEntityRef, parseEntityRef } from "@/lib/directive"

export const ENTITY_REF_NAME = "entityRef"

const ENTITY_REF_START = entityRefPattern(REF_KINDS)

export const entityRefTokenizer: MarkdownTokenizer = {
  name: ENTITY_REF_NAME,
  level: "inline",

  start(src: string) {
    const match = ENTITY_REF_START.exec(src)
    return match ? match.index : -1
  },

  tokenize(src: string): MarkdownToken | undefined {
    const ref = parseEntityRef(src, REF_KINDS)
    return ref
      ? { type: ENTITY_REF_NAME, raw: ref.raw, attributes: { kind: ref.kind, id: ref.id } }
      : undefined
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

  // ProseMirror's base keymap only deletes an inline atom before the cursor through native
  // contenteditable text mutation, which never fires for an atom node - without this, Backspace
  // right after the chip is a no-op instead of removing it as one unit.
  addKeyboardShortcuts() {
    return {
      Backspace: () => {
        const { selection } = this.editor.state
        const { $from } = selection
        if (!selection.empty || $from.nodeBefore?.type.name !== ENTITY_REF_NAME) {
          return false
        }
        return this.editor.commands.deleteRange({
          from: $from.pos - $from.nodeBefore.nodeSize,
          to: $from.pos,
        })
      },
    }
  },

  markdownTokenName: ENTITY_REF_NAME,
  markdownTokenizer: entityRefTokenizer,

  parseMarkdown: (token, helpers) => {
    const kind = (token.attributes?.kind ?? "") as string
    const id = (token.attributes?.id ?? "") as string
    return helpers.createNode(ENTITY_REF_NAME, { kind, id })
  },

  renderMarkdown: (node) => {
    const attrs = (node.attrs ?? {}) as { kind?: string; id?: string }
    return formatEntityRef(attrs.kind ?? "", attrs.id ?? "")
  },
})

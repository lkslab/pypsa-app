/**
 * `:run{id="…"}` / `:network{…}` / `:report{…}`, a single-colon inline atom
 * referencing another entity in the project, the inline sibling of the
 * `::name{...}` leaf directive grammar in `unknown-directive.ts`. Runs at
 * marked's inline level, so it never matches inside a code span or a
 * `::chart{...}` block line, both claimed first. The grammar is exactly the
 * backend's `_ENTITY_REF_RE` (single `id="…"` attribute, nothing else): an
 * unknown kind, a missing `id`, an unquoted value or any extra attribute is
 * left for marked's default text handling instead of round-tripping through
 * a canonical rewrite the referee wouldn't recognize either. The React view
 * (`EntityRefNodeView.tsx`) lives one level up, since it needs JSX.
 */
import { Node } from "@tiptap/core"
import type { MarkdownToken, MarkdownTokenizer } from "@tiptap/core"
import { ReactNodeViewRenderer } from "@tiptap/react"
import { EntityRefNodeView } from "../EntityRefNodeView"
import { REF_KINDS } from "@/components/references/kinds"

export const ENTITY_REF_NAME = "entityRef"

const KIND_ALTERNATION = REF_KINDS.join("|")
const ENTITY_REF_START = new RegExp(`:(${KIND_ALTERNATION})\\{`)
const ENTITY_REF = new RegExp(`^:(${KIND_ALTERNATION})\\{id="([^"\\n]*)"\\}`)

export const entityRefTokenizer: MarkdownTokenizer = {
  name: ENTITY_REF_NAME,
  level: "inline",

  start(src: string) {
    const match = ENTITY_REF_START.exec(src)
    return match ? match.index : -1
  },

  tokenize(src: string): MarkdownToken | undefined {
    const match = ENTITY_REF.exec(src)
    if (!match) {
      return undefined
    }
    const [raw, kind, id] = match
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
        return this.editor.commands.deleteRange({ from: $from.pos - $from.nodeBefore.nodeSize, to: $from.pos })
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

  renderMarkdown: node => {
    const attrs = (node.attrs ?? {}) as { kind?: string; id?: string }
    // Unlike the brace-attrs directive grammar (`formatAttrs`/`parseAttrs`), the id here is
    // never escaped on parse (see `ENTITY_REF` above, a raw `[^"\n]*` capture), so it must go
    // back out as-is too, not through `formatAttrs`, which would double an id's own backslash.
    return `:${attrs.kind}{id="${attrs.id ?? ""}"}`
  },
})

/** Fallback for any block the tokenizer cannot type, kept as one `raw` string, shown as a chip and written back verbatim. */
import { Node } from "@tiptap/core"
import type { MarkdownToken, MarkdownTokenizer } from "@tiptap/core"
import { ReactNodeViewRenderer } from "@tiptap/react"
import { Lexer } from "marked"
import { LEAF_LINE } from "@/lib/directive"
import { OpaqueBlockView } from "../OpaqueBlockView"

export const OPAQUE_NAME = "opaqueBlock"

const HTML_COMMENT = /^<!--[\s\S]*?-->[ \t]*(?:\n|$)/

/** The opaque token for source `raw`, trailing newlines kept off the node's `raw` attr. */
export function opaqueToken(raw: string): MarkdownToken {
  return { type: OPAQUE_NAME, raw, attributes: { raw: raw.replace(/\n+$/, "") } }
}

export const opaqueBlockTokenizer: MarkdownTokenizer = {
  name: OPAQUE_NAME,
  level: "block",

  start(src: string) {
    const match = /^(?:::[A-Za-z]|<)/m.exec(src.slice(1))
    return match ? match.index + 1 : -1
  },

  tokenize(src: string): MarkdownToken | undefined {
    const leaf = LEAF_LINE.exec(src)
    if (leaf) return leaf[1] === "chart" ? undefined : opaqueToken(leaf[0])

    if (!src.startsWith("<")) return undefined
    const comment = HTML_COMMENT.exec(src)
    if (comment) return opaqueToken(comment[0])

    const html = Lexer.rules.block.gfm.html.exec(src)
    return html ? opaqueToken(html[0]) : undefined
  },
}

export const OpaqueBlock = Node.create({
  name: OPAQUE_NAME,
  group: "block",
  atom: true,
  content: "",
  selectable: true,

  addAttributes() {
    return {
      raw: { default: "" },
    }
  },

  parseHTML() {
    return [{ tag: `div[data-type="${OPAQUE_NAME}"]` }]
  },

  renderHTML() {
    return ["div", { "data-type": OPAQUE_NAME }]
  },

  addNodeView() {
    return ReactNodeViewRenderer(OpaqueBlockView)
  },

  markdownTokenName: OPAQUE_NAME,
  markdownTokenizer: opaqueBlockTokenizer,

  parseMarkdown: (token, helpers) =>
    helpers.createNode(OPAQUE_NAME, { raw: (token.attributes?.raw ?? "") as string }),

  renderMarkdown: (node) => (node.attrs?.raw ?? "") as string,
})

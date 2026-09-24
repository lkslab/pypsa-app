/**
 * A `<!-- ... -->` line, carried verbatim so a study report's `<!-- refs: ... -->`
 * and `<!-- z:extra ... -->` markers survive a human edit. `@tiptap/markdown`
 * runs raw HTML through the browser's own HTML parser (see `extensions.ts`'s
 * own doc comment), which turns a comment into a DOM `Comment` node the schema
 * has no rule for, so it silently vanishes without this node claiming the
 * token first - the same `unknownDirective` verbatim-carrier shape, one level
 * up from the directive grammar. Claims a comment whole whether it sits on
 * one line or several: the referee's scaffold wraps its `TODO(...)` slot
 * comments over multiple lines, and one left to the plain HTML path would
 * either vanish or, when its text happens to contain `<angle brackets>`,
 * surface as literal prose and get saved back that way.
 */
import { Node } from "@tiptap/core"
import type { MarkdownToken, MarkdownTokenizer } from "@tiptap/core"

export const HTML_COMMENT_NAME = "htmlComment"

const HTML_COMMENT = /^<!--[\s\S]*?-->[ \t]*(?:\n|$)/

export const htmlCommentTokenizer: MarkdownTokenizer = {
  name: HTML_COMMENT_NAME,
  level: "block",

  start(src: string) {
    const match = /^<!--/m.exec(src.slice(1))
    return match ? match.index + 1 : -1
  },

  tokenize(src: string): MarkdownToken | undefined {
    const match = HTML_COMMENT.exec(src)
    if (!match) {
      return undefined
    }
    const [full] = match
    const text = full.endsWith("\n") ? full.slice(0, -1) : full
    return { type: HTML_COMMENT_NAME, raw: full, attributes: { raw: text } }
  },
}

export const HtmlComment = Node.create({
  name: HTML_COMMENT_NAME,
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
    return [{ tag: `div[data-type="${HTML_COMMENT_NAME}"]` }]
  },

  renderHTML() {
    return ["div", { "data-type": HTML_COMMENT_NAME }]
  },

  markdownTokenName: HTML_COMMENT_NAME,
  markdownTokenizer: htmlCommentTokenizer,

  parseMarkdown: (token, helpers) => {
    const raw = (token.attributes?.raw ?? "") as string
    return helpers.createNode(HTML_COMMENT_NAME, { raw })
  },

  renderMarkdown: node => (node.attrs?.raw ?? "") as string,
})

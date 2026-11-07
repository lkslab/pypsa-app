/** `:::row ... :::`, a container of ordinary blocks. Also owns the container tokenizer, falling back to `opaqueBlock`. */
import { Node } from "@tiptap/core"
import type { JSONContent, MarkdownToken, MarkdownTokenizer } from "@tiptap/core"
import { findContainer } from "@/lib/directive"
import { opaqueToken } from "./opaque-block"

export const ROW_NAME = "rowContainer"

export const containerDirectiveTokenizer: MarkdownTokenizer = {
  name: "containerDirective",
  level: "block",

  start(src: string) {
    const match = /^:::[A-Za-z]/m.exec(src.slice(1))
    return match ? match.index + 1 : -1
  },

  tokenize(src: string, _tokens, lexer): MarkdownToken | undefined {
    const found = findContainer(src)
    if (!found) {
      return undefined
    }

    // A row has no attrs to hold them, so keep it verbatim rather than drop them.
    if (found.name !== "row" || found.attrsText) return opaqueToken(found.raw)

    const tokens = found.inner.trim() ? lexer.blockTokens(found.inner) : []
    return { type: ROW_NAME, raw: found.raw, tokens }
  },
}

// Markdown can't represent an empty block on its own, a blank line is just inter-block
// spacing. Left alone, `lexer.blockTokens` folds a row's empty textblock column into its
// neighbor (or drops it, if only one column is filled). A zero-width space is real,
// non-blank text that `String.prototype.trim` does not strip, so a placeholder-only
// textblock survives block splitting and gets unwrapped back to a true empty textblock of
// the same type and attrs, unlike `&nbsp;`/U+00A0, which this editor's markdown parser
// already treats as collapsible whitespace.
const EMPTY_COLUMN_PLACEHOLDER = "​"

// Node types whose content is inline text and can be genuinely empty the way a bare
// `<p></p>` is. A table, an atom directive, or a nested row/callout can't be content-empty
// this way, so only these three need the placeholder trick.
const TEXTBLOCK_TYPES = new Set(["paragraph", "heading", "codeBlock"])

function isEmptyTextblock(child: JSONContent): boolean {
  return (
    !!child.type &&
    TEXTBLOCK_TYPES.has(child.type) &&
    (!child.content || child.content.length === 0)
  )
}

function placeholderTextblock(child: JSONContent): JSONContent {
  return isEmptyTextblock(child)
    ? {
        type: child.type,
        attrs: child.attrs,
        content: [{ type: "text", text: EMPTY_COLUMN_PLACEHOLDER }],
      }
    : child
}

function stripPlaceholder(child: JSONContent): JSONContent {
  const onlyChild = child.content?.length === 1 ? child.content[0] : undefined
  if (
    !!child.type &&
    TEXTBLOCK_TYPES.has(child.type) &&
    onlyChild?.type === "text" &&
    onlyChild.text === EMPTY_COLUMN_PLACEHOLDER
  ) {
    return child.attrs ? { type: child.type, attrs: child.attrs } : { type: child.type }
  }
  return child
}

export const RowContainer = Node.create({
  name: ROW_NAME,
  group: "block",
  content: "block+",

  parseHTML() {
    return [{ tag: `div[data-type="${ROW_NAME}"]` }]
  },

  renderHTML() {
    return ["div", { "data-type": ROW_NAME }, 0]
  },

  markdownTokenName: ROW_NAME,
  markdownTokenizer: containerDirectiveTokenizer,

  parseMarkdown: (token, helpers) => {
    const parseBlockChildren = helpers.parseBlockChildren ?? helpers.parseChildren
    const content = parseBlockChildren(token.tokens ?? []).map(stripPlaceholder)
    return helpers.createNode(
      ROW_NAME,
      undefined,
      content.length ? content : [{ type: "paragraph" }],
    )
  },

  renderMarkdown: (node, h) => {
    // Trim only, do not collapse blank-line runs here. A child can be a fenced code block
    // with its own intentional multi-blank-line content that a blind `\n{3,}` replace can't
    // tell apart from stray inter-block spacing. `editorMarkdown`'s document-wide,
    // fence-aware collapse already covers the one case that needs it.
    const children = (node.content ?? []).map(placeholderTextblock)
    const rendered = h.renderChildren(children, "\n\n").trim()
    return `:::row\n\n${rendered}\n\n:::`
  },
})

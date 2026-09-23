/**
 * `:::row ... :::` - a container whose children are ordinary blocks (charts,
 * figures, prose). Also owns the container-directive marked tokenizer, it
 * scans for a matching `:::` close (tracking nesting so a container can hold
 * another container), then decides whether the match becomes `rowContainer`
 * or falls back to `unknownDirective`. The leaf form (`::name{...}`) has its
 * own dispatcher in `unknown-directive.ts`, for the same reason.
 */
import { Node } from "@tiptap/core"
import type { JSONContent, MarkdownToken, MarkdownTokenizer } from "@tiptap/core"
import { UNKNOWN_NAME } from "./unknown-directive"

export const ROW_NAME = "rowContainer"

const CONTAINER_OPEN = /^:::([A-Za-z][\w-]*)(\{[^\n]*\})?[ \t]*\n/
// A nested open is exactly `:::name` (optional attrs), a close is exactly
// `:::` alone - both as the *whole* line. Anything else starting with `:::`
// (stray junk, a four-colon fence) is not a marker at all and is skipped
// while scanning, so it can neither open nor close a level.
const NESTED_OPEN = /^:::([A-Za-z][\w-]*)(?:\{[^\n]*\})?[ \t]*$/
const CONTAINER_CLOSE = /^:::[ \t]*$/
const FENCE_LINE = /^(?:```|~~~)/

type ContainerMatch = { name: string; attrsText?: string; raw: string; inner: string }

/**
 * Find the `:::name ... :::` construct at the start of `src`, tracking
 * nesting depth line by line. Lines inside a fenced code block never count
 * as markers, so a fence that happens to contain literal `:::` text can't
 * close (or open) a container early.
 */
function findContainer(src: string): ContainerMatch | undefined {
  const open = CONTAINER_OPEN.exec(src)
  if (!open) {
    return undefined
  }
  const name = open[1]
  const attrsText = open[2]
  const bodyStart = open[0].length

  let depth = 1
  let inFence = false
  let pos = bodyStart

  while (pos <= src.length) {
    const newlineIndex = src.indexOf("\n", pos)
    const lineEnd = newlineIndex === -1 ? src.length : newlineIndex
    const line = src.slice(pos, lineEnd)

    if (FENCE_LINE.test(line)) {
      inFence = !inFence
    } else if (!inFence) {
      if (CONTAINER_CLOSE.test(line)) {
        depth -= 1
        if (depth === 0) {
          const inner = src.slice(bodyStart, pos).replace(/\n$/, "")
          let end = lineEnd
          if (src[end] === "\n") {
            end += 1
          }
          return { name, attrsText, raw: src.slice(0, end), inner }
        }
      } else if (NESTED_OPEN.test(line)) {
        depth += 1
      }
    }

    if (newlineIndex === -1) {
      break
    }
    pos = newlineIndex + 1
  }
  return undefined
}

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

    // A row never carries attrs (there are no rowContainer attrs to hold
    // them) - fall through to the verbatim unknownDirective instead of
    // silently dropping them.
    if (found.name !== "row" || found.attrsText) {
      return { type: UNKNOWN_NAME, raw: found.raw, attributes: { raw: found.raw.replace(/\n$/, "") } }
    }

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
  return !!child.type && TEXTBLOCK_TYPES.has(child.type) && (!child.content || child.content.length === 0)
}

function placeholderTextblock(child: JSONContent): JSONContent {
  return isEmptyTextblock(child)
    ? { type: child.type, attrs: child.attrs, content: [{ type: "text", text: EMPTY_COLUMN_PLACEHOLDER }] }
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
    return helpers.createNode(ROW_NAME, undefined, content.length ? content : [{ type: "paragraph" }])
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

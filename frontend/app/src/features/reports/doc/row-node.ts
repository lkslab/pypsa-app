/**
 * `:::row ... :::` - a container whose children are ordinary blocks (charts,
 * figures, prose). Also owns the container-directive marked tokenizer: it
 * scans for a matching `:::` close (tracking nesting so a container can hold
 * another container), then decides whether the match becomes `rowContainer`
 * or falls back to `unknownDirective`. The leaf form (`::name{...}`) has its
 * own dispatcher in `unknown-directive.ts`, for the same reason.
 */
import { Node } from "@tiptap/core"
import type { MarkdownToken, MarkdownTokenizer } from "@tiptap/core"
import { UNKNOWN_NAME } from "./unknown-directive"

export const ROW_NAME = "rowContainer"

const CONTAINER_OPEN = /^:::([A-Za-z][\w-]*)(\{[^\n]*\})?[ \t]*\n/
// A nested open is exactly `:::name` (optional attrs), a close is exactly
// `:::` alone - both as the *whole* line. Anything else starting with `:::`
// (stray junk, a four-colon fence) is not a marker at all and is skipped
// while scanning, so it can neither open nor close a level.
const NESTED_OPEN = /^:::([A-Za-z][\w-]*)(?:\{[^\n]*\})?[ \t]*$/
const CONTAINER_CLOSE = /^:::[ \t]*$/
const FENCE_LINE = /^```/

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
    const content = parseBlockChildren(token.tokens ?? [])
    return helpers.createNode(ROW_NAME, undefined, content.length ? content : [{ type: "paragraph" }])
  },

  renderMarkdown: (node, h) => {
    // A child (a table, in particular) may render with its own leading and
    // trailing blank line; joined with the container's own spacing that
    // would otherwise grow by one blank line on every save. Collapsing runs
    // of 3+ newlines to a single blank line keeps the container idempotent.
    const rendered = h.renderChildren(node.content ?? [], "\n\n").trim().replace(/\n{3,}/g, "\n\n")
    return `:::row\n\n${rendered}\n\n:::`
  },
})

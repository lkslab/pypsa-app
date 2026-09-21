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
    // Trim only - do NOT collapse blank-line runs here. A child can be a
    // fenced code block carrying its own intentional multiple-blank-line
    // content, and a blind `\n{3,}` replace here has no way to tell that
    // apart from stray inter-block spacing. `editorMarkdown`'s document-wide
    // collapse already fixes the one case that needs it (a table's own
    // leading/trailing newline growing the gap around it) and does so
    // fence-aware, so nothing is lost by leaving this join alone.
    const rendered = h.renderChildren(node.content ?? [], "\n\n").trim()
    return `:::row\n\n${rendered}\n\n:::`
  },
})

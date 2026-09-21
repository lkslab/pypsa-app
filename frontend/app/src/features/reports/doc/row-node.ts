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

const CONTAINER_OPEN = /^:::([A-Za-z][\w-]*)(?:\{[^\n]*\})?[ \t]*\n/
const CONTAINER_MARKER = /^:::([A-Za-z][\w-]*)?[^\n]*$/gm

type ContainerMatch = { name: string; raw: string; inner: string }

/** Find the `:::name ... :::` construct at the start of `src`, tracking nesting. */
function findContainer(src: string): ContainerMatch | undefined {
  const open = CONTAINER_OPEN.exec(src)
  if (!open) {
    return undefined
  }
  const name = open[1]
  const bodyStart = open[0].length

  CONTAINER_MARKER.lastIndex = bodyStart
  let depth = 1
  let marker: RegExpExecArray | null
  // oxlint-disable-next-line no-cond-assign
  while ((marker = CONTAINER_MARKER.exec(src))) {
    if (marker[1]) {
      depth += 1
      continue
    }
    depth -= 1
    if (depth === 0) {
      const inner = src.slice(bodyStart, marker.index).replace(/\n$/, "")
      let end = marker.index + marker[0].length
      if (src[end] === "\n") {
        end += 1
      }
      return { name, raw: src.slice(0, end), inner }
    }
  }
  return undefined
}

export const containerDirectiveTokenizer: MarkdownTokenizer = {
  name: UNKNOWN_NAME,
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

    if (found.name !== "row") {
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
    const rendered = h.renderChildren(node.content ?? [], "\n\n")
    return `:::row\n\n${rendered}\n\n:::`
  },
})

/**
 * The directive grammar's fallback, any `::name{...}` leaf that isn't `plot`
 * or `figure` round-trips byte-identical through this node, carried as one
 * opaque `raw` string. Also owns the leaf-directive marked tokenizer itself -
 * it decides, per match, whether the token becomes `plotDirective`,
 * `figureDirective`, or this fallback, so there is exactly one tokenizer for
 * the whole `::name{...}` grammar instead of three competing ones. The
 * container form (`:::name ... :::`) has its own dispatcher in `row-node.ts`,
 * for the same reason.
 */
import { Node } from "@tiptap/core"
import type { MarkdownToken, MarkdownTokenizer } from "@tiptap/core"
import { parseAttrs } from "./directive-attrs"
import { FIGURE_NAME } from "./figure-node"
import { PLOT_NAME } from "./plot-node"

export const UNKNOWN_NAME = "unknownDirective"

const LEAF_DIRECTIVE = /^::([A-Za-z][\w-]*)(?:\{([^\n]*)\})?[ \t]*(?:\n|$)/

function leafTypeFor(name: string): string {
  if (name === "plot") return PLOT_NAME
  if (name === "figure") return FIGURE_NAME
  return UNKNOWN_NAME
}

export const leafDirectiveTokenizer: MarkdownTokenizer = {
  name: "leafDirective",
  level: "block",

  start(src: string) {
    const match = /^::[A-Za-z]/m.exec(src.slice(1))
    return match ? match.index + 1 : -1
  },

  tokenize(src: string): MarkdownToken | undefined {
    const match = LEAF_DIRECTIVE.exec(src)
    if (!match) {
      return undefined
    }
    const [full, name, braceContent] = match
    const type = leafTypeFor(name)
    const text = full.endsWith("\n") ? full.slice(0, -1) : full

    if (type === UNKNOWN_NAME) {
      return { type, raw: full, attributes: { raw: text } }
    }
    return { type, raw: full, attributes: parseAttrs(braceContent ?? "") }
  },
}

export const UnknownDirective = Node.create({
  name: UNKNOWN_NAME,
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
    return [{ tag: `div[data-type="${UNKNOWN_NAME}"]` }]
  },

  renderHTML() {
    return ["div", { "data-type": UNKNOWN_NAME }]
  },

  markdownTokenName: UNKNOWN_NAME,
  markdownTokenizer: leafDirectiveTokenizer,

  parseMarkdown: (token, helpers) => {
    const raw = (token.attributes?.raw ?? "") as string
    return helpers.createNode(UNKNOWN_NAME, { raw })
  },

  renderMarkdown: node => (node.attrs?.raw ?? "") as string,
})

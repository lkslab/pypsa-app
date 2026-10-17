/**
 * The directive grammar's fallback, any `::name{...}` leaf that isn't `plot`
 * or `figure` round-trips byte-identical through this node, carried as one
 * opaque `raw` string. Also owns the leaf-directive marked tokenizer itself -
 * it decides, per match, whether the token becomes `plotDirective`,
 * `figureDirective`, or this fallback, so there is exactly one tokenizer for
 * the whole `::name{...}` grammar instead of three competing ones. The
 * container form (`:::name ... :::`) has its own dispatcher in `row-node.ts`,
 * for the same reason. The single-colon `:name{...}` grammar is a separate,
 * inline-level sibling with its own tokenizer, `entity-ref-node.ts`.
 */
import { Node, PasteRule } from "@tiptap/core"
import type { MarkdownToken, MarkdownTokenizer } from "@tiptap/core"
import { parseAttrs } from "@/lib/directive-attrs"
import { CHART_NAME } from "./chart-node"
import { FIGURE_NAME } from "./figure-node"
import { PLOT_NAME } from "./plot-node"

export const UNKNOWN_NAME = "unknownDirective"

const LEAF_DIRECTIVE = /^::([A-Za-z][\w-]*)(?:\{([^\n]*)\})?[ \t]*(?:\n|$)/

// A whole pasted line, exactly `::plot{...}`, `::figure{...}` or `::chart{...}` with nothing
// else in the paragraph, e.g. what a browser puts on the clipboard when a directive line is
// copied as plain text (`.*` rather than `[^}]*`: a chart's JSON attrs hold braces of their
// own). Anything else (a raw `::widget{...}` fallback, a directive alongside other text) is
// left to the default paste path instead of being force-parsed here.
const PASTE_DIRECTIVE = /^::(plot|figure|chart)\{.*\}$/

function leafTypeFor(name: string): string {
  if (name === "plot") return PLOT_NAME
  if (name === "figure") return FIGURE_NAME
  if (name === "chart") return CHART_NAME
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

  // Pasting a copied directive line as plain text skips the markdown content-type path
  // entirely (ProseMirror's default clipboard-text handling just drops it into a
  // paragraph), so this is the one paste-time seam for the whole `::name{...}` grammar,
  // living here for the same reason the tokenizer does. Reparsing the matched text through
  // the editor's own markdown manager reuses the real tokenizer and each node's
  // `parseMarkdown`, rather than re-deriving the plot/figure attribute split here.
  addPasteRules() {
    return [
      new PasteRule({
        find: (text: string) => {
          const match = PASTE_DIRECTIVE.exec(text)
          return match ? [{ index: match.index, text: match[0] }] : null
        },
        handler: ({ state, chain, range, match }) => {
          // `find` only sees the diff-bounded inserted substring, not the whole paragraph,
          // so a directive pasted mid-sentence would otherwise match too and split the
          // surrounding prose around a new block node. Only convert when the match spans
          // the entire containing text block (an empty paragraph, or one whose full text
          // was replaced by the paste) - anything else falls back to plain text.
          const $from = state.doc.resolve(range.from)
          if (range.from !== $from.start() || range.to !== $from.end()) return null

          const parsed = this.editor.markdown?.parse(match[0])
          const node = parsed?.content?.[0]
          if (!node) return null
          chain().deleteRange(range).insertContentAt(range.from, node)
          return undefined
        },
      }),
    ]
  },

  markdownTokenName: UNKNOWN_NAME,
  markdownTokenizer: leafDirectiveTokenizer,

  parseMarkdown: (token, helpers) => {
    const raw = (token.attributes?.raw ?? "") as string
    return helpers.createNode(UNKNOWN_NAME, { raw })
  },

  renderMarkdown: node => (node.attrs?.raw ?? "") as string,
})

/**
 * GitHub-style alert blockquotes (`> [!NOTE]` and the other four kinds) map
 * to `calloutNode` and back. The tokenizer runs before marked's own
 * blockquote rule (custom block extensions always get first look), and
 * yields to it - returns `undefined` - for any blockquote that isn't an
 * alert, so plain `>` quotes stay `blockquote` nodes from StarterKit.
 */
import { Node } from "@tiptap/core"
import type { MarkdownToken, MarkdownTokenizer } from "@tiptap/core"

export const CALLOUT_NAME = "calloutNode"

export const CALLOUT_KINDS = ["note", "tip", "important", "warning", "caution"] as const
export type CalloutKind = (typeof CALLOUT_KINDS)[number]

const MARKER = /^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*$/i

const calloutTokenizer: MarkdownTokenizer = {
  name: CALLOUT_NAME,
  level: "block",

  start(src: string) {
    const match = /^>\s?\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]/im.exec(src.slice(1))
    return match ? match.index + 1 : -1
  },

  tokenize(src: string, _tokens, lexer): MarkdownToken | undefined {
    const lines = src.split("\n")
    const quoteLines: string[] = []
    let index = 0
    while (index < lines.length && lines[index].startsWith(">")) {
      quoteLines.push(lines[index])
      index += 1
    }
    if (quoteLines.length === 0) {
      return undefined
    }

    const stripped = quoteLines.map(line => line.replace(/^>\s?/, ""))
    const marker = MARKER.exec(stripped[0])
    if (!marker) {
      return undefined
    }

    const kind = marker[1].toLowerCase() as CalloutKind
    const body = stripped.slice(1).join("\n")
    const tokens = body.trim() ? lexer.blockTokens(body) : []

    const consumed = quoteLines.length
    let raw = lines.slice(0, consumed).join("\n")
    if (consumed < lines.length) {
      raw += "\n"
    }

    return { type: CALLOUT_NAME, raw, kind, tokens }
  },
}

export const CalloutNode = Node.create({
  name: CALLOUT_NAME,
  group: "block",
  content: "block+",
  defining: true,

  addAttributes() {
    return {
      kind: { default: "note" },
    }
  },

  parseHTML() {
    return [{ tag: `div[data-type="${CALLOUT_NAME}"]` }]
  },

  renderHTML() {
    return ["div", { "data-type": CALLOUT_NAME }, 0]
  },

  markdownTokenName: CALLOUT_NAME,
  markdownTokenizer: calloutTokenizer,

  parseMarkdown: (token, helpers) => {
    const parseBlockChildren = helpers.parseBlockChildren ?? helpers.parseChildren
    const content = parseBlockChildren(token.tokens ?? [])
    return helpers.createNode(
      CALLOUT_NAME,
      { kind: token.kind ?? "note" },
      content.length ? content : [{ type: "paragraph" }],
    )
  },

  renderMarkdown: (node, h) => {
    const kind = (node.attrs?.kind ?? "note") as string
    const children = node.content ?? []
    const blocks = children.map((child, index) => {
      const rendered = h.renderChild ? h.renderChild(child, index) : h.renderChildren([child])
      return rendered
        .split("\n")
        .map(line => (line.trim() === "" ? ">" : `> ${line}`))
        .join("\n")
    })

    let result = `> [!${kind.toUpperCase()}]`
    blocks.forEach((block, index) => {
      result += index === 0 ? `\n${block}` : `\n>\n${block}`
    })
    return result
  },
})

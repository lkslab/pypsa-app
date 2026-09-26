/**
 * The stock code block plus a `fence` attr, so a `~~~` (or four-backtick) fence
 * serializes back as it was written. A block whose language starts with `{python}`
 * is a code cell. marked keeps the whole info string as the language, so trailing
 * text such as `{python} echo=false` rides along untouched.
 */
import { CodeBlock } from "@tiptap/extension-code-block"

export const CELL_LANGUAGE = "{python}"

const DEFAULT_FENCE = "```"

export function isCellLanguage(language: string | null | undefined): boolean {
  return language?.startsWith(CELL_LANGUAGE) ?? false
}

export const ReportCodeBlock = CodeBlock.extend({
  addAttributes() {
    return {
      ...this.parent?.(),
      fence: { default: DEFAULT_FENCE, rendered: false },
    }
  },

  parseMarkdown: (token, helpers) => {
    const raw = token.raw ?? ""
    const fenced = raw.startsWith("```") || raw.startsWith("~~~")
    if (!fenced && token.codeBlockStyle !== "indented") {
      return []
    }
    const fence = fenced ? (/^(`+|~+)/.exec(raw)?.[0] ?? DEFAULT_FENCE) : DEFAULT_FENCE
    return helpers.createNode(
      "codeBlock",
      { language: token.lang || null, fence },
      token.text ? [helpers.createTextNode(token.text)] : [],
    )
  },

  renderMarkdown: (node, h) => {
    const language = node.attrs?.language || ""
    const fence = node.attrs?.fence || DEFAULT_FENCE
    const body = node.content ? h.renderChildren(node.content) : ""
    return [`${fence}${language}`, body, fence].join("\n")
  },
})

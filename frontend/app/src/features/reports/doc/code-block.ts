/**
 * The stock code block plus a `fence` attr, so `~~~` and longer fences serialize back as written.
 */
import { CodeBlock } from "@tiptap/extension-code-block"

const DEFAULT_FENCE = "```"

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

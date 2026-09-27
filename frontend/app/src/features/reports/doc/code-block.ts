/**
 * The stock code block plus a `fence` attr, so `~~~` and longer fences serialize back as written.
 * Only a block whose language starts with `{python}` gets the React code cell view.
 */
import type { Node as PMNode } from "@tiptap/pm/model"
import type { EditorView, NodeView } from "@tiptap/pm/view"
import { CodeBlock } from "@tiptap/extension-code-block"
import { ReactNodeViewRenderer } from "@tiptap/react"
import { CodeCellNodeView } from "../CodeCellNodeView"

export const CELL_LANGUAGE = "{python}"

const DEFAULT_FENCE = "```"

export function isCellLanguage(language: string | null | undefined): boolean {
  return language?.startsWith(CELL_LANGUAGE) ?? false
}

function isCell(node: PMNode): boolean {
  return isCellLanguage(node.attrs.language as string | null)
}

/** Whether `pos` (a node view's own `getPos()`) sits at a direct child of
 *  `doc` -- the same "top-level only" rule `collectCellCodes` and the
 *  ordinal walk in `CodeCellNodeView` apply, kept here too so a `{python}`
 *  fence nested in a blockquote or list never gets cell chrome: this editor
 *  serializes a nested fence prefixed or indented, and the backend's
 *  `extract_cells` only accepts a `{python}` fence opener flush at column 0,
 *  so a nested fence isn't a cell to it and must not look like one here. */
function isTopLevel(view: EditorView, pos: number): boolean {
  return view.state.doc.resolve(pos).depth === 0
}

export const ReportCodeBlock = CodeBlock.extend({
  addAttributes() {
    return {
      ...this.parent?.(),
      fence: { default: DEFAULT_FENCE, rendered: false },
    }
  },

  addNodeView() {
    const renderCell = ReactNodeViewRenderer(CodeCellNodeView, {
      contentDOMElementTag: "span",
      update: ({ oldNode, newNode, updateProps }) => {
        if (isCell(oldNode) !== isCell(newNode)) return false
        updateProps()
        return true
      },
    })
    // A null spec makes ProseMirror render the node through its own `toDOM`.
    return (props) => {
      const pos = props.getPos()
      const cell = isCell(props.node) && pos !== undefined && isTopLevel(props.view, pos)
      return cell ? renderCell(props) : (null as unknown as NodeView)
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

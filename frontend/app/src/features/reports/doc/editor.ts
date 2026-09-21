/**
 * The markdown round trip seam: `newReportEditor` parses a markdown string
 * into an editor, `editorMarkdown` serializes it back out. Every later task
 * (persistence, node views, toolbar commands) reads or writes through these
 * two functions rather than touching the editor's JSON directly.
 */
import { Editor } from "@tiptap/core"
import { reportExtensions } from "./extensions"

export function newReportEditor(opts: {
  content: string
  editable: boolean
  onUpdate?: (editor: Editor) => void
  placeholder?: string
}): Editor {
  const { content, editable, onUpdate, placeholder } = opts
  return new Editor({
    extensions: reportExtensions({ placeholder }),
    content,
    contentType: "markdown",
    editable,
    onUpdate: ({ editor }) => onUpdate?.(editor),
  })
}

export function editorMarkdown(editor: Editor): string {
  // The table serializer (from @tiptap/extension-table) pads a leading and
  // trailing newline onto its own output; nothing in a report document wants
  // stray blank lines at the very start or end of the file.
  return editor.getMarkdown().trim()
}

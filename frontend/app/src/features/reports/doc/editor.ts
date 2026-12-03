/**
 * The markdown round trip seam, `newReportEditor` parses a markdown string
 * into an editor, `editorMarkdown` serializes it back out. Every later task
 * (persistence, node views, toolbar commands) reads or writes through these
 * two functions rather than touching the editor's JSON directly.
 */
import { Editor } from "@tiptap/core"
import type { AtPickerOptions } from "../at-items"
import { reportExtensions } from "./extensions"

export function newReportEditor(opts: {
  content: string
  editable: boolean
  onUpdate?: (editor: Editor) => void
  placeholder?: string
  /** Opts into the `/` block menu, see `reportExtensions` for why it's off by default. */
  slashMenu?: boolean
  /** Opts into the `@` reference picker, see `reportExtensions` for why it's off by default. */
  atPicker?: AtPickerOptions
  /** The project charts render against; without it a chart node shows no canvas. */
  projectId?: string
  /** The report's title, the origin line of a figure added to the map from it. */
  getReportName?: () => string | undefined
  /** The report's slug, for "Adjust in chat". */
  getReportSlug?: () => string | undefined
}): Editor {
  const {
    content,
    editable,
    onUpdate,
    placeholder,
    slashMenu,
    atPicker,
    projectId,
    getReportName,
    getReportSlug,
  } = opts
  return new Editor({
    extensions: reportExtensions({
      placeholder,
      slashMenu,
      atPicker,
      projectId,
      getReportName,
      getReportSlug,
    }),
    content,
    contentType: "markdown",
    editable,
    onUpdate: ({ editor }) => onUpdate?.(editor),
  })
}

// Matches a fenced code block (``` or ~~~, closed by the same run) so the blank-line collapse below
// skips it, since collapsing blank-line runs inside a fence would corrupt its content.
// This runs on the final markdown string, not the AST, so a blank-line run of 3+ inside an
// unrecognized directive's raw body still gets collapsed, a narrow crack in that node's
// byte-identical contract.
const FENCE_BLOCK = /^(`{3,}|~{3,})[^\n]*\n[\s\S]*?\n\1[ \t]*$/gm

function collapseBlankLines(text: string): string {
  let out = ""
  let last = 0
  for (const match of text.matchAll(FENCE_BLOCK)) {
    out += text.slice(last, match.index).replace(/\n{3,}/g, "\n\n")
    out += match[0]
    last = match.index + match[0].length
  }
  out += text.slice(last).replace(/\n{3,}/g, "\n\n")
  return out
}

export function editorMarkdown(editor: Editor): string {
  // The table serializer pads a leading and trailing newline onto every table, growing the
  // gap around it by one blank line per save. Collapsing runs of 3+ newlines outside fenced
  // code keeps a save idempotent, and trim drops the stray blank line the serializer leaves
  // at the document's own start/end.
  return collapseBlankLines(editor.getMarkdown()).trim()
}

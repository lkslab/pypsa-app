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
  /** Opts into the `/` block menu — see `reportExtensions` for why this
   *  isn't on by default. */
  slashMenu?: boolean
}): Editor {
  const { content, editable, onUpdate, placeholder, slashMenu } = opts
  return new Editor({
    extensions: reportExtensions({ placeholder, slashMenu }),
    content,
    contentType: "markdown",
    editable,
    onUpdate: ({ editor }) => onUpdate?.(editor),
  })
}

// Matches a fenced code block (always ``` for our own renderer, never ~~~)
// so it can be skipped by the blank-line collapse below - a code block can
// legitimately contain several blank lines in a row, and blindly collapsing
// runs of newlines there would corrupt its content.
//
// Known limit: this operates on the final markdown string, not the AST, so
// it can't tell "stray inter-block spacing" apart from "blank lines that are
// meaningful content inside an unknownDirective's raw, verbatim-preserved
// body" the way the fence check above can. A blank-line run of 3+ inside an
// unrecognized `::name{...}`/`:::name ... :::` construct's own body gets
// collapsed same as anywhere else, which is a real (if narrow) crack in that
// node's byte-identical contract - fenced regions are the one case protected
// here because they're both common and easy to delimit.
const FENCE_BLOCK = /^```[^\n]*\n[\s\S]*?\n```[ \t]*$/gm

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
  // The table serializer (from @tiptap/extension-table) pads a leading and
  // trailing newline onto its own output, which - joined with a sibling
  // block's own blank-line separator - grows the gap around a table by a
  // blank line on every save. Collapsing runs of 3+ newlines outside fenced
  // code keeps the whole document at a fixed point after one save; trimming
  // drops the stray blank line the table serializer leaves at the document's
  // own start/end.
  return collapseBlankLines(editor.getMarkdown()).trim()
}

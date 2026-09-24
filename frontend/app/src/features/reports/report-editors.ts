/**
 * A module-level registry of live report editors, one entry per open report
 * tab, so chat (mounted well outside any editor's own React tree) can find
 * "the report the user is looking at" and insert a chart into it.
 * `use-report-doc.ts` registers an editor the moment it creates one and
 * unregisters it on destroy (a closed tab, or a switch to a different
 * report, both unmount the same way — see `EditorGroup`'s `key={entry.key}`).
 */
import { useSyncExternalStore } from "react"
import { toast } from "sonner"
import type { Editor } from "@tiptap/core"
import { useFocusedReportId } from "@/stores/tabs"

interface RegistryEntry {
  editor: Editor
  /** Flips true on the editor's first `focus` event and never resets, so
   *  `insert` keeps targeting the last selection even after the editor blurs. */
  focused: boolean
}

const registry = new Map<string, RegistryEntry>()
const listeners = new Set<() => void>()

function notify(): void {
  for (const listener of listeners) listener()
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

/** Register a report's live editor. Returns the unregister function. */
export function registerReportEditor(reportId: string, editor: Editor): () => void {
  const entry: RegistryEntry = { editor, focused: false }
  const onFocus = () => {
    if (entry.focused) return
    entry.focused = true
    notify()
  }
  editor.on("focus", onFocus)
  registry.set(reportId, entry)
  notify()
  return () => {
    editor.off("focus", onFocus)
    if (registry.get(reportId) === entry) registry.delete(reportId)
    notify()
  }
}

/** Parses `directive` through the editor's own markdown pipeline (the same
 *  parse `newReportEditor`/`setContent` use on load, so the inserted node is
 *  identical to a pasted or loaded one) and inserts it as a block at the last
 *  selection once focused, otherwise appended at the end. */
function insertDirective(entry: RegistryEntry, directive: string): void {
  const { editor, focused } = entry
  const { selection, doc } = editor.state
  const position = focused ? { from: selection.from, to: selection.to } : doc.content.size
  editor.chain().insertContentAt(position, directive, { contentType: "markdown" }).run()
  toast.success("Added to report")
}

/**
 * The focused report's insert target, when its editor is registered and
 * editable. Null otherwise, so a caller can hide its own UI entirely.
 * `isEditable` is read straight off the live editor rather than cached
 * anywhere, so a later `setEditable` (which does not itself notify this
 * registry) still shows up correctly the next time this re-renders.
 */
export function useInsertTarget(): { reportId: string; insert: (directive: string) => void } | null {
  const reportId = useFocusedReportId()
  const entry = useSyncExternalStore(subscribe, () => (reportId ? registry.get(reportId) : undefined))
  if (!reportId || !entry || !entry.editor.isEditable) return null
  return { reportId, insert: (directive: string) => insertDirective(entry, directive) }
}

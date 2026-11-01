/**
 * A module-level registry of live report editors, one entry per open report
 * tab, so chat (mounted well outside any editor's own React tree) can find
 * "the report the user is looking at" and insert a chart into it. Keyed by
 * (group, report) rather than report alone, the same report can sit open in
 * both split groups at once, each with its own editor instance. `use-report-doc.ts`
 * registers an editor the moment it creates one and unregisters it on destroy
 * (a closed tab, or a switch to a different report, both unmount the same way,
 * see `EditorGroup`'s `key={entry.key}`).
 */
import { useSyncExternalStore } from "react"
import { toast } from "sonner"
import type { Editor } from "@tiptap/core"
import { focusedGroupIdOf, useFocusedDescriptor, useTabStore } from "@/workspace"

interface RegistryEntry {
  editor: Editor
  /** Flips true on the editor's first `focus` event and never resets, so
   *  `insert` keeps targeting the last selection even after the editor blurs. */
  focused: boolean
}

const registry = new Map<string, RegistryEntry>()
const listeners = new Set<() => void>()
// Bumped on every registration change, focus flip, and editability change, so
// `useSyncExternalStore`'s snapshot (a plain number) always differs after one
// of those, forcing a re-render. The registry's own entries are mutated in
// place, so returning one of them as the snapshot would never look "changed".
let version = 0

function notify(): void {
  version += 1
  for (const listener of listeners) listener()
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

function getVersion(): number {
  return version
}

const registryKey = (groupId: string, reportId: string): string => `${groupId}:${reportId}`

/** Register a report's live editor for one editor group. Returns the unregister function. */
export function registerReportEditor(reportId: string, groupId: string, editor: Editor): () => void {
  const key = registryKey(groupId, reportId)
  const entry: RegistryEntry = { editor, focused: false }
  const onFocus = () => {
    if (entry.focused) return
    entry.focused = true
    notify()
  }
  editor.on("focus", onFocus)
  registry.set(key, entry)
  notify()
  return () => {
    editor.off("focus", onFocus)
    if (registry.get(key) === entry) registry.delete(key)
    notify()
  }
}

/** Bump the registry so every mounted `useInsertTarget` re-reads live editor
 *  state. The registry only listens for `focus`, so no `setEditable` call
 *  reaches it, `use-report-doc.ts` calls this after flipping editability. */
export function touchReportEditors(): void {
  notify()
}

/** Parses `directive` through the editor's own markdown pipeline (the same
 *  parse `newReportEditor`/`setContent` use on load, so the inserted node is
 *  identical to a pasted or loaded one) and inserts it as a block at the last
 *  cursor position once focused, otherwise appended at the end. Always a
 *  collapsed position (`selection.to`, not the `[from, to]` range), so an
 *  existing selection - text or a selected node like a plot - is never
 *  replaced. */
function insertDirective(entry: RegistryEntry, directive: string): void {
  const { editor, focused } = entry
  const { selection, doc } = editor.state
  const position = focused ? selection.to : doc.content.size
  editor.chain().insertContentAt(position, directive, { contentType: "markdown" }).run()
  toast.success("Added to report")
}

/**
 * The focused report's insert target, when its editor is registered and
 * editable. Null otherwise, so a caller can hide its own UI entirely.
 * Resolved through the focused group's id, so a report open in both split
 * groups always targets the one actually on screen. `isEditable` is read
 * straight off the live editor rather than cached, so a later `setEditable`
 * shows up correctly the next time this re-renders.
 */
export function useInsertTarget(): { reportId: string; insert: (directive: string) => void } | null {
  const focused = useFocusedDescriptor()
  const reportId = focused?.kind === "report" ? focused.reportId : undefined
  const focusedGroupId = useTabStore(focusedGroupIdOf)
  useSyncExternalStore(subscribe, getVersion)
  if (!reportId) return null
  const entry = registry.get(registryKey(focusedGroupId, reportId))
  if (!entry || !entry.editor.isEditable) return null
  return { reportId, insert: (directive: string) => insertDirective(entry, directive) }
}

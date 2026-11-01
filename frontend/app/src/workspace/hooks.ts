import { createContext, useCallback, useContext } from "react"
import { useStoredDefaults } from "@/lib/use-stored-defaults"
import type { FieldPatch } from "./codec"
import { fieldOf, kindOf, type DescriptorOf, type FieldName, type TabDescriptor, type TabKindId } from "./kinds"
import { activeEntry, focusedGroup, useTabStore } from "./store"
import type { ScratchPatch, TabEntry } from "./types"

/**
 * The tab a piece of editor content belongs to. Content components read their
 * per-tab state through this, never the active tab, which in a split view
 * may be another group's.
 */
export interface TabContextValue {
  groupId: string
  entry: TabEntry
  /** Whether this tab's group is the focused one (owns the URL, dock tools follow it). */
  isFocused: boolean
  /** Patch this tab's URL-carried fields, store-backed through TabProvider. */
  setFields: (patch: FieldPatch) => void
  /** Merge a patch (an object, or an updater of the current slot) into one scratch slot of this tab. */
  setScratch: (section: string, patch: ScratchPatch) => void
}

export const TabContext = createContext<TabContextValue | null>(null)

export function useTabEntry(): TabContextValue {
  const ctx = useContext(TabContext)
  if (!ctx) throw new Error("useTabEntry must be used inside an editor group's content")
  return ctx
}

/** This tab's descriptor, narrowed to `kind`. Throws when the tab is of another kind. */
export function useDescriptor<K extends TabKindId>(kind: K): DescriptorOf<K> {
  const { desc } = useTabEntry().entry
  if (desc.kind !== kind) throw new Error(`Expected a ${kind} tab, got ${desc.kind}`)
  return desc as DescriptorOf<K>
}

/** The project whose workspace is on screen, undefined outside one. */
export function useProjectId(): string | undefined {
  return useTabStore((s) => s.activeProjectId ?? undefined)
}

/** The focused group's active tab descriptor, or undefined when nothing is open. */
export function useFocusedDescriptor(): TabDescriptor | undefined {
  return useTabStore((s) => activeEntry(focusedGroup(s))?.desc)
}

/** Patch the focused tab's fields, a non-hook for workspace panels and commands. */
export function setFocusedFields(patch: FieldPatch) {
  const s = useTabStore.getState()
  const g = focusedGroup(s)
  if (g.activeKey) s.setFields(g.id, g.activeKey, patch)
}

/**
 * Patch the fields of the tab that owns this subtree, falling back to the
 * focused tab outside one. This is how workspace panels act on whatever the
 * editor is showing.
 */
export function useSetFields(): (patch: FieldPatch) => void {
  return useContext(TabContext)?.setFields ?? setFocusedFields
}

/** One URL-carried field of this tab: the stored value or the kind's default, and its setter. */
export function useTabField(name: FieldName): readonly [string, (v: string) => void] {
  const { entry, setFields } = useTabEntry()
  const def = fieldOf(kindOf(entry.desc), name)
  if (!def) throw new Error(`A ${entry.desc.kind} tab declares no field "${name}"`)
  const value = entry.state.fields[name] ?? def.default
  const set = useCallback((v: string) => setFields({ [name]: v }), [setFields, name])
  return [value, set]
}

/** A section's own non-addressable state, kept in the slot named after the section. */
export function useScratch<T extends Record<string, unknown>>(
  section: string,
  initial: T,
): readonly [T, (patch: ScratchPatch<T>) => void] {
  const { entry, setScratch } = useTabEntry()
  const value = useStoredDefaults(entry.state.scratch[section] as Partial<T> | undefined, initial)
  const patch = useCallback((next: ScratchPatch<T>) => setScratch(section, next as ScratchPatch), [setScratch, section])
  return [value, patch]
}

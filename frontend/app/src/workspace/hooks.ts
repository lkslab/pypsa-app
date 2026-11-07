import { createContext, useCallback, useContext, useMemo } from "react"
import { useStoredDefaults } from "@/lib/use-stored-defaults"
import type { FieldPatch } from "./codec"
import {
  fieldOf,
  kindOf,
  type DescriptorOf,
  type FieldName,
  type FieldValue,
  type ScratchOf,
  type ScratchSection,
  type TabDescriptor,
  type TabKindId,
} from "./kinds"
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
  setScratch: (section: ScratchSection, patch: ScratchPatch) => void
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
export function useTabField<N extends FieldName>(
  name: N,
): readonly [FieldValue<N>, (v: FieldValue<N>) => void] {
  const { entry, setFields } = useTabEntry()
  const def = fieldOf(kindOf(entry.desc), name)
  if (!def) throw new Error(`A ${entry.desc.kind} tab declares no field "${name}"`)
  const raw = entry.state.fields[name]
  // Memoized so a list or camera field keeps one identity per stored string.
  const value = useMemo(
    () => ((raw === undefined ? null : def.codec.parse(raw)) ?? def.default) as FieldValue<N>,
    [raw, def],
  )
  const set = useCallback(
    (v: FieldValue<N>) => setFields({ [name]: def.codec.format(v) }),
    [setFields, name, def],
  )
  return [value, set]
}

/** A section's own non-addressable state, typed and initialised from the tab kind's table. */
export function useScratch<S extends ScratchSection>(
  section: S,
): readonly [ScratchOf<S>, (patch: ScratchPatch<ScratchOf<S>>) => void] {
  const { entry, setScratch } = useTabEntry()
  const def = kindOf(entry.desc).sections.find((s) => s.id === section)
  if (!def?.scratch)
    throw new Error(`A ${entry.desc.kind} tab declares no scratch for section "${section}"`)
  const stored = entry.state.scratch[section] as Partial<Record<string, unknown>> | undefined
  const value = useStoredDefaults(
    stored,
    def.scratch.initial as Record<string, unknown>,
  ) as ScratchOf<S>
  const patch = useCallback(
    (next: ScratchPatch<ScratchOf<S>>) => setScratch(section, next as ScratchPatch),
    [setScratch, section],
  )
  return [value, patch]
}

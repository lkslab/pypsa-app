import { createContext, useCallback, useContext } from "react"
import { useStoredDefaults } from "@/lib/use-stored-defaults"
import { setFocusedTabState, type AddressableField, type TabEntry } from "./tabs"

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
  /** Patch this tab's state, store-backed through TabProvider. */
  setState: (patch: Record<string, unknown>) => void
}

/** Provided by `TabProvider` in `./tab-providers`. */
export const TabContext = createContext<TabContextValue | null>(null)

export function useTabEntry(): TabContextValue {
  const ctx = useContext(TabContext)
  if (!ctx) throw new Error("useTabEntry must be used inside an editor group's content")
  return ctx
}

/**
 * Patch the tab that owns this subtree, falling back to the focused tab outside
 * one. This is how workspace panels act on whatever the editor is showing.
 */
export function useSetTabState(): (patch: Record<string, unknown>) => void {
  return useContext(TabContext)?.setState ?? patchFocusedTab
}

const patchFocusedTab = (patch: Record<string, unknown>) =>
  setFocusedTabState(patch as Partial<Record<AddressableField, string | null>>)

/**
 * Non-addressable per-tab state, kept in one named slot (e.g. `tables:Bus`).
 * Addressable state (selection, mode, …) uses useTabField instead.
 */
export function useTabState<T extends Record<string, unknown>>(slot: string, initial: T) {
  const { entry, setState } = useTabEntry()
  const stored = entry.state[slot] as Partial<T> | undefined
  const value = useStoredDefaults(stored, initial)
  const patch = useCallback(
    (next: Partial<T>) => setState({ [slot]: { ...stored, ...next } }),
    [setState, slot, stored],
  )
  return [value, patch] as const
}

/** One addressable string field of this tab (component, row, mode). */
export function useTabField(field: AddressableField, fallback: string) {
  const { entry, setState } = useTabEntry()
  const raw = entry.state[field]
  const value = typeof raw === "string" && raw ? raw : fallback
  const set = useCallback((v: string) => setState({ [field]: v }), [setState, field])
  return [value, set] as const
}

/**
 * A section's own non-addressable state, kept in the slot `section:${section}`
 * so two sections never collide on the same keys. A thin useTabState wrapper,
 * for the sections a TabKindDescriptor renders.
 */
export function useSectionState<T extends Record<string, unknown>>(section: string, initial: T) {
  return useTabState(`section:${section}`, initial)
}

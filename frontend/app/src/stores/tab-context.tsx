import { createContext, useCallback, useContext, useMemo, type ReactNode } from "react"
import { useStoredDefaults } from "@/lib/use-stored-defaults"
import { useTabStore, type AddressableField, type TabEntry } from "./tabs"

/**
 * The tab a piece of editor content belongs to. Content components read their
 * per-tab state through this — never "the active tab", which in a split view
 * may be another group's.
 */
export interface TabContextValue {
  groupId: string
  entry: TabEntry
  /** Whether this tab's group is the focused one (owns the URL, dock tools follow it). */
  isFocused: boolean
}

const TabContext = createContext<TabContextValue | null>(null)

export function TabProvider({
  groupId,
  entry,
  isFocused,
  children,
}: TabContextValue & { children: ReactNode }) {
  const value = useMemo(() => ({ groupId, entry, isFocused }), [groupId, entry, isFocused])
  return <TabContext.Provider value={value}>{children}</TabContext.Provider>
}

export function useTabEntry(): TabContextValue {
  const ctx = useContext(TabContext)
  if (!ctx) throw new Error("useTabEntry must be used inside an editor group's content")
  return ctx
}

/**
 * Non-addressable per-tab state, kept in one named slot (e.g. "tables:Bus").
 * Addressable state (view, selection, …) uses useTabField instead.
 */
export function useTabState<T extends Record<string, unknown>>(slot: string, initial: T) {
  const { groupId, entry } = useTabEntry()
  const stored = entry.state[slot] as Partial<T> | undefined
  const value = useStoredDefaults(stored, initial)
  const key = entry.key
  const patch = useCallback(
    (next: Partial<T>) => {
      useTabStore.getState().setTabState(groupId, key, { [slot]: { ...stored, ...next } })
    },
    [groupId, key, slot, stored],
  )
  return [value, patch] as const
}

/** One addressable string field of this tab (view, subTab, resource). */
export function useTabField(field: AddressableField, fallback: string) {
  const { groupId, entry } = useTabEntry()
  const raw = entry.state[field]
  const value = typeof raw === "string" && raw ? raw : fallback
  const key = entry.key
  const set = useCallback(
    (v: string) => useTabStore.getState().setTabState(groupId, key, { [field]: v }),
    [groupId, key, field],
  )
  return [value, set] as const
}

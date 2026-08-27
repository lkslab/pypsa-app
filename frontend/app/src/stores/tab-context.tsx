import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react"
import { useSearchParams } from "react-router"
import { useStoredDefaults } from "@/lib/use-stored-defaults"
import { setFocusedTabState, tabKey, useTabStore, type AddressableField, type TabDescriptor, type TabEntry } from "./tabs"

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
  /** Patch this tab's state. Store-backed in the workspace, URL-backed standalone. */
  setState: (patch: Record<string, unknown>) => void
}

const TabContext = createContext<TabContextValue | null>(null)

export function TabProvider({
  groupId,
  entry,
  isFocused,
  children,
}: Omit<TabContextValue, "setState"> & { children: ReactNode }) {
  const key = entry.key
  const setState = useCallback(
    (patch: Record<string, unknown>) => useTabStore.getState().setTabState(groupId, key, patch),
    [groupId, key],
  )
  const value = useMemo(
    () => ({ groupId, entry, isFocused, setState }),
    [groupId, entry, isFocused, setState],
  )
  return <TabContext.Provider value={value}>{children}</TabContext.Provider>
}

/** The addressable fields a standalone page carries in its query string. */
const ADDRESSABLE: AddressableField[] = ["view", "component", "row", "mode"]

const isAddressable = (k: string): k is AddressableField => (ADDRESSABLE as string[]).includes(k)

/** The view a value resolves to once the page has applied its fallback. */
const effectiveView = (v: unknown): string => (typeof v === "string" && v ? v : "map")

/**
 * The same tab interface for a page with no tabs. Addressable state lives in the
 * URL search params, the rest in local state, so content written for the
 * workspace works unchanged outside a project.
 */
export function StandaloneTabProvider({ desc, children }: { desc: TabDescriptor; children: ReactNode }) {
  const [params, setParams] = useSearchParams()
  const [local, setLocal] = useState<Record<string, unknown>>({})

  const state = useMemo(() => {
    const addressable: Record<string, unknown> = {}
    for (const field of ADDRESSABLE) {
      const v = params.get(field)
      if (v) addressable[field] = v
    }
    return { ...local, ...addressable }
  }, [local, params])

  const setState = useCallback(
    (patch: Record<string, unknown>) => {
      const rest = Object.fromEntries(Object.entries(patch).filter(([k]) => !isAddressable(k)))
      if (Object.keys(rest).length > 0) setLocal((s) => ({ ...s, ...rest }))
      if (!Object.keys(patch).some(isAddressable)) return
      // Landing on another view is a history entry like switching page, every
      // other change refines the current one. A patch that names the view it is
      // already on (an outline click within the tables) refines it too, which is
      // the comparison UrlSync makes for the workspace.
      const viewChanged = "view" in patch && effectiveView(patch.view) !== (params.get("view") || "map")
      setParams(
        (prev) => {
          const next = new URLSearchParams(prev)
          for (const field of ADDRESSABLE) {
            if (!(field in patch)) continue
            const v = patch[field]
            if (typeof v === "string" && v) next.set(field, v)
            else next.delete(field)
          }
          return next
        },
        { replace: !viewChanged },
      )
    },
    [params, setParams],
  )

  const key = tabKey(desc)
  const value = useMemo(
    () => ({ groupId: "standalone", entry: { key, desc, state }, isFocused: true, setState }),
    [key, desc, state, setState],
  )
  return <TabContext.Provider value={value}>{children}</TabContext.Provider>
}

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
 * Non-addressable per-tab state, kept in one named slot (e.g. "tables:Bus").
 * Addressable state (view, selection, …) uses useTabField instead.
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

/** One addressable string field of this tab (view, subTab, resource). */
export function useTabField(field: AddressableField, fallback: string) {
  const { entry, setState } = useTabEntry()
  const raw = entry.state[field]
  const value = typeof raw === "string" && raw ? raw : fallback
  const set = useCallback((v: string) => setState({ [field]: v }), [setState, field])
  return [value, set] as const
}

import { useCallback, useMemo, useState, type ReactNode } from "react"
import { useSearchParams } from "react-router"
import { ADDRESSABLE, isAddressable, TabContext, type TabContextValue } from "./tab-context"
import { tabKey, useTabStore, type TabDescriptor } from "./tabs"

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
      // Every addressable change on a standalone page refines the current one
      // (selection, outline click), so it always replaces rather than pushes.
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
        { replace: true },
      )
    },
    [setParams],
  )

  const key = tabKey(desc)
  const value = useMemo(
    () => ({ groupId: "standalone", entry: { key, desc, state }, isFocused: true, setState }),
    [key, desc, state, setState],
  )
  return <TabContext.Provider value={value}>{children}</TabContext.Provider>
}

import { useCallback, useMemo, type ReactNode } from "react"
import { TabContext, type TabContextValue } from "./tab-context"
import { useTabStore } from "./tabs"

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

import { useCallback, useMemo, type ReactNode } from "react"
import type { FieldPatch } from "./codec"
import { TabContext, type TabContextValue } from "./hooks"
import type { ScratchSection } from "./kinds"
import type { ScratchPatch } from "./types"
import { useTabStore } from "./store"

export function TabProvider({
  groupId,
  entry,
  isFocused,
  children,
}: Pick<TabContextValue, "groupId" | "entry" | "isFocused"> & { children: ReactNode }) {
  const key = entry.key
  const setFields = useCallback(
    (patch: FieldPatch) => useTabStore.getState().setFields(groupId, key, patch),
    [groupId, key],
  )
  const setScratch = useCallback(
    (section: ScratchSection, patch: ScratchPatch) =>
      useTabStore.getState().setScratch(groupId, key, section, patch),
    [groupId, key],
  )
  const value = useMemo(
    () => ({ groupId, entry, isFocused, setFields, setScratch }),
    [groupId, entry, isFocused, setFields, setScratch],
  )
  return <TabContext.Provider value={value}>{children}</TabContext.Provider>
}

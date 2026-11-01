/**
 * What the network editor has selected. Selection is per network tab and lives in
 * the tab store's component/row slots. This module is the reader and the writer.
 */
import { useCallback } from "react"
import { useTabEntry, type TabState } from "@/workspace"

export interface RowSelection {
  component: string
  id: string
}

const toRowSelection = ({ component, row }: TabState["fields"]): RowSelection | null =>
  component && row ? { component, id: row } : null

/**
 * Selection lives in the tab's component/row slots. Both hooks address the tab
 * that renders them, which in a split view is not necessarily the focused one.
 */
export function useRowSelection(): RowSelection | null {
  return toRowSelection(useTabEntry().entry.state.fields)
}

/** Select a row (or just a component) on this tab. Selection drives the map and table highlight. */
export function useSelectRow() {
  const { setFields } = useTabEntry()
  return useCallback(
    (component: string, row: string | null) => setFields({ component, row }),
    [setFields],
  )
}

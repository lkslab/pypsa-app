/**
 * What the network editor has selected. Selection is per network tab and lives in
 * the tab store's component/row slots. This module is the reader and the writer.
 */
import { useCallback } from "react"
import { useTabEntry } from "./tab-context"

export interface Selection {
  component: string
  id: string
}

const toSelection = (state: Record<string, unknown> | undefined): Selection | null => {
  const component = state?.component
  const row = state?.row
  return typeof component === "string" && component && typeof row === "string" && row
    ? { component, id: row }
    : null
}

/**
 * Selection lives in the tab's component/row slots. Both hooks address the tab
 * that renders them, which in a split view is not necessarily the focused one.
 */
export function useSelection(): Selection | null {
  return toSelection(useTabEntry().entry.state)
}

/** Select a row (or just a component) on this tab. Selection drives the map and table highlight. */
export function useSelect() {
  const { setState } = useTabEntry()
  return useCallback(
    (component: string, row: string | null) => setState({ component, row }),
    [setState],
  )
}

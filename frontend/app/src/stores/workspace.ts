/**
 * What the network editor has selected. Selection itself is per network tab and
 * lives in the tab store's component/row slots; these are the readers and the
 * writer. Dock chrome moved to stores/tool-chrome.ts — it was unrelated state
 * sharing this module only by name.
 */
import { useCallback } from "react"
import { showWorkspacePanel } from "@/features/workspace/panels"
import { useTabEntry } from "./tab-context"
import { setFocusedTabState, useFocusedTab, useTabStore } from "./tabs"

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
 * Selection lives in the tab's component/row slots. These two are for editor
 * content: they address the tab that renders them, which in a split view is not
 * necessarily the focused one. Dock tools use the Focused variants below.
 */
export function useSelection(): Selection | null {
  return toSelection(useTabEntry().entry.state)
}

/** Select a row (or just a component) on this tab, revealing the inspector like VS Code's peek. */
export function useSelect() {
  const { groupId, entry } = useTabEntry()
  const key = entry.key
  return useCallback(
    (component: string, row: string | null) => {
      useTabStore.getState().setTabState(groupId, key, { component, row })
      if (row) showWorkspacePanel("inspector")
    },
    [groupId, key],
  )
}

/** The focused tab's selection — what the inspector and outline follow. */
export function useFocusedSelection(): Selection | null {
  return toSelection(useFocusedTab()?.state)
}

/** Clear the focused tab's selection — the inspector's close button. */
export function clearFocusedSelection() {
  setFocusedTabState({ component: null, row: null })
}

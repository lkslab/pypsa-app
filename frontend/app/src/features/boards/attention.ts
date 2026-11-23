import type { ChartRefPart } from "@/lib/api/types"
import { markUnseen, tabKey, useTabStore } from "@/workspace"
import { scopeTab } from "./scope"

/**
 * Open the scope's tab in the background and flag its board section directly, since a
 * watcher would only baseline a tab opened just now.
 */
export function revealChartRef(part: ChartRefPart): void {
  const { desc, section } = scopeTab(part.scope_kind, part.project_id, part.scope_id)
  useTabStore.getState().openInBackground(desc, { section })
  markUnseen(tabKey(desc), section)
}

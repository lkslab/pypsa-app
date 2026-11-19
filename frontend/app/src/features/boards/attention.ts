import type { ChartRefPart } from "@/lib/api/types"
import { markUnseen, tabKey, useTabStore } from "@/workspace"

const RESULTS = "results"

/**
 * Open the network's tab in the background and flag its Results section directly, since a
 * watcher would only baseline a tab opened just now.
 */
export function revealChartRef(part: ChartRefPart): void {
  const desc = { kind: "network", projectId: part.project_id, path: part.scope_id } as const
  useTabStore.getState().openInBackground(desc, { section: RESULTS })
  markUnseen(tabKey(desc), RESULTS)
}

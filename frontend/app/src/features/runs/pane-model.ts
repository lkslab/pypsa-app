/**
 * What the dockable runs pane shows: a pure function from a project's runs
 * plus the viewer's own opened/dismissed choices (workspace-layout's
 * `PaneRuns`) to the ordered list of tab ids. No component or store code
 * here, so the ordering rules are unit-testable on their own.
 */
import { isTerminalRun } from "@/lib/api/queries"
import type { RunSummary } from "@/lib/api/client"
import type { PaneRuns } from "@/stores/workspace-layout"

/**
 * Every live run, plus the newest terminal run per config key (`configfile ??
 * workflow`), plus every explicitly opened id, minus dismissed ids — except a
 * live run is never dismissed. Ordered live first, each group newest first.
 * An opened id absent from `runs` (outside the page this list covers) still
 * shows, ordered last within its group since its own timestamp is unknown.
 */
export function paneTabs(runs: RunSummary[], state: PaneRuns): string[] {
  const byId = new Map(runs.map((r) => [r.id, r]))
  const liveIds = new Set(runs.filter((r) => !isTerminalRun(r.status)).map((r) => r.id))

  const newestByConfig = new Map<string, RunSummary>()
  for (const r of runs) {
    if (liveIds.has(r.id)) continue
    const key = r.configfile ?? r.workflow
    const existing = newestByConfig.get(key)
    if (!existing || r.created_at > existing.created_at) newestByConfig.set(key, r)
  }

  const ids = new Set<string>(liveIds)
  for (const r of newestByConfig.values()) ids.add(r.id)
  for (const id of state.opened) ids.add(id)
  for (const id of state.dismissed) {
    if (!liveIds.has(id)) ids.delete(id)
  }

  return [...ids].sort((a, b) => {
    const aLive = liveIds.has(a)
    const bLive = liveIds.has(b)
    if (aLive !== bLive) return aLive ? -1 : 1
    const at = byId.get(a)?.created_at ?? ""
    const bt = byId.get(b)?.created_at ?? ""
    return bt.localeCompare(at)
  })
}

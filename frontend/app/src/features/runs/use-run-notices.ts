/**
 * What a run finishing changes in the shell. Runs take minutes to hours, so
 * the tab is usually in the background by the time anything happens — without
 * this the only completion signal is remembering to come back and look.
 *
 * Two things ride the flip to a terminal status: a toast (with an OS banner
 * when the app is out of sight) for a run the user launched by hand, and, for
 * a finished bundle run of the active project, its results opened as tabs
 * behind the active one (lkslab/pypsa-app#495): each scenario network on its
 * Results section, then the run on its Results, the comparisons.
 *
 * Rides the runs list the shell already polls (same query key as
 * useActiveRunCount), so watching costs no extra requests.
 */
import { useEffect, useRef } from "react"
import { useQueryClient, type QueryClient } from "@tanstack/react-query"
import { useNavigate } from "react-router"
import { toast } from "sonner"
import type { RunSummary } from "@/lib/api/client"
import { fetchProjectNetworks, isTerminalRun, keys, useActiveRunSummaries } from "@/lib/api/queries"
import { RUN_STATUS_LABEL } from "@/lib/run-status"
import { runPath } from "@/lib/open"
import { openTab, useTabStore } from "@/stores/tabs"

/** Ask once, at the moment a user launches something worth being told about. */
export function requestRunNotifications() {
  if (typeof Notification === "undefined") return
  if (Notification.permission === "default") void Notification.requestPermission()
}

function notify(title: string, body: string, onClick: () => void) {
  // Only when the app is out of sight; an OS banner over the page the user is
  // already looking at is noise on top of the toast.
  if (typeof Notification === "undefined" || Notification.permission !== "granted") return
  if (!document.hidden) return
  const n = new Notification(title, { body, tag: title })
  n.onclick = () => {
    window.focus()
    onClick()
    n.close()
  }
}

/**
 * Runs whose results this session opened once. A tab the user then closed
 * stays closed: the runs list keeps reporting the run as completed, and the
 * watch map re-seeds on a remount.
 */
const landed = new Set<string>()

/** For tests: forget which runs opened their results. */
export const resetLandedRuns = () => landed.clear()

/**
 * Open a finished bundle run's results behind the active tab: every ready
 * scenario network of the run on its Results section, networks first so an
 * empty editor splits for the first of them, then the run tab on its Results.
 * The listing is fetched fresh, since the records are converted before the
 * run turns COMPLETED and the cached listing may predate them.
 */
export async function landRunResults(run: Pick<RunSummary, "id" | "project_id">, qc: QueryClient): Promise<void> {
  if (landed.has(run.id)) return
  landed.add(run.id)
  let listing
  try {
    listing = await qc.fetchQuery({
      queryKey: keys.projectNetworks(run.project_id),
      queryFn: () => fetchProjectNetworks(run.project_id),
    })
  } catch {
    // The next poll's flip is gone, so nothing retries; the sidebar still lists the records.
    landed.delete(run.id)
    return
  }
  // The project may have switched during the fetch; tabs open in the active project only.
  if (useTabStore.getState().activeProjectId !== run.project_id) return
  for (const network of listing.data) {
    if (network.run_id !== run.id || network.role !== "scenario" || network.state !== "ready") continue
    openTab({ kind: "network", path: network.path }, { background: true, state: { section: "results" } })
  }
  openTab({ kind: "run", runId: run.id }, { background: true, state: { section: "results" } })
}

export function useRunCompletionNotices(enabled = true) {
  const runs = useActiveRunSummaries(enabled)
  const navigate = useNavigate()
  const qc = useQueryClient()
  // Runs seen mid-flight. Seeded on the first poll so a page load does not
  // announce everything that finished while the app was closed.
  const watching = useRef<Map<string, string> | null>(null)

  useEffect(() => {
    if (!enabled || !runs) return

    if (watching.current === null) {
      watching.current = new Map(runs.map((r) => [r.id, r.status]))
      return
    }

    const seen = watching.current
    const next = new Map<string, string>()

    for (const run of runs) {
      const before = seen.get(run.id)
      next.set(run.id, run.status)
      if (!before || isTerminalRun(before) || !isTerminalRun(run.status)) continue

      if (run.status === "COMPLETED" && run.kind === "bundle" && run.project_id === useTabStore.getState().activeProjectId) {
        void landRunResults(run, qc)
      }

      // Agent-dispatched runs announce themselves in the chat that started them,
      // so they never toast.
      if (run.agent_session_id) continue

      const open = () => navigate(runPath(run.project_id, run.id))
      const label = RUN_STATUS_LABEL[run.status]
      const failed = run.status === "FAILED" || run.status === "CRASHED"
      const line = `${run.workflow} — ${label.toLowerCase()}`

      if (failed) {
        toast.error(line, { action: { label: "Open run", onClick: open }, duration: 15000 })
      } else {
        toast.success(line, { action: { label: "Open run", onClick: open } })
      }
      notify(`Run ${label.toLowerCase()}`, run.workflow, open)
    }

    watching.current = next
  }, [runs, enabled, navigate, qc])
}

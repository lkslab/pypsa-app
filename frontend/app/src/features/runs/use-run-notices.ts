/**
 * Tell the user when a run finishes. Runs take minutes to hours, so the tab is
 * usually in the background by the time anything happens — without this the only
 * completion signal is remembering to come back and look.
 *
 * Rides the runs list the shell already polls (same query key as
 * useActiveRunSummaries), so watching costs no extra requests.
 */
import { useEffect, useRef } from "react"
import { useNavigate } from "react-router"
import { toast } from "sonner"
import { isTerminalRun, useActiveRunSummaries } from "@/lib/api/queries"
import { RUN_STATUS_LABEL } from "@/lib/run-status"
import { tabHref } from "@/workspace"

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

export function useRunCompletionNotices(enabled = true) {
  const runs = useActiveRunSummaries(enabled)
  const navigate = useNavigate()
  // Runs seen mid-flight. Seeded on the first poll so a page load does not
  // announce everything that finished while the app was closed.
  const watching = useRef<Map<string, string> | null>(null)

  useEffect(() => {
    if (!enabled || !runs) return

    // Agent-dispatched runs announce themselves in the chat that started them,
    // so they never enter the watch map and never toast.
    const eligible = runs.filter((r) => !r.agent_session_id)

    if (watching.current === null) {
      watching.current = new Map(eligible.map((r) => [r.id, r.status]))
      return
    }

    const seen = watching.current
    const next = new Map<string, string>()

    for (const run of eligible) {
      const before = seen.get(run.id)
      next.set(run.id, run.status)
      if (!before || isTerminalRun(before) || !isTerminalRun(run.status)) continue

      const open = () => navigate(tabHref({ kind: "run", runId: run.id, projectId: run.project_id }))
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
  }, [runs, enabled, navigate])
}

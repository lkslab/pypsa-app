import { ChevronDown, ChevronRight, ListChecks, Loader2, Play } from "lucide-react"
import { useState } from "react"
import { Link } from "react-router"
import { RunStatusBadge } from "@/components/run-status"
import type { MonitorResponse, RunStatus } from "@/lib/api/client"
import { useActiveRunSummaries, useRun } from "@/lib/api/queries"
import { formatClock } from "@/lib/format"
import { projectPath } from "@/lib/open"
import { readString, writeString } from "@/lib/storage"
import { useTick } from "@/lib/use-tick"

const ROW_CLASS = "flex items-center gap-2.5 px-2.5 py-1 text-2xs"

/**
 * The chat pane's waiting affordance while monitors are armed: a compact card
 * above the composer counting the watched runs and tasks by kind, one row each.
 * A single monitor renders as one header-less row; two or more get a collapsible
 * header. The card ticks every second so each row's elapsed clock counts up
 * live. Renders nothing when no monitors are armed.
 */
export function MonitorCard({
  monitors,
  sessionId,
}: {
  monitors: MonitorResponse[]
  sessionId: string
}) {
  // Tick only while there is something to count up; with no monitors the card
  // renders null, so an interval here would spin for the pane's whole lifetime.
  useTick(monitors.length > 0)
  const key = `monitor-card-collapsed:${sessionId}`
  // Read once on mount: no stored value opens expanded on the first arm, a
  // stored value honours the toggle after a remount.
  const [collapsed, setCollapsed] = useState(() => readString(key) === "1")

  if (monitors.length === 0) return null

  const showHeader = monitors.length >= 2
  const toggle = () => {
    const next = !collapsed
    setCollapsed(next)
    writeString(key, next ? "1" : "0")
  }

  return (
    <div className="mx-auto mb-1.5 w-full max-w-3xl divide-y overflow-hidden rounded-lg border bg-card">
      {showHeader && (
        <button
          type="button"
          aria-expanded={!collapsed}
          onClick={toggle}
          className="flex w-full items-center gap-2.5 px-2.5 py-[5px] text-2xs font-medium"
        >
          <Loader2 className="size-3 shrink-0 animate-spin text-info" />
          <span className="flex-1 text-left">Waiting on {monitorSummary(monitors)}</span>
          {collapsed ? (
            <ChevronRight className="size-3 shrink-0" />
          ) : (
            <ChevronDown className="size-3 shrink-0" />
          )}
        </button>
      )}
      {!(showHeader && collapsed) &&
        monitors.map((m) =>
          m.kind === "run" ? (
            <MonitorRunRow key={m.id} monitor={m} />
          ) : (
            <MonitorTaskRow key={m.id} monitor={m} />
          ),
        )}
    </div>
  )
}

/**
 * A watched run: name, the runs view's status badge, elapsed, and — once its
 * project is known — a link to the run tab. Status comes from the polled active
 * list, then the monitor's own snapshot; the project resolves as RunChip does,
 * a one-shot fetch only when the active list lacks the run.
 */
function MonitorRunRow({ monitor }: { monitor: MonitorResponse }) {
  const fromActive = useActiveRunSummaries()?.find((r) => r.id === monitor.subject_id)
  // Only fetch when the active list does not already carry it, so terminal runs
  // resolve their project once without joining the polling loop.
  const fallback = useRun(fromActive ? undefined : monitor.subject_id)
  const status = (fromActive?.status ?? monitor.run_status) as RunStatus | null
  const projectId = fromActive?.project_id ?? fallback.data?.project_id

  const content = (
    <>
      <Play className="size-3 shrink-0 text-muted-foreground" />
      <span className="min-w-0 flex-1 truncate font-medium">{monitor.name}</span>
      {status && <RunStatusBadge status={status} />}
      <span className="shrink-0 tabular-nums text-muted-foreground">
        {formatClock(monitor.started_at)}
      </span>
    </>
  )

  if (!projectId) {
    return (
      <div className={ROW_CLASS}>
        {content}
        <span className="w-3 shrink-0" />
      </div>
    )
  }

  return (
    <Link
      to={projectPath(projectId, { kind: "run", runId: monitor.subject_id })}
      className={`${ROW_CLASS} hover:bg-accent`}
    >
      {content}
      <ChevronRight className="size-3 shrink-0 text-muted-foreground" />
    </Link>
  )
}

/** A watched task: name and elapsed only, inert. The trailing spacer keeps the
 * elapsed column aligned with the run rows' link chevron. */
function MonitorTaskRow({ monitor }: { monitor: MonitorResponse }) {
  return (
    <div className={ROW_CLASS}>
      <ListChecks className="size-3 shrink-0 text-muted-foreground" />
      <span className="min-w-0 flex-1 truncate font-medium">{monitor.name}</span>
      <span className="shrink-0 tabular-nums text-muted-foreground">
        {formatClock(monitor.started_at)}
      </span>
      <span className="w-3 shrink-0" />
    </div>
  )
}

/** Renders counts like `1 run and 1 task`, `2 runs`, or `1 task`, one clause per monitor kind, in order. */
function monitorSummary(monitors: MonitorResponse[]): string {
  const runs = monitors.filter((m) => m.kind === "run").length
  const tasks = monitors.filter((m) => m.kind === "task").length
  const parts: string[] = []
  if (runs > 0) parts.push(`${runs} run${runs === 1 ? "" : "s"}`)
  if (tasks > 0) parts.push(`${tasks} task${tasks === 1 ? "" : "s"}`)
  return parts.join(" and ")
}

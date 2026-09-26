import { Check, ChevronDown, ChevronRight, ListChecks, Loader2, Play, TriangleAlert, Workflow } from "lucide-react"
import { useState } from "react"
import { Link } from "react-router"
import { EmbedCard } from "@/components/embed-card"
import { RunStatusBadge } from "@/components/run-status"
import type { MonitorResponse } from "@/lib/api/client"
import { useResolvedRun } from "@/lib/api/queries"
import type { ToolEffectContext } from "@/lib/api/tool-effects"
import { formatClock } from "@/lib/format"
import { runPath } from "@/lib/open"
import { readString, writeString } from "@/lib/storage"
import { useTick } from "@/lib/use-tick"
import { useTabStore } from "@/stores/tabs"
import { useWorkspaceLayout } from "@/stores/workspace-layout"
import { useSubagentTurn } from "./subagent"

const ROW_CLASS = "flex items-center gap-2.5 px-2.5 py-1 text-2xs"

/** A row settled (fired/expired) rather than still armed: "Done" unless the
 * monitor timed out waiting for its subject instead of catching it fire. */
function settledLabel(monitor: MonitorResponse): string | null {
  if (monitor.state === "fired") return "Done"
  if (monitor.state === "expired") return "Timed out"
  return null
}

/**
 * The chat pane's waiting affordance while monitors are armed or pending: a
 * compact card above the composer counting the watched runs, tasks and
 * subagents by kind, one row each. A single monitor renders as one
 * header-less row; two or more get a collapsible header. The card ticks every
 * second so each still-armed row's elapsed clock counts up live; a settled
 * one freezes its clock at `settled_at` instead. A pending (fired/expired,
 * not yet delivered) monitor keeps its row here, showing its settled status,
 * until the resume turn's own chip takes over - a cleared monitor never
 * arrives in the list, so it just disappears. The header drops its spinner
 * once every row has settled. Renders nothing with no monitors at all.
 */
export function MonitorCard({
  monitors,
  sessionId,
  ctx,
}: {
  monitors: MonitorResponse[]
  sessionId: string
  ctx?: ToolEffectContext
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
  const allSettled = monitors.every((m) => settledLabel(m) !== null)
  const toggle = () => {
    const next = !collapsed
    setCollapsed(next)
    writeString(key, next ? "1" : "0")
  }

  return (
    <EmbedCard className="mx-auto mb-1.5 w-full max-w-3xl divide-y overflow-hidden">
      {showHeader && (
        <button
          type="button"
          aria-expanded={!collapsed}
          onClick={toggle}
          className="flex w-full items-center gap-2.5 px-2.5 py-1 text-2xs font-medium"
        >
          {allSettled ? (
            <Check className="size-3 shrink-0 text-muted-foreground" />
          ) : (
            <Loader2 className="size-3 shrink-0 animate-spin text-info" />
          )}
          <span className="flex-1 text-left">
            {allSettled ? "Settled: " : "Waiting on "}
            {monitorSummary(monitors)}
          </span>
          {collapsed ? (
            <ChevronRight className="size-3 shrink-0" />
          ) : (
            <ChevronDown className="size-3 shrink-0" />
          )}
        </button>
      )}
      {!(showHeader && collapsed) &&
        monitors.map((m) => {
          if (m.kind === "run") return <MonitorRunRow key={m.id} monitor={m} />
          if (m.kind === "task") return <MonitorTaskRow key={m.id} monitor={m} />
          return <MonitorSubagentRow key={m.id} monitor={m} ctx={ctx} />
        })}
    </EmbedCard>
  )
}

/**
 * A watched run: name, the runs view's status badge, elapsed, and — once its
 * project is known — a link to the run tab. Status and project resolve through
 * the same path RunChip uses, with the monitor's own snapshot as the fallback
 * until the queries answer.
 */
function MonitorRunRow({ monitor }: { monitor: MonitorResponse }) {
  const { status, projectId } = useResolvedRun(monitor.subject_id, monitor.run_status)

  const content = (
    <>
      <Play className="size-3 shrink-0 text-muted-foreground" />
      <span className="min-w-0 flex-1 truncate font-medium">{monitor.name}</span>
      {status && <RunStatusBadge status={status} />}
      <span className="shrink-0 tabular-nums text-muted-foreground">
        {formatClock(monitor.started_at, monitor.settled_at)}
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
      to={runPath(projectId, monitor.subject_id)}
      className={`${ROW_CLASS} hover:bg-accent`}
    >
      {content}
      <ChevronRight className="size-3 shrink-0 text-muted-foreground" />
    </Link>
  )
}

/** A watched task: name and elapsed only, inert, plus a settled indicator once
 * the workflow clone it watches has fired or expired. The trailing spacer
 * keeps the elapsed column aligned with the run rows' link chevron. */
function MonitorTaskRow({ monitor }: { monitor: MonitorResponse }) {
  const settled = settledLabel(monitor)
  return (
    <div className={ROW_CLASS}>
      {monitor.state === "fired" ? (
        <Check className="size-3 shrink-0 text-success" />
      ) : monitor.state === "expired" ? (
        <TriangleAlert className="size-3 shrink-0 text-warning" />
      ) : (
        <ListChecks className="size-3 shrink-0 text-muted-foreground" />
      )}
      <span className="min-w-0 flex-1 truncate font-medium">{monitor.name}</span>
      {settled && <span className="shrink-0 text-muted-foreground">{settled}</span>}
      <span className="shrink-0 tabular-nums text-muted-foreground">
        {formatClock(monitor.started_at, monitor.settled_at)}
      </span>
      <span className="w-3 shrink-0" />
    </div>
  )
}

/**
 * A watched subagent row: name, the child's current tool once the stream
 * reports one, elapsed time, and a chevron. Disabled without a project or a
 * child session to open. No status badge while running - the tool name
 * carries what the child is doing - but a fired/expired monitor shows its
 * settled status in the same place, until the resume turn's own chip in the
 * conversation takes over.
 */
function MonitorSubagentRow({ monitor, ctx }: { monitor: MonitorResponse; ctx?: ToolEffectContext }) {
  const activeProjectId = useTabStore((s) => s.activeProjectId)
  const openSubagent = useWorkspaceLayout((s) => s.openSubagent)
  const childId = monitor.child_session_id ?? null
  // The child's own tool-effects ctx, not the parent pane's: its calls must
  // invalidate the child's own agentSession/messages and target no bound
  // report, matching what SubagentView hands the same hook for the full
  // child transcript view.
  const childCtx: ToolEffectContext | undefined = childId
    ? { sessionId: childId, projectId: ctx?.projectId }
    : undefined
  const { currentTool } = useSubagentTurn(childId, childCtx)
  const canOpen = !!activeProjectId && !!childId
  const settled = settledLabel(monitor)

  return (
    <button
      type="button"
      disabled={!canOpen}
      onClick={() => {
        if (activeProjectId && childId) openSubagent(activeProjectId, childId)
      }}
      className={`${ROW_CLASS} w-full ${canOpen ? "hover:bg-accent" : ""}`}
    >
      <Workflow className="size-3 shrink-0 text-muted-foreground" />
      <span className="min-w-0 flex-1 truncate font-medium">{monitor.name}</span>
      {settled ? (
        <span className="shrink-0 truncate text-muted-foreground">{settled}</span>
      ) : (
        currentTool && <span className="shrink-0 truncate text-muted-foreground">{currentTool}</span>
      )}
      <span className="shrink-0 tabular-nums text-muted-foreground">
        {formatClock(monitor.started_at, monitor.settled_at)}
      </span>
      <ChevronRight className="size-3 shrink-0 text-muted-foreground" />
    </button>
  )
}

/** Renders counts like `1 run and 1 task`, `2 runs`, or `1 subagent`, one clause per monitor kind, in order. */
function monitorSummary(monitors: MonitorResponse[]): string {
  const runs = monitors.filter((m) => m.kind === "run").length
  const tasks = monitors.filter((m) => m.kind === "task").length
  const subagents = monitors.filter((m) => m.kind === "subagent").length
  const parts: string[] = []
  if (runs > 0) parts.push(`${runs} run${runs === 1 ? "" : "s"}`)
  if (tasks > 0) parts.push(`${tasks} task${tasks === 1 ? "" : "s"}`)
  if (subagents > 0) parts.push(`${subagents} subagent${subagents === 1 ? "" : "s"}`)
  return parts.join(" and ")
}

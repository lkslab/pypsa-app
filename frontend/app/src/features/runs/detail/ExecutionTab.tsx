import { useEffect, useMemo } from "react"
import { DetailSkeleton } from "@/components/skeletons"
import { Button } from "@/components/ui/button"
import { isTerminalRun, useRunJobs } from "@/lib/api/queries"
import type { RunResponse } from "@/lib/api/types"
import { cn } from "@/lib/utils"
import type { ExecutionState } from "../scratch"
import { ExecutionTimeline } from "./ExecutionTimeline"
import { LogPanel } from "./LogPanel"
import { buildJobsView, formatWildcards } from "./jobs-model"
import { buildRows, firstFailure, scopeLines } from "./timeline-model"
import { useRunConsole } from "./use-run-console"

const STREAM_LABEL: Record<string, string> = {
  open: "streaming",
  connecting: "connecting…",
  done: "stream ended",
}

const CLOSED = { panel: "closed", job: "", row: "" } as const

/** The Execution section: a job chart by dependency depth with an on-demand log panel. */
export function ExecutionTab({
  run,
  state,
  onChange,
}: {
  run: RunResponse
  state: ExecutionState
  onChange(patch: Partial<ExecutionState>): void
}) {
  const terminal = isTerminalRun(run.status)
  const { data, isPending, dataUpdatedAt } = useRunJobs(run.id, !terminal)
  // The last poll's fetch time, not the wall clock, so the memos hold between polls.
  const now = dataUpdatedAt

  const jobs = data?.jobs
  const rows = useMemo(() => (jobs ? buildRows(jobs) : []), [jobs])
  const view = useMemo(() => (data ? buildJobsView(data, now) : null), [data, now])
  const failure = useMemo(() => (jobs ? firstFailure(jobs) : null), [jobs])

  const panel = state.panel === "auto" ? (terminal ? "closed" : "console") : state.panel
  const open = panel !== "closed"
  const consoleState = useRunConsole(run, open)

  const selectedJob =
    panel === "job" ? (jobs?.find((j) => String(j.snakemake_job_id) === state.job) ?? null) : null
  const selectedRow =
    panel === "row" ? (rows.find((r) => String(r.depth) === state.row) ?? null) : null

  // A selection that fell out of the payload (a reload, a re-run) closes rather than opening unscoped.
  const stale =
    jobs !== undefined && ((panel === "job" && !selectedJob) || (panel === "row" && !selectedRow))
  useEffect(() => {
    if (stale) onChange(CLOSED)
  }, [stale, onChange])

  // A failed fetch throws to the error boundary, so a missing payload here is only a pending one.
  if (isPending || !jobs || !view) return <DetailSkeleton />

  const streamLabel = consoleState.live
    ? run.cancelling && consoleState.status === "open"
      ? "cancelling"
      : (STREAM_LABEL[consoleState.status] ?? null)
    : null

  let title = "Console"
  let scope: ReadonlySet<number> | null = null
  if (selectedJob) {
    title = [selectedJob.rule, formatWildcards(selectedJob.wildcards)].filter(Boolean).join(" · ")
    scope = new Set([selectedJob.snakemake_job_id])
  } else if (selectedRow) {
    title = selectedRow.label
    scope = new Set(selectedRow.jobs.map((j) => j.snakemake_job_id))
  }
  const shown = scopeLines(consoleState.lines, scope)

  const pickJob = (id: number) =>
    selectedJob?.snakemake_job_id === id
      ? onChange(CLOSED)
      : onChange({ panel: "job", job: String(id), row: "" })
  const pickRow = (depth: number) =>
    selectedRow?.depth === depth
      ? onChange(CLOSED)
      : onChange({ panel: "row", row: String(depth), job: "" })

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className={cn("flex flex-col", open ? "min-h-24 shrink overflow-y-auto" : "shrink-0")}>
        <div className="flex shrink-0 items-center justify-between px-3 py-2">
          <span className="text-xs text-muted-foreground">Execution</span>
          <Button
            variant="outline"
            size="xs"
            onClick={() => onChange({ panel: "console", job: "", row: "" })}
          >
            Console · {jobs.length} {jobs.length === 1 ? "job" : "jobs"}
          </Button>
        </div>
        {jobs.length === 0 ? (
          <p className="px-3 py-6 text-sm text-muted-foreground">No job records for this run.</p>
        ) : (
          <ExecutionTimeline
            rows={rows}
            jobs={jobs}
            domain={view.domain}
            now={now}
            failure={failure}
            selectedJob={selectedJob?.snakemake_job_id ?? null}
            selectedRow={selectedRow?.depth ?? null}
            onPickJob={pickJob}
            onPickRow={pickRow}
          />
        )}
      </div>
      {open && (
        <div className="min-h-48 flex-1">
          <LogPanel
            runId={run.id}
            title={title}
            lines={shown}
            total={consoleState.lines.length}
            live={consoleState.live}
            dropped={consoleState.dropped}
            streamLabel={streamLabel}
            jobLogPath={selectedJob?.log_path}
            onClose={() => onChange(CLOSED)}
          />
        </div>
      )}
    </div>
  )
}

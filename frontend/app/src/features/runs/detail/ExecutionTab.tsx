import { useEffect, useMemo, useRef } from "react"
import { DetailSkeleton } from "@/components/skeletons"
import { isTerminalRun, useRunJobs } from "@/lib/api/queries"
import type { RunResponse } from "@/lib/api/types"
import { ResizableHandle, ResizablePanel, ResizablePanelGroup } from "@/components/ui/resizable"
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import type { ExecutionState } from "../scratch"
import { ExecutionToolbar } from "./ExecutionToolbar"
import { ExecutionTimeline } from "./ExecutionTimeline"
import { JobPeek } from "./JobPeek"
import { JobSheet, type SheetTab } from "./JobSheet"
import { LogPanel } from "./LogPanel"
import {
  buildRows,
  firstFailure,
  isCached,
  rowLabel,
  scopeLines,
  timeDomain,
} from "./timeline-model"
import { useRunConsole } from "./use-run-console"

const STREAM_LABEL: Record<string, string> = {
  open: "streaming",
  connecting: "connecting…",
  done: "stream ended",
}

/** The Execution section: a job chart by dependency depth with an on-demand log panel. */
export function ExecutionTab({
  run,
  job,
  onJob,
  state,
  onChange,
}: {
  run: RunResponse
  job: string
  onJob(job: string): void
  state: ExecutionState
  onChange(patch: Partial<ExecutionState>): void
}) {
  const terminal = isTerminalRun(run.status)
  const { data, isPending, dataUpdatedAt } = useRunJobs(run.id, !terminal)
  // The last poll's fetch time, not the wall clock, so the memos hold between polls.
  const now = dataUpdatedAt

  const jobs = data?.jobs
  const allRows = useMemo(() => (jobs ? buildRows(jobs) : []), [jobs])
  const domain = useMemo(() => (jobs ? timeDomain(jobs, now) : null), [jobs, now])
  const allRules = useMemo(() => [...new Set(jobs?.map((j) => j.rule))].sort(), [jobs])
  const ruleFilter = state.rules
  const shownRows = useMemo(() => {
    if (ruleFilter.length === 0) return allRows
    const keep = new Set(ruleFilter)
    return allRows.flatMap((row) => {
      const kept = row.jobs.filter((j) => keep.has(j.rule))
      return kept.length === 0
        ? []
        : [
            {
              ...row,
              jobs: kept,
              count: kept.length,
              label: rowLabel(kept.map((j) => j.rule)),
            },
          ]
    })
  }, [allRows, ruleFilter])
  const failure = useMemo(() => (jobs ? firstFailure(jobs) : null), [jobs])

  const consoleOpen = state.console === "auto" ? !terminal : state.console === "open"

  const selectedJob = job ? (jobs?.find((j) => String(j.snakemake_job_id) === job) ?? null) : null
  // Searched in allRows so a rule filter hiding the row does not drop the pick.
  const selectedRow = state.row
    ? (allRows.find((r) => String(r.depth) === state.row) ?? null)
    : null
  const sheetOpen = state.sheet !== "" && selectedJob !== null
  // Keeps the last tab shown while the sheet animates out.
  const lastSheet = useRef<SheetTab>("summary")
  if (state.sheet) lastSheet.current = state.sheet

  // A finished run's log is fetched only when read.
  const wantLog = state.sheet === "log" && selectedJob !== null
  const consoleState = useRunConsole(run, !terminal || consoleOpen || wantLog)
  const lineCount = !terminal || consoleOpen || wantLog ? consoleState.lines.length : null

  const staleJob = jobs !== undefined && job !== "" && !selectedJob
  const staleRow = jobs !== undefined && state.row !== "" && !selectedRow
  useEffect(() => {
    if (staleJob) onJob("")
    if (staleJob || staleRow)
      onChange({
        ...(staleRow && { row: "" }),
        ...(staleJob && { sheet: "" }),
      })
  }, [staleJob, staleRow, onJob, onChange])

  // A failed fetch throws to the error boundary, so a missing payload here is only a pending one.
  if (isPending || !jobs || !domain) return <DetailSkeleton />

  const streamLabel = consoleState.live
    ? run.cancelling && consoleState.status === "open"
      ? "cancelling"
      : (STREAM_LABEL[consoleState.status] ?? null)
    : null

  let title = "Console"
  let scope: ReadonlySet<number> | null = null
  if (selectedRow) {
    title = selectedRow.label
    scope = new Set(selectedRow.jobs.map((j) => j.snakemake_job_id))
  }
  const shown = scopeLines(consoleState.lines, scope)

  const dropJob = () => {
    onJob("")
    onChange({ sheet: "" })
  }
  const pickJob = (id: number) =>
    selectedJob?.snakemake_job_id === id ? dropJob() : onJob(String(id))
  const pickRow = (depth: number) =>
    selectedRow?.depth === depth
      ? onChange({ row: "" })
      : onChange({ row: String(depth), console: "open" })
  const counts = {
    running: jobs.filter((j) => j.status === "RUNNING").length,
    failed: jobs.filter((j) => j.status === "FAILED").length,
    cached: jobs.filter(isCached).length,
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <ResizablePanelGroup orientation="vertical" className="min-h-0 flex-1">
        <ResizablePanel id="chart" minSize="96px">
          <div className="flex h-full flex-col overflow-y-auto">
            <ExecutionToolbar
              allRules={allRules}
              rules={ruleFilter}
              onRules={(rules) => onChange({ rules })}
              counts={counts}
              dimCached={state.dimCached}
              onDimCached={(dimCached) => onChange({ dimCached })}
              consoleOpen={consoleOpen}
              consoleLines={lineCount}
              onConsole={() => onChange({ console: consoleOpen ? "closed" : "open" })}
            />
            {jobs.length === 0 ? (
              <Empty className="flex-none border-0">
                <EmptyHeader>
                  <EmptyTitle>No jobs</EmptyTitle>
                  <EmptyDescription>
                    {terminal ? "This run recorded no jobs." : "Jobs appear here as they start."}
                  </EmptyDescription>
                </EmptyHeader>
              </Empty>
            ) : (
              <ExecutionTimeline
                rows={shownRows}
                jobs={jobs}
                domain={domain}
                now={now}
                failure={failure}
                selectedJob={selectedJob?.snakemake_job_id ?? null}
                selectedRow={selectedRow?.depth ?? null}
                dimCached={state.dimCached}
                peek={
                  selectedJob && (
                    <JobPeek
                      job={selectedJob}
                      jobs={jobs}
                      runId={run.id}
                      projectId={run.project_id}
                      live={!terminal}
                      now={now}
                      onDetails={() => onChange({ sheet: "summary" })}
                      onClose={dropJob}
                    />
                  )
                }
                onPickJob={pickJob}
                onPickRow={pickRow}
              />
            )}
          </div>
        </ResizablePanel>
        {consoleOpen && <ResizableHandle withHandle />}
        {consoleOpen && (
          <ResizablePanel id="console" defaultSize="40%" minSize="120px">
            <LogPanel
              runId={run.id}
              title={title}
              lines={shown}
              total={consoleState.lines.length}
              live={consoleState.live}
              dropped={consoleState.dropped}
              streamLabel={streamLabel}
              pickedJob={selectedJob?.snakemake_job_id ?? null}
              onClose={() => onChange({ console: "closed", row: "" })}
            />
          </ResizablePanel>
        )}
      </ResizablePanelGroup>
      <JobSheet
        run={run}
        job={sheetOpen ? selectedJob : null}
        jobs={jobs}
        open={sheetOpen}
        tab={state.sheet || lastSheet.current}
        onTab={(sheet) => onChange({ sheet })}
        onClose={() => onChange({ sheet: "" })}
        lines={consoleState.lines}
        logLoading={consoleState.status === "loading" || consoleState.status === "connecting"}
        now={now}
        live={!terminal}
      />
    </div>
  )
}

import { useMemo } from "react"
import { RefreshCw } from "lucide-react"
import { DetailSkeleton } from "@/components/skeletons"
import { Button } from "@/components/ui/button"
import type { RunResponse } from "@/lib/api/client"
import { isTerminalRun, useRunJobs } from "@/lib/api/queries"
import { useEventSource } from "@/lib/api/sse"
import { useSectionState } from "@/stores/tab-context"
import { ExecutionTimeline } from "./ExecutionTimeline"
import { buildJobsView, formatWildcards } from "./jobs-model"
import { LogPanel, type LogLine } from "./LogPanel"
import { STREAM_LABEL } from "./log-stream-label"
import { EXECUTION_REST, jobDepths, tagLogLines, timelineRows, type LogScope } from "./timeline-model"

/**
 * The run's Logs section (lkslab/pypsa-app#413): the dependency timeline,
 * with the console log closed until a row or a bar asks for it. The console
 * streams from mount, so a log opens filled; jobs poll like the Jobs tab's,
 * and `now` is the last poll's time for the same reason.
 */
export function ExecutionTab({ run }: { run: RunResponse }) {
  const live = !isTerminalRun(run.status)
  const { data, isPending, dataUpdatedAt: now } = useRunJobs(run.id, live)
  const { lines, status, dropped, reconnect } = useEventSource(`/api/v1/runs/${run.id}/logs`)
  const [{ picked, log }, setState] = useSectionState("logs", EXECUTION_REST)

  const jobs = useMemo(() => data?.jobs ?? [], [data])
  const view = useMemo(() => (data ? buildJobsView(data, now) : null), [data, now])
  const rows = useMemo(() => timelineRows(jobs, jobDepths(jobs)), [jobs])
  const tags = useMemo(() => tagLogLines(lines), [lines])

  const panel = useMemo(() => {
    // A run with no jobs, one that failed building its DAG say, has only its whole log to show.
    const scope: LogScope | null = jobs.length === 0 ? { all: true } : log
    if (scope === null) return null
    let wanted: (tag: number | null) => boolean
    let title: string
    if ("all" in scope) {
      title = "whole log"
      wanted = () => true
    } else if ("job" in scope) {
      const job = jobs.find((j) => j.snakemake_job_id === scope.job)
      if (!job) return null
      const wildcards = formatWildcards(job.wildcards)
      title = wildcards ? `${job.rule} · ${wildcards}` : job.rule
      wanted = (tag) => tag === scope.job
    } else {
      const row = rows[scope.depth]
      if (!row) return null
      const ids = new Set(row.jobs.map((job) => job.snakemake_job_id))
      title = `${row.sub} · ${row.label}`
      wanted = (tag) => tag !== null && ids.has(tag)
    }
    const shown: LogLine[] = []
    lines.forEach((text, i) => {
      if (wanted(tags[i] ?? null)) shown.push({ n: dropped + i + 1, text })
    })
    return { title, shown, key: JSON.stringify(scope) }
  }, [log, jobs, rows, lines, tags, dropped])

  if (isPending || !view) return <DetailSkeleton />

  const streamState = run.cancelling && live && status === "open" ? "cancelling" : STREAM_LABEL[status]

  return (
    <div className="flex h-full flex-col">
      {status === "error" && (
        <div className="flex shrink-0 items-center gap-3 border-b border-destructive/40 bg-destructive/10 px-3 py-2 text-xs">
          <span>The log stream stopped. Output since then is missing.</span>
          <Button variant="outline" size="xs" className="ml-auto" onClick={reconnect}>
            <RefreshCw className="size-3" />
            Reconnect
          </Button>
        </div>
      )}
      {/* Its own height; scrolls, axis pinned, only when the open log leaves it too little room. */}
      <div className="min-h-0 overflow-auto px-3 pb-2.5">
        {jobs.length === 0 ? (
          <p className="pt-3 text-xs text-muted-foreground">
            {live ? "Waiting for the first job" : "This run reported no jobs"} · log {streamState}
          </p>
        ) : (
          <ExecutionTimeline
            rows={rows}
            jobs={jobs}
            domain={view.domain}
            failedAt={view.failedAt}
            now={now}
            total={run.total_job_count ?? jobs.length}
            picked={picked}
            log={log}
            onPick={(job) => setState(job === null ? EXECUTION_REST : { picked: job, log: { job } })}
            onOpenRow={(depth) => setState({ log: depth === null ? null : { depth } })}
            onOpenAll={() => setState({ log: log && "all" in log ? null : { all: true } })}
          />
        )}
      </div>
      {panel && (
        <LogPanel
          key={panel.key}
          runId={run.id}
          title={panel.title}
          lines={panel.shown}
          total={lines.length}
          dropped={dropped}
          live={live}
          fill={jobs.length === 0}
          onClose={jobs.length === 0 ? undefined : () => setState({ log: null })}
        />
      )}
    </div>
  )
}

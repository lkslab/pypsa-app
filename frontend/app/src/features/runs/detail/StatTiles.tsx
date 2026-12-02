import { format } from "date-fns"
import { isTerminalRun } from "@/lib/api/queries"
import type { RunJobsResponse, RunResponse } from "@/lib/api/types"
import { formatDuration, formatMb, formatSeconds, parseServerDate, percentOf } from "@/lib/format"
import { useTick } from "@/lib/use-tick"
import { cn } from "@/lib/utils"
import { peakMemory, totalCpuSeconds } from "./timeline-model"

function Tile({
  label,
  value,
  context,
  contextClassName,
}: {
  label: string
  value: string
  context?: string
  contextClassName?: string
}) {
  return (
    <div className="flex flex-col gap-1">
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className="text-2xl font-semibold tabular-nums">{value}</div>
      {context && (
        <div className={cn("text-xs text-muted-foreground", contextClassName)}>{context}</div>
      )}
    </div>
  )
}

/**
 * The run's headline numbers: duration, job progress, peak memory and total
 * CPU time. Memory and CPU come from the per-rule aggregates, so both read
 * "–" until that query answers.
 */
export function StatTiles({ run, jobs }: { run: RunResponse; jobs: RunJobsResponse | undefined }) {
  const terminal = isTerminalRun(run.status)
  useTick(!terminal)

  const durationValue = run.started_at
    ? formatDuration(run.started_at, terminal ? run.completed_at : undefined)
    : "–"
  const durationContext = run.started_at
    ? `started ${format(parseServerDate(run.started_at), "HH:mm")}`
    : "–"

  const rules = jobs?.rules ?? []
  const totalFailed = rules.reduce((sum, r) => sum + r.failed, 0)
  const jobsValue = run.total_job_count ? `${run.jobs_finished ?? 0}/${run.total_job_count}` : "–"
  const jobsContext = !run.total_job_count
    ? undefined
    : totalFailed > 0
      ? `${totalFailed} failed`
      : `${percentOf(run.jobs_finished, run.total_job_count)}%`

  const peak = jobs ? peakMemory(rules) : null
  const peakValue = jobs && peak ? formatMb(peak.mb) : "–"
  const peakContext = jobs ? (peak ? peak.rule : "no benchmarks") : undefined

  const cpu = jobs ? totalCpuSeconds(rules) : null
  const cpuValue = jobs ? formatSeconds(cpu) : "–"

  return (
    <div className="grid grid-cols-2 gap-4 md:grid-cols-4">
      <Tile label="Duration" value={durationValue} context={durationContext} />
      <Tile
        label="Jobs"
        value={jobsValue}
        context={jobsContext}
        contextClassName={totalFailed > 0 ? "text-destructive" : undefined}
      />
      <Tile label="Peak memory" value={peakValue} context={peakContext} />
      <Tile label="CPU time" value={cpuValue} />
    </div>
  )
}

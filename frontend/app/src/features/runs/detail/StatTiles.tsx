import { format } from "date-fns"
import { isTerminalRun } from "@/lib/api/queries"
import type { RunJobsResponse, RunResponse } from "@/lib/api/types"
import {
  formatDuration,
  formatMb,
  formatMoney,
  formatSeconds,
  parseServerDate,
  percentOf,
} from "@/lib/format"
import { useTick } from "@/lib/use-tick"
import { cn } from "@/lib/utils"
import { formatQuantity } from "@/features/usage"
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
    <div className="flex min-w-0 flex-col gap-1">
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className="text-2xl font-semibold whitespace-nowrap tabular-nums">{value}</div>
      {context && (
        <div
          className={cn("truncate text-xs text-muted-foreground", contextClassName)}
          title={context}
        >
          {context}
        </div>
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

  const hasCost = run.cost.amount > 0
  const costContext = [
    run.core_seconds == null ? null : formatQuantity(run.core_seconds, "core_second"),
    run.backend.name,
  ]
    .filter(Boolean)
    .join(" · ")

  return (
    // Columns follow the pane width, not the viewport: the chat panel can
    // squeeze this pane to ~400px at any viewport size. Five tiles go three-up
    // so the hero value keeps its room.
    <div className="@container">
      <div
        className={cn(
          "grid grid-cols-2 gap-4",
          hasCost ? "@lg:grid-cols-3 @3xl:grid-cols-5" : "@lg:grid-cols-4",
        )}
      >
        <Tile label="Duration" value={durationValue} context={durationContext} />
        <Tile
          label="Jobs"
          value={jobsValue}
          context={jobsContext}
          contextClassName={totalFailed > 0 ? "text-destructive" : undefined}
        />
        <Tile label="Peak memory" value={peakValue} context={peakContext} />
        <Tile label="CPU time" value={cpuValue} />
        {hasCost && (
          <Tile
            label="Cost"
            value={formatMoney(run.cost.amount, run.cost.currency)}
            context={costContext}
          />
        )}
      </div>
    </div>
  )
}

import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import type { RunJob } from "@/lib/api/types"
import { formatMb, formatSeconds } from "@/lib/format"
import { cn } from "@/lib/utils"
import {
  axisTicks,
  barGeometry,
  formatWildcards,
  jobDuration,
  requestedMb,
  type JobsView,
  type Lane,
} from "./jobs-model"

const STATUS_BAR: Record<RunJob["status"], string> = {
  COMPLETED: "bg-primary",
  FAILED: "bg-destructive",
  RUNNING: "bg-info animate-pulse",
  // Never drawn: a QUEUED job has no started_at, so barGeometry returns null.
  QUEUED: "bg-muted",
}

/** Vertical guide lines shared by the axis header and every lane's timeline cell. */
function TickLines({ ticks }: { ticks: { percent: number; label: string }[] }) {
  return (
    <>
      {ticks.map((tick) => (
        <div
          key={tick.percent}
          className="absolute inset-y-0 border-l border-border/50"
          style={{ left: `${tick.percent}%` }}
        />
      ))}
    </>
  )
}

/** The dashed line marking the run's earliest failure, shared by header and lanes. */
function FailureMarker({ percent }: { percent: number }) {
  return (
    <div
      className="absolute inset-y-0 border-l border-dashed border-destructive"
      style={{ left: `${percent}%` }}
    />
  )
}

function TimeAxis({
  ticks,
  failedPercent,
  failedElapsedSeconds,
}: {
  ticks: { percent: number; label: string }[]
  failedPercent: number | null
  failedElapsedSeconds: number | null
}) {
  return (
    <div className="relative mr-3 h-6 border-l">
      <TickLines ticks={ticks} />
      {ticks
        .filter((tick) => tick.percent <= 90)
        // Drop ticks that would collide with the failure marker's own label.
        .filter((tick) => failedPercent === null || Math.abs(tick.percent - failedPercent) > 15)
        .map((tick) => (
          <span
            key={tick.percent}
            className="absolute top-0.5 pl-1 text-2xs whitespace-nowrap text-muted-foreground"
            style={{ left: `${tick.percent}%` }}
          >
            {tick.label}
          </span>
        ))}
      {failedPercent !== null && failedElapsedSeconds !== null && (
        <>
          <FailureMarker percent={failedPercent} />
          <span
            className={cn(
              "absolute top-0.5 text-2xs whitespace-nowrap text-destructive",
              // Near the left edge, a right-aligned label would translate off the axis - flip sides.
              failedPercent < 50 ? "pl-1" : "-translate-x-full pr-1",
            )}
            style={{ left: `${failedPercent}%` }}
          >
            failed {formatSeconds(failedElapsedSeconds)}
          </span>
        </>
      )}
    </div>
  )
}

function JobBar({
  job,
  view,
  now,
  dimCached,
  onSelectJob,
}: {
  job: RunJob
  view: JobsView
  now: number
  dimCached: boolean
  onSelectJob: (id: number) => void
}) {
  const geometry = barGeometry(job, view.domain, now)
  if (!geometry) return null

  const isHit = job.cache === "HIT"
  const wildcards = formatWildcards(job.wildcards) ?? "no wildcards"
  const duration = formatSeconds(jobDuration(job, now))
  const memory = formatMb(requestedMb(job))
  const label = `${job.rule} · ${wildcards} · ${duration} · ${memory}${isHit ? " · cached" : ""}`

  return (
    <button
      type="button"
      className={cn(
        "absolute inset-y-1 min-w-1.5 rounded-xs",
        isHit ? "border border-primary bg-transparent" : STATUS_BAR[job.status],
        isHit && dimCached && "opacity-30",
      )}
      style={{ left: `${geometry.left}%`, width: `${geometry.width}%` }}
      title={label}
      aria-label={label}
      onClick={() => onSelectJob(job.snakemake_job_id)}
    />
  )
}

/**
 * The table itself: rules on the left, one bar per job on a shared time axis on
 * the right. The header row carries the axis (ticks plus the failure marker's
 * label), the lanes below carry the bars and matching guide lines.
 */
export function JobTimeline({
  view,
  lanes,
  now,
  dimCached,
  onSelectJob,
}: {
  view: JobsView
  lanes: Lane[]
  now: number
  dimCached: boolean
  onSelectJob: (id: number) => void
}) {
  const ticks = axisTicks(view.domain)
  const failedPercent =
    view.failedAt !== null ? ((view.failedAt - view.domain.start) / view.domain.span) * 100 : null
  const failedElapsedSeconds =
    view.failedAt !== null ? (view.failedAt - view.domain.start) / 1000 : null

  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead className="whitespace-nowrap">Rule</TableHead>
          <TableHead className="whitespace-nowrap">Jobs</TableHead>
          <TableHead className="whitespace-nowrap">Wall max</TableHead>
          <TableHead className="whitespace-nowrap">Peak mem</TableHead>
          <TableHead className="w-full min-w-48 p-0">
            <TimeAxis
              ticks={ticks}
              failedPercent={failedPercent}
              failedElapsedSeconds={failedElapsedSeconds}
            />
          </TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {lanes.map((lane) => (
          <TableRow key={lane.rule}>
            <TableCell className="max-w-40 truncate p-0">
              <button
                type="button"
                className="w-full truncate px-2 py-2 text-left font-mono hover:underline"
                onClick={() => onSelectJob(lane.representative.snakemake_job_id)}
              >
                {lane.rule}
              </button>
            </TableCell>
            <TableCell>
              {lane.aggregate.completed}/{lane.aggregate.jobs}
              {lane.aggregate.cached > 0 && (
                <span className="ml-1.5 text-muted-foreground">{lane.aggregate.cached} cached</span>
              )}
            </TableCell>
            <TableCell>{formatSeconds(lane.aggregate.wall_max_seconds)}</TableCell>
            <TableCell>{formatMb(lane.aggregate.peak_rss_mb)}</TableCell>
            <TableCell className="p-0">
              <div className="relative mr-3 h-6 border-l">
                <TickLines ticks={ticks} />
                {failedPercent !== null && <FailureMarker percent={failedPercent} />}
                {lane.jobs.map((job) => (
                  <JobBar
                    key={job.snakemake_job_id}
                    job={job}
                    view={view}
                    now={now}
                    dimCached={dimCached}
                    onSelectJob={onSelectJob}
                  />
                ))}
              </div>
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  )
}

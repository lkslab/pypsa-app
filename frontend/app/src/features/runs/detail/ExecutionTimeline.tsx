import { useMemo } from "react"
import { useContainerWidth } from "@/components/chart/use-container-width"
import type { RunJob } from "@/lib/api/client"
import { formatSeconds } from "@/lib/format"
import { cn } from "@/lib/utils"
import { axisTicks, barGeometry, formatWildcards, jobDuration, STATUS_BAR, type TimeDomain } from "./jobs-model"
import { lastInput, neighbours, visibleTickLabels, type LogScope, type TimelineRow } from "./timeline-model"

const ROW_PX = 28 // h-7, one depth row
const TICK_LABEL_PX = 44
const CHAR_PX = 6.2 // text-2xs, for the failure label's estimated width

/** A cubic from the producer's bar end to the consumer's bar start, level at both ends. */
function curve(x1: number, y1: number, x2: number, y2: number): string {
  const dx = Math.max(10, (x2 - x1) / 2)
  return `M${x1.toFixed(1)} ${y1} C${(x1 + dx).toFixed(1)} ${y1} ${(x2 - dx).toFixed(1)} ${y2} ${x2.toFixed(1)} ${y2}`
}

function barLabel(job: RunJob, now: number): string {
  const wildcards = formatWildcards(job.wildcards)
  return [
    job.rule,
    wildcards,
    formatSeconds(jobDuration(job, now)),
    job.status === "FAILED" ? "failed" : null,
    job.cache === "HIT" ? "cached" : null,
  ]
    .filter(Boolean)
    .join(" · ")
}

function LegendItem({ swatch, label }: { swatch: string; label: string }) {
  return (
    <span className="flex items-center gap-1.5 whitespace-nowrap">
      <span className={swatch} />
      {label}
    </span>
  )
}

/**
 * The run as a Gantt chart with one row per depth in its dependency graph
 * (lkslab/pypsa-app#413). At rest each job carries one grey line, from the
 * producer it waited for last; a picked job draws every input and output it
 * has and fades the jobs it does not touch. Bars sit in percent of the track,
 * the lines in px of the same track once it has been measured.
 */
export function ExecutionTimeline({
  rows,
  jobs,
  domain,
  failedAt,
  now,
  total,
  picked,
  log,
  onPick,
  onOpenRow,
  onOpenAll,
}: {
  rows: TimelineRow[]
  jobs: RunJob[]
  domain: TimeDomain
  failedAt: number | null
  now: number
  total: number
  picked: number | null
  log: LogScope | null
  onPick: (job: number | null) => void
  onOpenRow: (depth: number | null) => void
  onOpenAll: () => void
}) {
  const [trackRef, width] = useContainerWidth(1)
  const byId = useMemo(() => new Map(jobs.map((job) => [job.snakemake_job_id, job])), [jobs])
  const depthOf = useMemo(() => {
    const depths = new Map<number, number>()
    for (const row of rows) for (const job of row.jobs) depths.set(job.snakemake_job_id, row.depth)
    return depths
  }, [rows])
  const near = useMemo(() => (picked === null ? null : neighbours(picked, jobs)), [picked, jobs])

  const pickedDepth = picked === null ? null : depthOf.get(picked) ?? null
  const openDepth = log && "depth" in log ? log.depth : null
  const completed = jobs.filter((job) => job.status === "COMPLETED").length
  const failedCount = jobs.filter((job) => job.status === "FAILED").length

  const ticks = axisTicks(domain).map((tick) => ({ ...tick, x: ((width ?? 0) * tick.percent) / 100 }))
  const failX = failedAt === null || width === undefined ? null : ((failedAt - domain.start) / domain.span) * width
  const failText = failedAt === null ? "" : `${failedCount} failed from ${formatSeconds((failedAt - domain.start) / 1000)}`
  const failWidth = failText.length * CHAR_PX + 8
  // Right of the marker when there is no room for the label on its left.
  const failOnLeft = failX !== null && failX >= failWidth
  const failSpan =
    failX === null ? null : failOnLeft ? { from: failX - failWidth, to: failX + 4 } : { from: failX - 4, to: failX + failWidth }
  const labels = width === undefined ? [] : visibleTickLabels(ticks, width, failSpan, TICK_LABEL_PX)

  const x = (job: RunJob, end: boolean): number | null => {
    const geometry = barGeometry(job, domain, now)
    if (!geometry || width === undefined) return null
    return ((end ? geometry.left + geometry.width : geometry.left) / 100) * width
  }
  const y = (job: RunJob) => (depthOf.get(job.snakemake_job_id) ?? 0) * ROW_PX + ROW_PX / 2
  const edge = (up: RunJob, down: RunJob) => {
    const x1 = x(up, true)
    const x2 = x(down, false)
    return x1 === null || x2 === null ? null : { d: curve(x1, y(up), x2, y(down)), cx: x2, cy: y(down) }
  }

  const restEdges = jobs.flatMap((job) => {
    const up = lastInput(job, byId)
    const drawn = up ? edge(up, job) : null
    return drawn ? [{ key: job.snakemake_job_id, ...drawn }] : []
  })
  const pickedEdges =
    picked === null
      ? []
      : jobs.flatMap((job) =>
          job.upstream.flatMap((id) => {
            if (id !== picked && job.snakemake_job_id !== picked) return []
            const up = byId.get(id)
            const drawn = up ? edge(up, job) : null
            return drawn ? [{ key: `${id}-${job.snakemake_job_id}`, ...drawn }] : []
          }),
        )

  return (
    <div className="text-2xs">
      <div className="sticky top-0 z-overlay flex h-7 items-end bg-background pb-1 text-muted-foreground">
        {/* The run's own lines (setup, the closing error) belong to no row, so the summary opens the whole log. */}
        <button
          type="button"
          className="w-40 shrink-0 truncate pr-2 text-left hover:text-foreground"
          aria-label="Show the whole log"
          title="Show the whole log"
          onClick={onOpenAll}
        >
          {completed} of {total} jobs · {formatSeconds(domain.span / 1000)}
        </button>
        <div ref={trackRef} className="relative h-5 min-w-0 flex-1 border-l">
          {labels.map((tick) => (
            <span
              key={tick.percent}
              className="absolute top-0.5 h-4.5 border-l border-border/60 pl-1 whitespace-nowrap"
              style={{ left: tick.x }}
            >
              {tick.label}
            </span>
          ))}
          {failX !== null && (
            <span
              className={cn(
                "absolute top-0.5 h-4.5 border-dashed border-destructive whitespace-nowrap text-destructive",
                failOnLeft ? "-translate-x-full border-r pr-1" : "border-l pl-1",
              )}
              style={{ left: failX }}
            >
              {failText}
            </span>
          )}
        </div>
      </div>

      <div className="relative">
        {rows.map((row) => {
          const open = openDepth === row.depth
          return (
            <div key={row.depth} className="flex h-7">
              <button
                type="button"
                className={cn(
                  "flex w-40 shrink-0 items-center gap-1.5 overflow-hidden pr-2 text-left font-mono whitespace-nowrap hover:bg-row-hover",
                  (open || pickedDepth === row.depth) && "bg-muted",
                )}
                aria-label={`Show the log of ${row.sub}, ${row.label}`}
                aria-pressed={open}
                onClick={() => onOpenRow(open ? null : row.depth)}
              >
                <span className="truncate">{row.label}</span>
                <span className="shrink-0 text-muted-foreground">{row.jobs.length > 1 ? row.jobs.length : ""}</span>
              </button>
              <div className="relative min-w-0 flex-1 border-b border-l border-b-border/40">
                {ticks.map((tick) => (
                  <span key={tick.percent} className="absolute inset-y-0 border-l border-border/40" style={{ left: `${tick.percent}%` }} />
                ))}
                {failedAt !== null && (
                  <span
                    className="absolute inset-y-0 border-l border-dashed border-destructive/60"
                    style={{ left: `${((failedAt - domain.start) / domain.span) * 100}%` }}
                  />
                )}
                {row.jobs.map((job) => {
                  const geometry = barGeometry(job, domain, now)
                  if (!geometry) return null
                  const isPicked = picked === job.snakemake_job_id
                  const label = barLabel(job, now)
                  return (
                    <button
                      key={job.snakemake_job_id}
                      type="button"
                      className={cn(
                        "absolute inset-y-2 min-w-0.5 rounded-xs",
                        job.cache === "HIT" ? "border border-primary bg-transparent" : STATUS_BAR[job.status],
                        near && !near.has(job.snakemake_job_id) && "opacity-25",
                        isPicked && "ring-2 ring-foreground ring-offset-1",
                      )}
                      style={{ left: `${geometry.left}%`, width: `${geometry.width}%` }}
                      title={label}
                      aria-label={label}
                      aria-pressed={isPicked}
                      onClick={() => onPick(isPicked ? null : job.snakemake_job_id)}
                    />
                  )
                })}
              </div>
            </div>
          )
        })}

        {width !== undefined && (
          <svg
            className="pointer-events-none absolute top-0 left-40 overflow-visible"
            width={width}
            height={rows.length * ROW_PX}
            aria-hidden="true"
          >
            {restEdges.map((e) => (
              <path
                key={e.key}
                d={e.d}
                fill="none"
                className={cn("stroke-muted-foreground", picked === null ? "opacity-50" : "opacity-15")}
                strokeWidth={1}
              />
            ))}
            {pickedEdges.map((e) => (
              <g key={e.key} className="fill-foreground stroke-foreground">
                <path d={e.d} fill="none" strokeWidth={1.5} />
                <circle cx={e.cx} cy={e.cy} r={2} stroke="none" />
              </g>
            ))}
          </svg>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-x-3.5 gap-y-1 pt-2.5 text-muted-foreground">
        <LegendItem swatch="h-1.5 w-2.5 rounded-xs bg-primary" label="completed" />
        <LegendItem swatch="h-1.5 w-2.5 rounded-xs bg-destructive" label="failed" />
        <LegendItem swatch="w-3.5 border-t border-muted-foreground/60" label="the input each job waited for last" />
        <LegendItem swatch="w-3.5 border-t-2 border-foreground" label="every input and output of the picked job" />
        <span className="ml-auto">click a row or a bar for its log</span>
      </div>
    </div>
  )
}

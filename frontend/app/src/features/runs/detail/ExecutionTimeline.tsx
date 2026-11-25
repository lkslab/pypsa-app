import type { RunJob } from "@/lib/api/types"
import { formatSeconds } from "@/lib/format"
import { useBoxSize } from "@/features/charts"
import { cn } from "@/lib/utils"
import { axisTicks, barGeometry, formatWildcards, type TimeDomain } from "./jobs-model"
import { lastInput, ms, neighbours, tickLabels, type TimelineRow } from "./timeline-model"

const ROW_PX = 24

// Status is never color alone: failed bars carry diagonal stripes, running bars pulse.
const FAILED_STRIPES =
  "repeating-linear-gradient(135deg, transparent 0 3px, var(--background) 3px 6px)"

const STATUS_BAR: Record<RunJob["status"], string> = {
  COMPLETED: "bg-primary",
  FAILED: "bg-destructive",
  RUNNING: "bg-info animate-pulse",
  // Never drawn: a QUEUED job has no started_at, so barGeometry returns null.
  QUEUED: "bg-muted",
}

interface ExecutionTimelineProps {
  rows: TimelineRow[]
  jobs: RunJob[]
  domain: TimeDomain
  now: number
  failure: { at: number; count: number } | null
  selectedJob: number | null
  selectedRow: number | null
  onPickJob(id: number): void
  onPickRow(depth: number): void
}

interface Point {
  x: number // percent of the time domain
  y: number // row index plus a half
}

/** A cubic from the producer's end to the consumer's start, with horizontal tangents. */
function curve(from: Point, to: Point): string {
  const mid = (from.x + to.x) / 2
  return `M ${from.x} ${from.y} C ${mid} ${from.y}, ${mid} ${to.y}, ${to.x} ${to.y}`
}

export function ExecutionTimeline({
  rows,
  jobs,
  domain,
  now,
  failure,
  selectedJob,
  selectedRow,
  onPickJob,
  onPickRow,
}: ExecutionTimelineProps) {
  const byId = new Map(jobs.map((job) => [job.snakemake_job_id, job]))
  const rowIndex = new Map<number, number>()
  rows.forEach((row, i) => row.jobs.forEach((job) => rowIndex.set(job.snakemake_job_id, i)))

  const pct = (t: number) => ((t - domain.start) / domain.span) * 100
  const startOf = (job: RunJob): Point | null => {
    const t = ms(job.started_at)
    const i = rowIndex.get(job.snakemake_job_id)
    return t === null || i === undefined ? null : { x: pct(t), y: i + 0.5 }
  }
  const endOf = (job: RunJob): Point | null => {
    const i = rowIndex.get(job.snakemake_job_id)
    if (!job.started_at || i === undefined) return null
    const t = job.finished_at ? ms(job.finished_at) : now
    return t === null ? null : { x: pct(t), y: i + 0.5 }
  }

  const picked = selectedJob === null ? null : (byId.get(selectedJob) ?? null)
  const near = picked ? neighbours(picked.snakemake_job_id, jobs) : null
  const full = new Set<number>(
    picked ? [picked.snakemake_job_id, ...near!.upstream, ...near!.downstream] : [],
  )

  // Each segment is a producer -> consumer pair; `consumer` is where the dot sits.
  const segments: { key: string; from: Point; to: Point; active: boolean }[] = []
  const dots: { key: string; point: Point }[] = []
  if (picked && near) {
    const pairs: [RunJob | undefined, RunJob | undefined][] = [
      ...near.upstream.map((id): [RunJob | undefined, RunJob | undefined] => [
        byId.get(id),
        picked,
      ]),
      ...near.downstream.map((id): [RunJob | undefined, RunJob | undefined] => [
        picked,
        byId.get(id),
      ]),
    ]
    for (const [producer, consumer] of pairs) {
      if (!producer || !consumer) continue
      const from = endOf(producer)
      const to = startOf(consumer)
      if (!from || !to) continue
      const key = `${producer.snakemake_job_id}-${consumer.snakemake_job_id}`
      segments.push({ key, from, to, active: true })
      dots.push({ key, point: to })
    }
  }
  const segmentKeys = new Set(segments.map((s) => s.key))
  for (const job of jobs) {
    const input = lastInput(job, byId)
    if (!input) continue
    const from = endOf(input)
    const to = startOf(job)
    if (!from || !to) continue
    const key = `${input.snakemake_job_id}-${job.snakemake_job_id}`
    if (!segmentKeys.has(key)) {
      segmentKeys.add(key)
      segments.push({ key, from, to, active: false })
    }
  }

  const [trackRef, trackSize] = useBoxSize()
  const failedPercent = failure ? pct(failure.at) : null
  const failureText = failure
    ? `${failure.count} failed from ${formatSeconds((failure.at - domain.start) / 1000)}`
    : ""
  const ticks = tickLabels(axisTicks(domain), failedPercent, trackSize?.width ?? 0, failureText)

  return (
    <div className="flex min-w-0">
      <div className="w-40 shrink-0">
        <div className="sticky top-0 z-10 h-6 bg-background" />
        {rows.map((row, index) => {
          const pressed =
            selectedRow === row.depth ||
            (picked !== null && rowIndex.get(picked.snakemake_job_id) === index)
          return (
            <button
              key={row.depth}
              type="button"
              aria-pressed={pressed}
              className={cn(
                "flex h-6 w-full items-center justify-between gap-2 px-2 text-left font-mono text-xs hover:bg-muted",
                pressed && "bg-muted font-medium",
              )}
              onClick={() => onPickRow(row.depth)}
            >
              <span className="truncate">{row.label}</span>
              <span className="text-muted-foreground">{row.count}</span>
            </button>
          )
        })}
      </div>
      <div ref={trackRef} className="relative mr-3 min-w-0 flex-1 border-l">
        <div className="sticky top-0 z-10 h-6 bg-background">
          {ticks.map((tick) => (
            <div
              key={tick.percent}
              className="absolute inset-y-0 border-l border-border/50"
              style={{ left: `${tick.percent}%` }}
            />
          ))}
          {ticks
            .filter((tick) => tick.showLabel)
            .map((tick) => (
              <span
                key={tick.percent}
                className="absolute top-0.5 pl-1 text-2xs whitespace-nowrap text-muted-foreground"
                style={{ left: `${tick.percent}%` }}
              >
                {tick.label}
              </span>
            ))}
          {failure && failedPercent !== null && (
            <span
              className={cn(
                "absolute top-0.5 text-2xs whitespace-nowrap text-destructive",
                failedPercent < 50 ? "pl-1" : "-translate-x-full pr-1",
              )}
              style={{ left: `${failedPercent}%` }}
            >
              {failureText}
            </span>
          )}
        </div>
        <div className="relative" style={{ height: rows.length * ROW_PX }}>
          {ticks.map((tick) => (
            <div
              key={tick.percent}
              className="absolute inset-y-0 border-l border-border/50"
              style={{ left: `${tick.percent}%` }}
            />
          ))}
          {failedPercent !== null && (
            <div
              className="absolute inset-y-0 border-l border-dashed border-destructive"
              style={{ left: `${failedPercent}%` }}
            />
          )}
          <svg
            className="pointer-events-none absolute inset-0 size-full overflow-visible"
            viewBox={`0 0 100 ${rows.length}`}
            preserveAspectRatio="none"
            aria-hidden
          >
            {segments.map((s) => (
              <path
                key={s.key}
                d={curve(s.from, s.to)}
                fill="none"
                stroke="currentColor"
                strokeWidth={1}
                vectorEffect="non-scaling-stroke"
                className={cn(
                  s.active ? "text-foreground" : "text-muted-foreground",
                  !s.active && picked && "opacity-20",
                  !s.active && !picked && "opacity-60",
                )}
              />
            ))}
          </svg>
          {dots.map((dot) => (
            <span
              key={dot.key}
              className="pointer-events-none absolute size-1.5 -translate-x-1/2 -translate-y-1/2 rounded-full bg-foreground"
              style={{ left: `${dot.point.x}%`, top: dot.point.y * ROW_PX }}
            />
          ))}
          {rows.map((row, i) =>
            row.jobs.map((job) => {
              const geometry = barGeometry(job, domain, now)
              if (!geometry) return null
              const label = [
                job.rule,
                formatWildcards(job.wildcards),
                `(job ${job.snakemake_job_id})`,
              ]
                .filter(Boolean)
                .join(" ")
              const labelWithStatus = `${label}, ${job.status.toLowerCase()}`
              const isSelected = job.snakemake_job_id === selectedJob
              return (
                <button
                  key={job.snakemake_job_id}
                  type="button"
                  className={cn(
                    "absolute h-4 min-w-1.5 rounded-xs",
                    STATUS_BAR[job.status],
                    picked && !full.has(job.snakemake_job_id) && "opacity-30",
                    isSelected && "ring-2 ring-inset ring-foreground",
                  )}
                  style={{
                    left: `${geometry.left}%`,
                    width: `${geometry.width}%`,
                    top: i * ROW_PX + 4,
                    backgroundImage: job.status === "FAILED" ? FAILED_STRIPES : undefined,
                  }}
                  title={labelWithStatus}
                  aria-label={labelWithStatus}
                  aria-pressed={isSelected}
                  onClick={() => onPickJob(job.snakemake_job_id)}
                />
              )
            }),
          )}
        </div>
      </div>
    </div>
  )
}

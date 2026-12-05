import type { ReactNode } from "react"
import type { RunJob } from "@/lib/api/types"
import { formatSeconds } from "@/lib/format"
import { useBoxSize } from "@/features/charts"
import { cn } from "@/lib/utils"
import { PEEK_HEIGHT_PX } from "./JobPeek"
import { RowHoverCard } from "./RowHoverCard"
import {
  assignLanes,
  axisTicks,
  barGeometry,
  formatWildcards,
  isCached,
  maxTicksFor,
  type TimeDomain,
} from "./timeline-model"
import { lastInput, ms, neighbours, tickLabels, type TimelineRow } from "./timeline-model"

const ROW_PX = 24
const HEADER_PX = 24 // the sticky axis header, h-6
const FAILURE_LINE_PX = 16 // the failure label's own line under the ticks, h-4
const BAR_PX = 16 // bar height; overlapping jobs split it into lanes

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

// A cached job keeps its status colour as an outline, with no fill.
const CACHED_BAR: Record<RunJob["status"], string> = {
  COMPLETED: "border border-primary bg-transparent",
  FAILED: "border border-destructive bg-transparent",
  RUNNING: "border border-info bg-transparent",
  QUEUED: "border border-muted-foreground bg-transparent",
}

interface ExecutionTimelineProps {
  rows: TimelineRow[]
  jobs: RunJob[]
  domain: TimeDomain
  now: number
  failure: { at: number; count: number } | null
  selectedJob: number | null
  selectedRow: number | null
  dimCached: boolean
  /** Rendered directly under the picked job's row, PEEK_HEIGHT_PX tall. */
  peek: ReactNode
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
  dimCached,
  peek,
  onPickJob,
  onPickRow,
}: ExecutionTimelineProps) {
  const byId = new Map(jobs.map((job) => [job.snakemake_job_id, job]))
  const rowIndex = new Map<number, number>()
  rows.forEach((row, i) => row.jobs.forEach((job) => rowIndex.set(job.snakemake_job_id, i)))

  const picked = selectedJob === null ? null : (byId.get(selectedJob) ?? null)
  const peekIndex = picked && peek ? (rowIndex.get(picked.snakemake_job_id) ?? null) : null
  const rowTop = (i: number) =>
    i * ROW_PX + (peekIndex !== null && i > peekIndex ? PEEK_HEIGHT_PX : 0)
  const chartHeight = rows.length * ROW_PX + (peekIndex !== null ? PEEK_HEIGHT_PX : 0)

  const pct = (t: number) => ((t - domain.start) / domain.span) * 100
  const startOf = (job: RunJob): Point | null => {
    const t = ms(job.started_at)
    const i = rowIndex.get(job.snakemake_job_id)
    return t === null || i === undefined ? null : { x: pct(t), y: rowTop(i) + ROW_PX / 2 }
  }
  const endOf = (job: RunJob): Point | null => {
    const i = rowIndex.get(job.snakemake_job_id)
    if (!job.started_at || i === undefined) return null
    const t = job.finished_at ? ms(job.finished_at) : now
    return t === null ? null : { x: pct(t), y: rowTop(i) + ROW_PX / 2 }
  }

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
  const trackPx = trackSize?.width ?? 0
  // The failure label has its own line below the ticks, so no tick label has to yield to it.
  const ticks = tickLabels(axisTicks(domain, maxTicksFor(trackPx)), null, trackPx)
  const headerPx = HEADER_PX + (failure ? FAILURE_LINE_PX : 0)
  const headerClass = failure ? "h-10" : "h-6"

  return (
    <div className="relative isolate flex min-w-0">
      {peekIndex !== null && (
        <div
          className="absolute inset-x-0 z-raised bg-background"
          style={{ top: headerPx + (peekIndex + 1) * ROW_PX, height: PEEK_HEIGHT_PX }}
        >
          {peek}
        </div>
      )}
      <div className="w-40 shrink-0">
        <div className={cn("sticky top-0 z-raised bg-background", headerClass)} />
        {rows.map((row, index) => {
          const pressed =
            selectedRow === row.depth ||
            (picked !== null && rowIndex.get(picked.snakemake_job_id) === index)
          return (
            <div key={row.depth}>
              <RowHoverCard row={row} now={now}>
                <button
                  type="button"
                  aria-pressed={pressed}
                  className={cn(
                    "flex h-6 w-full items-center justify-between gap-2 px-2 text-left font-mono text-xs hover:bg-muted focus-visible:-outline-offset-2",
                    pressed && "bg-muted font-medium",
                  )}
                  onClick={() => onPickRow(row.depth)}
                >
                  <span className="truncate">{row.label}</span>
                  <span className="text-muted-foreground">{row.count}</span>
                </button>
              </RowHoverCard>
              {index === peekIndex && <div style={{ height: PEEK_HEIGHT_PX }} />}
            </div>
          )
        })}
      </div>
      <div ref={trackRef} className="relative mr-3 min-w-0 flex-1 border-l">
        <div className={cn("sticky top-0 z-raised bg-background", headerClass)}>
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
                "absolute top-6 text-2xs whitespace-nowrap text-destructive",
                failedPercent < 50 ? "pl-1" : "-translate-x-full pr-1",
              )}
              style={{ left: `${failedPercent}%` }}
            >
              {failureText}
            </span>
          )}
        </div>
        <div className="relative" style={{ height: chartHeight }}>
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
            viewBox={`0 0 100 ${chartHeight}`}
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
              style={{ left: `${dot.point.x}%`, top: dot.point.y }}
            />
          ))}
          {rows.map((row, i) => {
            const { lanes, count: laneCount } = assignLanes(row.jobs, now)
            const barPx = BAR_PX / laneCount
            return row.jobs.map((job) => {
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
                    "absolute min-w-1.5 rounded-xs focus-visible:-outline-offset-2",
                    STATUS_BAR[job.status],
                    picked && !full.has(job.snakemake_job_id) && "opacity-30",
                    isCached(job) && CACHED_BAR[job.status],
                    dimCached && isCached(job) && "opacity-40",
                    isSelected && "ring-2 ring-inset ring-foreground",
                  )}
                  style={{
                    left: `${geometry.left}%`,
                    width: `${geometry.width}%`,
                    height: barPx,
                    top:
                      rowTop(i) +
                      (ROW_PX - BAR_PX) / 2 +
                      (lanes.get(job.snakemake_job_id) ?? 0) * barPx,
                    backgroundImage:
                      job.status === "FAILED" && !isCached(job) ? FAILED_STRIPES : undefined,
                  }}
                  title={labelWithStatus}
                  aria-label={labelWithStatus}
                  aria-pressed={isSelected}
                  onClick={() => onPickJob(job.snakemake_job_id)}
                />
              )
            })
          })}
        </div>
      </div>
    </div>
  )
}

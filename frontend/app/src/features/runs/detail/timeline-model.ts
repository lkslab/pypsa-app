import type { BadgeVariant } from "@/components/ui/badge-variants"
import type { JobEdge, RuleAggregate, RunJob } from "@/lib/api/types"
import { parseServerDate } from "@/lib/format"
import { encodeUrlPath } from "@/lib/url-path"

export interface TimelineRow {
  depth: number
  label: string
  count: number
  jobs: RunJob[]
}

export const ms = (iso: string | null | undefined): number | null =>
  iso ? parseServerDate(iso).getTime() : null

export interface TimeDomain {
  start: number
  end: number
  span: number
} // epoch ms, span >= 1000

const MIN_SPAN_MS = 1000

/** The chart's time axis: first start to last finish (to `now` while a job runs), at least one second wide. */
export function timeDomain(jobs: RunJob[], now: number): TimeDomain {
  const starts = jobs.map((job) => ms(job.started_at)).filter((t): t is number => t !== null)
  if (starts.length === 0) return { start: now, end: now + MIN_SPAN_MS, span: MIN_SPAN_MS }
  const finishes = jobs.map((job) => ms(job.finished_at)).filter((t): t is number => t !== null)
  const anyRunning = jobs.some((job) => job.status === "RUNNING")
  const start = Math.min(...starts)
  const rawEnd = anyRunning ? now : finishes.length > 0 ? Math.max(...finishes) : now
  const end = Math.max(rawEnd, start + MIN_SPAN_MS)
  return { start, end, span: end - start }
}

export const isCached = (job: RunJob): boolean => job.cache === "HIT"

export interface RowAggregate {
  jobs: number
  cached: number
  failed: number
  wallMaxSeconds: number | null
  peakRssMb: number | null
  rules: number
}

/** The hover-card facts of one timeline row. */
export function rowAggregate(row: TimelineRow, now = Date.now()): RowAggregate {
  let wallMax: number | null = null
  let peak: number | null = null
  for (const job of row.jobs) {
    const wall = jobDuration(job, now)
    if (wall !== null && (wallMax === null || wall > wallMax)) wallMax = wall
    const rss = job.max_rss_mb
    if (typeof rss === "number" && (peak === null || rss > peak)) peak = rss
  }
  return {
    jobs: row.jobs.length,
    cached: row.jobs.filter(isCached).length,
    failed: row.jobs.filter((job) => job.status === "FAILED").length,
    wallMaxSeconds: wallMax,
    peakRssMb: peak,
    rules: new Set(row.jobs.map((job) => job.rule)).size,
  }
}

/** The edge to the upstream job that finished last, with the file it joins on. */
export function jobInputEdge(job: RunJob, byId: Map<number, RunJob>): JobEdge | null {
  const last = lastInput(job, byId)
  if (!last) return null
  return job.upstream_edges?.find((edge) => edge.job === last.snakemake_job_id) ?? null
}

/** Each job's depth: the longest upstream chain behind it, 0 without upstream. */
export function jobDepths(jobs: RunJob[]): Map<number, number> {
  const byId = new Map(jobs.map((job) => [job.snakemake_job_id, job]))
  const depths = new Map<number, number>()
  const visiting = new Set<number>()
  const depthOf = (id: number): number => {
    const known = depths.get(id)
    if (known !== undefined) return known
    if (visiting.has(id)) return 0
    visiting.add(id)
    let depth = 0
    for (const up of byId.get(id)?.upstream ?? []) {
      if (byId.has(up)) depth = Math.max(depth, depthOf(up) + 1)
    }
    visiting.delete(id)
    depths.set(id, depth)
    return depth
  }
  for (const job of jobs) depthOf(job.snakemake_job_id)
  return depths
}

/** Outputs no job of the run takes as input, grouped by depth, deepest stage first. */
export function producedFiles(
  jobs: RunJob[],
): { depth: number; paths: { path: string; producer: number }[] }[] {
  const consumed = new Set(jobs.flatMap((job) => job.inputs ?? []))
  const depths = jobDepths(jobs)
  const byDepth = new Map<number, { path: string; producer: number }[]>()
  for (const job of jobs) {
    const depth = depths.get(job.snakemake_job_id) ?? 0
    for (const path of job.outputs ?? []) {
      if (consumed.has(path)) continue
      const list = byDepth.get(depth) ?? []
      list.push({ path, producer: job.snakemake_job_id })
      byDepth.set(depth, list)
    }
  }
  return [...byDepth.entries()]
    .sort(([a], [b]) => b - a)
    .map(([depth, paths]) => ({ depth, paths }))
}

function commonPrefix(names: string[]): string {
  return names.reduce((prefix, name) => {
    let i = 0
    while (i < prefix.length && prefix[i] === name[i]) i++
    return prefix.slice(0, i)
  })
}

/** A row's label: its dominant rule, else the rules' common prefix as `retrieve_*`, else the most frequent rule. */
export function rowLabel(rules: string[]): string {
  if (rules.length === 0) return ""
  const counts = new Map<string, number>()
  for (const rule of rules) counts.set(rule, (counts.get(rule) ?? 0) + 1)
  let top = rules[0]!
  for (const [rule, n] of counts) if (n > counts.get(top)!) top = rule
  if (counts.get(top)! * 2 >= rules.length) return top
  const prefix = commonPrefix(rules)
  const cut = prefix.slice(0, prefix.lastIndexOf("_") + 1)
  return cut ? `${cut}*` : top
}

/** One row per depth in depth order; within a row, jobs in start order (never started last). */
export function buildRows(jobs: RunJob[]): TimelineRow[] {
  const depths = jobDepths(jobs)
  const byDepth = new Map<number, RunJob[]>()
  for (const job of jobs) {
    const depth = depths.get(job.snakemake_job_id) ?? 0
    const row = byDepth.get(depth)
    if (row) row.push(job)
    else byDepth.set(depth, [job])
  }
  const start = (job: RunJob) => ms(job.started_at) ?? Number.POSITIVE_INFINITY
  return [...byDepth.entries()]
    .sort(([a], [b]) => a - b)
    .map(([depth, rowJobs]) => {
      const sorted = [...rowJobs].sort(
        (a, b) => start(a) - start(b) || a.snakemake_job_id - b.snakemake_job_id,
      )
      return {
        depth,
        label: rowLabel(sorted.map((job) => job.rule)),
        count: sorted.length,
        jobs: sorted,
      }
    })
}

/**
 * Greedy lane per job so jobs overlapping in time never share a lane. Jobs without a start get no lane.
 * Pass the jobs in start order (as `buildRows` returns them).
 */
export function assignLanes(
  jobs: RunJob[],
  now: number,
): { lanes: Map<number, number>; count: number } {
  const lanes = new Map<number, number>()
  const laneEnds: number[] = []
  for (const job of jobs) {
    const start = ms(job.started_at)
    if (start === null) continue
    const end = Math.max(job.finished_at ? (ms(job.finished_at) ?? now) : now, start)
    let lane = laneEnds.findIndex((laneEnd) => laneEnd <= start)
    if (lane === -1) lane = laneEnds.length
    laneEnds[lane] = end
    lanes.set(job.snakemake_job_id, lane)
  }
  return { lanes, count: Math.max(1, laneEnds.length) }
}

/** The upstream present in the run that finished last; the first present one when none has finished. */
export function lastInput(job: RunJob, byId: Map<number, RunJob>): RunJob | null {
  let last: RunJob | null = null
  let lastAt: number | null = null
  for (const id of job.upstream ?? []) {
    const up = byId.get(id)
    if (!up) continue
    const at = ms(up.finished_at)
    if (last === null || (at !== null && (lastAt === null || at > lastAt))) {
      last = up
      lastAt = at
    }
  }
  return last
}

export function neighbours(
  jobId: number,
  jobs: RunJob[],
): { upstream: number[]; downstream: number[] } {
  const upstream = jobs.find((job) => job.snakemake_job_id === jobId)?.upstream ?? []
  const downstream = jobs
    .filter((job) => job.upstream?.includes(jobId))
    .map((job) => job.snakemake_job_id)
  return { upstream: [...upstream], downstream }
}

/** The earliest failed finish (epoch ms) and the number of failed jobs. */
export function firstFailure(jobs: RunJob[]): { at: number; count: number } | null {
  const failed = jobs.filter((job) => job.status === "FAILED")
  if (failed.length === 0) return null
  const times = failed.map((job) => ms(job.finished_at)).filter((t): t is number => t !== null)
  if (times.length === 0) return null
  return { at: Math.min(...times), count: failed.length }
}

/** Approximate glyph width (px) of the 11px axis font. */
const GLYPH_PX = 6
/** Horizontal padding (px) the label spans carry (`pl-1` / `pr-1`). */
const LABEL_PAD_PX = 4
const LABEL_GAP_PX = 4

/**
 * Every tick keeps its guide line. Its label drops when its estimated pixel range overlaps the failure
 * label's (anchored at `failedPercent`, extending right below 50%, left from 50%), overlaps the last shown
 * tick label, or runs past the track.
 */
export function tickLabels(
  ticks: { percent: number; label: string }[],
  failedPercent: number | null,
  trackPx: number,
  failureText = "",
): { percent: number; label: string; showLabel: boolean }[] {
  const width = (text: string) => text.length * GLYPH_PX + LABEL_PAD_PX
  let failed: [number, number] | null = null
  if (failedPercent !== null) {
    const x = (failedPercent / 100) * trackPx
    const w = width(failureText)
    failed = failedPercent < 50 ? [x, x + w] : [x - w, x]
  }
  let lastEnd = -Infinity
  return ticks.map((tick) => {
    const start = (tick.percent / 100) * trackPx
    const end = start + width(tick.label)
    const show =
      end <= trackPx &&
      start >= lastEnd + LABEL_GAP_PX &&
      (failed === null || end + LABEL_GAP_PX <= failed[0] || start >= failed[1] + LABEL_GAP_PX)
    if (show) lastEnd = end
    return { ...tick, showLabel: show }
  })
}

export interface TaggedLine {
  n: number
  text: string
  job: number | null
  error: boolean
}

/** The lines of the given jobs; `null` is the Console scope, every line. */
export function scopeLines(tagged: TaggedLine[], jobIds: ReadonlySet<number> | null): TaggedLine[] {
  if (jobIds === null) return tagged
  return tagged.filter((l) => l.job !== null && jobIds.has(l.job))
}

export function jobDuration(job: RunJob, now: number): number | null {
  const start = ms(job.started_at)
  if (start === null) return null
  const end = job.finished_at ? ms(job.finished_at) : now
  return ((end ?? now) - start) / 1000
}

/** jobDuration for a one-off render (the failure banner), not a ticking display. */
export function jobDurationNow(job: RunJob): number | null {
  return jobDuration(job, Date.now())
}

export function barGeometry(
  job: RunJob,
  domain: TimeDomain,
  now: number,
): { left: number; width: number } | null {
  const start = ms(job.started_at)
  if (start === null) return null
  const end = job.finished_at ? (ms(job.finished_at) ?? now) : now
  const rawLeft = ((start - domain.start) / domain.span) * 100
  const rawWidth = ((end - start) / domain.span) * 100
  // Clamp to 0..100 so jobs outside the domain still draw.
  const left = Math.min(Math.max(rawLeft, 0), 99.5)
  const width = Math.min(Math.max(0.5, rawWidth), 100 - left)
  return { left, width }
}

export function requestedMb(job: RunJob): number | null {
  const memMb = job.resources?.mem_mb
  return typeof memMb === "number" ? memMb : null
}

export function peakMemory(rules: RuleAggregate[]): { rule: string; mb: number } | null {
  let best: { rule: string; mb: number } | null = null
  for (const rule of rules) {
    if (rule.peak_rss_mb === null || rule.peak_rss_mb === undefined) continue
    if (best === null || rule.peak_rss_mb > best.mb)
      best = { rule: rule.rule, mb: rule.peak_rss_mb }
  }
  return best
}

export function totalCpuSeconds(rules: RuleAggregate[]): number | null {
  const values = rules
    .map((rule) => rule.cpu_seconds)
    .filter((v): v is number => v !== null && v !== undefined)
  if (values.length === 0) return null
  return values.reduce((sum, v) => sum + v, 0)
}

/** A job's console log, served as text through the app's outputs endpoint. */
export function jobLogHref(runId: string, logPath: string): string {
  return `/api/v1/runs/${runId}/outputs/${encodeUrlPath(logPath)}?format=text`
}

/** "key=value" pairs, in the order the job reported them. Null when there are none. */
export function formatWildcards(
  wildcards: Record<string, unknown> | null | undefined,
): string | null {
  if (!wildcards) return null
  const entries = Object.entries(wildcards)
  if (entries.length === 0) return null
  return entries.map(([k, v]) => `${k}=${String(v)}`).join(", ")
}

interface AxisStep {
  seconds: number
  amount: number
  unit: string
}

const AXIS_STEPS: AxisStep[] = [
  { seconds: 1, amount: 1, unit: "s" },
  { seconds: 5, amount: 5, unit: "s" },
  { seconds: 10, amount: 10, unit: "s" },
  { seconds: 30, amount: 30, unit: "s" },
  { seconds: 60, amount: 1, unit: "min" },
  { seconds: 120, amount: 2, unit: "min" },
  { seconds: 300, amount: 5, unit: "min" },
  { seconds: 600, amount: 10, unit: "min" },
  { seconds: 900, amount: 15, unit: "min" },
  { seconds: 1800, amount: 30, unit: "min" },
  { seconds: 3600, amount: 1, unit: "h" },
  { seconds: 7200, amount: 2, unit: "h" },
  { seconds: 21600, amount: 6, unit: "h" },
  { seconds: 43200, amount: 12, unit: "h" },
  { seconds: 86400, amount: 24, unit: "h" },
]

const MAX_TICKS = 8

/** Pixels one tick label needs, with room around it. */
const TICK_SLOT_PX = 80

/** How many ticks a track of this pixel width carries: at least two intervals, at most MAX_TICKS. */
export function maxTicksFor(trackPx: number): number {
  return Math.min(MAX_TICKS, Math.max(2, Math.floor(trackPx / TICK_SLOT_PX)))
}

export function axisTicks(
  domain: TimeDomain,
  maxTicks = MAX_TICKS,
): { percent: number; label: string }[] {
  const spanSeconds = domain.span / 1000
  const step =
    AXIS_STEPS.find((candidate) => Math.floor(spanSeconds / candidate.seconds) <= maxTicks) ??
    AXIS_STEPS[AXIS_STEPS.length - 1]!

  const ticks: { percent: number; label: string }[] = []
  const count = Math.floor(spanSeconds / step.seconds)
  for (let i = 0; i <= count; i++) {
    const percent = ((i * step.seconds * 1000) / domain.span) * 100
    ticks.push({ percent, label: `${i * step.amount} ${step.unit}` })
  }
  return ticks
}

const CAUSE_BADGES: Record<
  Exclude<NonNullable<RunJob["cause_class"]>, "unknown">,
  { label: string; variant: BadgeVariant }
> = {
  config: { label: "Config", variant: "warning" },
  "input-data": { label: "Input data", variant: "warning" },
  solver: { label: "Solver", variant: "destructive" },
  "resource-kill": { label: "Resource kill", variant: "destructive" },
  "external-transient": { label: "External outage", variant: "info" },
  "scheduler-infra": { label: "Scheduler", variant: "muted" },
}

/** The badge for a failed job's cause class; `unknown` and absent say nothing. */
export function causeClassBadge(
  cls: RunJob["cause_class"],
): { label: string; variant: BadgeVariant } | null {
  return (cls && cls !== "unknown" && CAUSE_BADGES[cls]) || null
}

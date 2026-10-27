import type { BadgeVariant } from "@/components/ui/badge-variants"
import type { RuleAggregate, RunJob, RunJobsResponse } from "@/lib/api/client"
import { parseServerDate } from "@/lib/format"
import { encodeUrlPath } from "@/lib/url-path"

export interface Lane {
  rule: string
  jobs: RunJob[] // in snakemake_job_id order
  aggregate: RuleAggregate // the backend row for the rule
  representative: RunJob // failed job if any, else the longest, else the first
}

export interface TimeDomain {
  start: number
  end: number
  span: number
} // epoch ms, span >= 1000

export interface JobsView {
  lanes: Lane[] // rules in first-start order, never-started rules last
  domain: TimeDomain
  failedAt: number | null // epoch ms of the earliest FAILED job's finished_at
}

const MIN_SPAN_MS = 1000

/** A job bar's fill by status; a cache hit draws hollow instead. */
export const STATUS_BAR: Record<RunJob["status"], string> = {
  COMPLETED: "bg-primary",
  FAILED: "bg-destructive",
  RUNNING: "bg-info animate-pulse",
  // Never drawn: a QUEUED job has no started_at, so barGeometry returns null.
  QUEUED: "bg-muted",
}


function toMs(iso: string | null | undefined): number | null {
  if (!iso) return null
  return parseServerDate(iso).getTime()
}

/** The longest job wins, ties keep the first one encountered. */
function longest(jobs: RunJob[], now: number): RunJob {
  let best = jobs[0]
  let bestDuration = jobDuration(best, now) ?? -1
  for (const job of jobs.slice(1)) {
    const duration = jobDuration(job, now) ?? -1
    if (duration > bestDuration) {
      best = job
      bestDuration = duration
    }
  }
  return best
}

function representativeOf(jobs: RunJob[], now: number): RunJob {
  const failed = jobs.find((job) => job.status === "FAILED")
  if (failed) return failed
  return longest(jobs, now)
}

export function buildJobsView(data: RunJobsResponse, now: number): JobsView {
  const startTimes = data.jobs.map((job) => toMs(job.started_at)).filter((ms): ms is number => ms !== null)
  const finishTimes = data.jobs.map((job) => toMs(job.finished_at)).filter((ms): ms is number => ms !== null)
  const anyRunning = data.jobs.some((job) => job.status === "RUNNING")

  let domain: TimeDomain
  if (startTimes.length === 0) {
    domain = { start: now, end: now + MIN_SPAN_MS, span: MIN_SPAN_MS }
  } else {
    const start = Math.min(...startTimes)
    const rawEnd = anyRunning ? now : finishTimes.length > 0 ? Math.max(...finishTimes) : now
    const end = Math.max(rawEnd, start + MIN_SPAN_MS)
    domain = { start, end, span: end - start }
  }

  const byRule = new Map<string, RunJob[]>()
  for (const job of data.jobs) {
    const jobs = byRule.get(job.rule)
    if (jobs) jobs.push(job)
    else byRule.set(job.rule, [job])
  }

  const aggregateByRule = new Map(data.rules.map((rule) => [rule.rule, rule]))

  const lanes: Lane[] = []
  for (const [rule, jobs] of byRule) {
    const ordered = [...jobs].sort((a, b) => a.snakemake_job_id - b.snakemake_job_id)
    const aggregate = aggregateByRule.get(rule) ?? {
      rule,
      jobs: ordered.length,
      completed: 0,
      failed: 0,
      cached: 0,
    }
    lanes.push({
      rule,
      jobs: ordered,
      aggregate,
      representative: representativeOf(ordered, now),
    })
  }

  const firstStart = (lane: Lane): number | null => {
    const times = lane.jobs.map((job) => toMs(job.started_at)).filter((ms): ms is number => ms !== null)
    return times.length > 0 ? Math.min(...times) : null
  }
  lanes.sort((a, b) => {
    const startA = firstStart(a)
    const startB = firstStart(b)
    if (startA === null && startB === null) return 0
    if (startA === null) return 1
    if (startB === null) return -1
    return startA - startB
  })

  const failedFinishTimes = data.jobs
    .filter((job) => job.status === "FAILED")
    .map((job) => toMs(job.finished_at))
    .filter((ms): ms is number => ms !== null)
  const failedAt = failedFinishTimes.length > 0 ? Math.min(...failedFinishTimes) : null

  return { lanes, domain, failedAt }
}

export function filterLanes(lanes: Lane[], query: string): Lane[] {
  const q = query.trim().toLowerCase()
  if (!q) return lanes
  return lanes.filter((lane) => {
    if (lane.rule.toLowerCase().includes(q)) return true
    return lane.jobs.some((job) => {
      const wildcards = job.wildcards
      if (!wildcards) return false
      return Object.values(wildcards).some((v) => String(v).toLowerCase().includes(q))
    })
  })
}

export function jobDuration(job: RunJob, now: number): number | null {
  const start = toMs(job.started_at)
  if (start === null) return null
  const end = job.finished_at ? toMs(job.finished_at) : now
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
  const start = toMs(job.started_at)
  if (start === null) return null
  const end = job.finished_at ? (toMs(job.finished_at) ?? now) : now
  const rawLeft = ((start - domain.start) / domain.span) * 100
  const rawWidth = ((end - start) / domain.span) * 100
  // A job that starts before the domain or runs past it (falling back to
  // `now`) must still draw within the 0 to 100 the caller renders against.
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
    if (best === null || rule.peak_rss_mb > best.mb) best = { rule: rule.rule, mb: rule.peak_rss_mb }
  }
  return best
}

export function totalCpuSeconds(rules: RuleAggregate[]): number | null {
  const values = rules.map((rule) => rule.cpu_seconds).filter((v): v is number => v !== null && v !== undefined)
  if (values.length === 0) return null
  return values.reduce((sum, v) => sum + v, 0)
}

/** A job's console log, served as text through the app's outputs endpoint. */
export function jobLogHref(runId: string, logPath: string): string {
  return `/api/v1/runs/${runId}/outputs/${encodeUrlPath(logPath)}?format=text`
}

/** "key=value" pairs, in the order the job reported them. Null when there are none. */
export function formatWildcards(wildcards: Record<string, unknown> | null | undefined): string | null {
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

export function axisTicks(domain: TimeDomain): { percent: number; label: string }[] {
  const spanSeconds = domain.span / 1000
  const step =
    AXIS_STEPS.find((candidate) => Math.floor(spanSeconds / candidate.seconds) <= MAX_TICKS) ??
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

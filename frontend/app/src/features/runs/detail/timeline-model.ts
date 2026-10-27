/**
 * The Logs tab's model (lkslab/pypsa-app#413): jobs laid out by their depth in
 * the dependency graph, the edges between them, and the console log split
 * back into the jobs that printed it.
 */
import type { RunJob } from "@/lib/api/client"
import { parseServerDate } from "@/lib/format"

/** What the log panel shows: one job's lines, one row's, or the whole console. */
export type LogScope = { job: number } | { depth: number } | { all: true }

/** What the Logs section keeps in its tab: the job whose edges are drawn, and the open log. */
export type ExecutionState = { picked: number | null; log: LogScope | null }

export const EXECUTION_REST: ExecutionState = { picked: null, log: null }

export interface TimelineRow {
  depth: number
  jobs: RunJob[] // in start order, never-started jobs last
  label: string // the dominant rule, or the rules' common prefix plus "*"
  sub: string // "depth 3" or "12 jobs · depth 3"
}

/**
 * Each job's depth: the longest chain of producers behind it, 0 for a job
 * whose inputs no job of the run makes. A cycle, which Snakemake never builds,
 * is cut where it closes rather than recursed into.
 */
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

const finishedMs = (job: RunJob): number =>
  job.finished_at ? parseServerDate(job.finished_at).getTime() : Number.NEGATIVE_INFINITY

/** The producer a job waited for last: the one among its inputs that finished latest. */
export function lastInput(job: RunJob, byId: Map<number, RunJob>): RunJob | null {
  let last: RunJob | null = null
  for (const id of job.upstream) {
    const up = byId.get(id)
    if (up && (last === null || finishedMs(up) > finishedMs(last))) last = up
  }
  return last
}

/** The jobs drawn next to a picked one: itself, its producers and its consumers. */
export function neighbours(picked: number, jobs: RunJob[]): Set<number> {
  const near = new Set([picked])
  for (const job of jobs) {
    if (job.snakemake_job_id === picked) job.upstream.forEach((id) => near.add(id))
    else if (job.upstream.includes(picked)) near.add(job.snakemake_job_id)
  }
  return near
}

const startedMs = (job: RunJob): number =>
  job.started_at ? parseServerDate(job.started_at).getTime() : Number.POSITIVE_INFINITY

function commonPrefix(names: string[]): string {
  return names.reduce((prefix, name) => {
    let i = 0
    while (i < prefix.length && prefix[i] === name[i]) i++
    return prefix.slice(0, i)
  })
}

/**
 * A row's label: its most common rule or, when no rule repeats, the prefix of
 * its largest family of rules (`retrieve_*` for a row of 40 retrieve rules and
 * four build ones).
 */
function rowLabel(jobs: RunJob[]): string {
  const counts = new Map<string, number>()
  for (const job of jobs) counts.set(job.rule, (counts.get(job.rule) ?? 0) + 1)
  const names = [...counts.keys()].sort((a, b) => counts.get(b)! - counts.get(a)! || a.localeCompare(b))
  const top = names[0] ?? ""
  if (counts.get(top) === 1 && names.length > 1) {
    const families = new Map<string, string[]>()
    for (const name of names) {
      const head = name.slice(0, name.indexOf("_") + 1) || name
      families.set(head, [...(families.get(head) ?? []), name])
    }
    const largest = [...families.values()].sort((a, b) => b.length - a.length || a[0]!.localeCompare(b[0]!))[0]!
    const prefix = commonPrefix(largest)
    if (largest.length > 1 && prefix.length >= 5) return `${prefix}*`
  }
  return top
}

/** One row per depth, from 0 down; depths are contiguous, since a job sits one below its deepest producer. */
export function timelineRows(jobs: RunJob[], depths: Map<number, number>): TimelineRow[] {
  const byDepth: RunJob[][] = []
  for (const job of jobs) {
    const depth = depths.get(job.snakemake_job_id) ?? 0
    ;(byDepth[depth] ??= []).push(job)
  }
  return Array.from(byDepth, (rowJobs = [], depth) => {
    const ordered = [...rowJobs].sort((a, b) => startedMs(a) - startedMs(b) || a.snakemake_job_id - b.snakemake_job_id)
    return {
      depth,
      jobs: ordered,
      label: rowLabel(ordered),
      sub: ordered.length === 1 ? `depth ${depth}` : `${ordered.length} jobs · depth ${depth}`,
    }
  })
}

const TIMESTAMP = /^\[\w{3} \w{3} +\d+ \d{2}:\d{2}:\d{2} \d{4}\]$/
// `rule X:`, `localrule X:`, `checkpoint X:` and `Error in rule X:` name their job a few lines down.
const BLOCK = /^((local)?(rule|checkpoint) \S+|Error in rule \S+):$/
const BLOCK_JOBID = /^\s+jobid: (\d+)$/
const JOB_MESSAGE = /^Job (\d+): /
const FINISHED = /^Finished job(?:id:)? (\d+)\b/
// The run's own closing lines; Snakemake repeats the failed jobs' error blocks between them.
const RUN_END = /^(Exiting because|WorkflowError|Complete log\(s\)|Shutting down, this might take some time)/

/**
 * The Snakemake job each console line belongs to, `null` for the run's own
 * lines. The console carries no job ids of its own, so this reads Snakemake's
 * blocks: a timestamp and a `rule X:` block belong to the `jobid: N` the block
 * names, `Job N: …` and `Finished jobid: N` name theirs directly, and any other
 * line belongs to the job before it. Lines before the first job and after a
 * closing line (`Exiting because …`, `WorkflowError:`) are the run's.
 */
export function tagLogLines(lines: readonly string[]): (number | null)[] {
  const tags: (number | null)[] = Array.from({ length: lines.length }, () => null)
  let current: number | null = null
  let pending: number[] = [] // lines waiting for the job they belong to
  let inBlock = false

  const settle = (job: number | null) => {
    for (const i of pending) tags[i] = job
    pending = []
    inBlock = false
  }

  lines.forEach((line, i) => {
    if (RUN_END.test(line)) {
      settle(current)
      current = null
      return
    }
    const named = JOB_MESSAGE.exec(line) ?? FINISHED.exec(line)
    if (named) {
      current = Number(named[1])
      settle(current)
      tags[i] = current
      return
    }
    if (inBlock) {
      pending.push(i)
      const jobid = BLOCK_JOBID.exec(line)
      if (jobid) {
        current = Number(jobid[1])
        settle(current)
      }
      return
    }
    if (BLOCK.test(line)) {
      pending.push(i)
      inBlock = true
      return
    }
    if (TIMESTAMP.test(line)) {
      settle(current)
      pending.push(i)
      return
    }
    if (pending.length > 0) {
      // A timestamp not followed by a block: it was the current job's after all.
      settle(current)
    }
    tags[i] = current
  })
  settle(current)
  return tags
}

/** Lines the log panel paints red: where a job or the run says it failed. */
export function isErrorLine(line: string): boolean {
  return /^(Error in rule|WorkflowError|Exiting because)/.test(line)
}

/** Which tick labels to draw: those that stay on the track and clear the failure label. Guide lines stay regardless. */
export function visibleTickLabels<T extends { x: number }>(
  ticks: T[],
  width: number,
  failLabel: { from: number; to: number } | null,
  labelWidth = 44,
): T[] {
  return ticks.filter((tick) => {
    if (tick.x + labelWidth > width) return false
    if (failLabel && tick.x + labelWidth > failLabel.from && tick.x < failLabel.to) return false
    return true
  })
}

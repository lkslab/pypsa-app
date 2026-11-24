import type { RunJob } from "@/lib/api/types"
import { parseServerDate } from "@/lib/format"

export interface TimelineRow {
  depth: number
  label: string
  count: number
  jobs: RunJob[]
}

export const ms = (iso: string | null | undefined): number | null =>
  iso ? parseServerDate(iso).getTime() : null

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

const BLOCK_OPEN = /^(?:(?:local)?rule \S+|checkpoint \S+|Error in rule \S+):$/
const ERROR_OPEN = /^Error in rule \S+:$/
const JOB_LINE = /^Job (\d+):/
const FINISHED_LINE = /^Finished jobid: (\d+)/
const JOBID_LINE = /^\s+jobid: (\d+)/

/** Tag each console line with its Snakemake job id (or null) by the block grammar; `n` counts from `firstLineNo`. */
export function tagLines(lines: readonly string[], firstLineNo = 1): TaggedLine[] {
  const out: TaggedLine[] = lines.map((text, i) => ({
    n: firstLineNo + i,
    text,
    job: null,
    error: false,
  }))
  let buffer: TaggedLine[] = []
  let blockJob: number | null = null
  let inBlock = false
  for (const line of out) {
    const indented = /^\s/.test(line.text)
    if (inBlock && indented) {
      line.error = buffer[0]!.error
      if (blockJob !== null) {
        line.job = blockJob
        continue
      }
      buffer.push(line)
      const id = JOBID_LINE.exec(line.text)
      if (id) {
        blockJob = Number(id[1])
        for (const l of buffer) l.job = blockJob
      }
      continue
    }
    inBlock = false
    buffer = []
    blockJob = null
    if (BLOCK_OPEN.test(line.text)) {
      inBlock = true
      line.error = ERROR_OPEN.test(line.text)
      buffer = [line]
      continue
    }
    const tagged = JOB_LINE.exec(line.text) ?? FINISHED_LINE.exec(line.text)
    if (tagged) line.job = Number(tagged[1])
  }
  return out
}

/** The lines of the given jobs; `null` is the Console scope, every line. */
export function scopeLines(tagged: TaggedLine[], jobIds: ReadonlySet<number> | null): TaggedLine[] {
  if (jobIds === null) return tagged
  return tagged.filter((l) => l.job !== null && jobIds.has(l.job))
}

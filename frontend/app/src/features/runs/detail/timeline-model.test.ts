import { describe, expect, it } from "vitest"
import type { RunJob } from "@/lib/api/types"
import {
  buildRows,
  firstFailure,
  jobDepths,
  lastInput,
  neighbours,
  rowLabel,
  scopeLines,
  tagLines,
  tickLabels,
} from "./timeline-model"

const T0 = Date.parse("2026-01-01T00:00:00Z")
const iso = (seconds: number | null) =>
  seconds === null ? null : new Date(T0 + seconds * 1000).toISOString()

function job(
  id: number,
  rule: string,
  upstream: number[],
  start: number | null,
  end: number | null,
  status: RunJob["status"] = "COMPLETED",
): RunJob {
  return {
    snakemake_job_id: id,
    rule,
    status,
    wildcards: {},
    started_at: iso(start),
    finished_at: iso(end),
    upstream,
  } as RunJob
}

// 1,2,3 retrieve_*; 4 build_a, 5 build_b (fan-in of 1,2); 6 join (fan-in of 4,5,3); 7..10 chain
const DAG: RunJob[] = [
  job(1, "retrieve_cutout", [], 0, 5),
  job(2, "retrieve_load", [], 0, 9),
  job(3, "retrieve_hydro", [], 0, 2),
  job(4, "build_a", [1], 10, 20),
  job(5, "build_b", [1, 2], 10, 30),
  job(6, "join", [4, 5, 3], 31, 40),
  job(7, "solve", [6], 41, 50),
  job(8, "plot", [7], 51, 55),
  job(9, "summary", [7, 99], 51, 60),
  job(10, "all", [8, 9], 61, 62),
]

describe("jobDepths", () => {
  it("is the longest upstream chain", () => {
    const d = jobDepths(DAG)
    expect([1, 2, 3, 4, 5, 6, 7, 8, 9, 10].map((id) => d.get(id))).toEqual([
      0, 0, 0, 1, 1, 2, 3, 4, 4, 5,
    ])
  })

  it("puts every job on row 0 without upstream data", () => {
    const flat = DAG.map(({ upstream: _dropped, ...rest }) => rest as RunJob)
    expect(new Set(jobDepths(flat).values())).toEqual(new Set([0]))
    expect(buildRows(flat)).toHaveLength(1)
  })

  it("survives a cycle", () => {
    const d = jobDepths([job(1, "a", [2], null, null), job(2, "b", [1], null, null)])
    expect(d.size).toBe(2)
  })
})

describe("buildRows", () => {
  it("groups by depth with label and count", () => {
    const rows = buildRows(DAG)
    expect(rows.map((r) => [r.depth, r.count])).toEqual([
      [0, 3],
      [1, 2],
      [2, 1],
      [3, 1],
      [4, 2],
      [5, 1],
    ])
    expect(rows[0]!.label).toBe("retrieve_*")
    expect(rows[2]!.label).toBe("join")
  })

  it("lets two overlapping jobs share a row", () => {
    const rows = buildRows([job(1, "a", [], 0, 10), job(2, "a", [], 5, 15)])
    expect(rows).toHaveLength(1)
    expect(rows[0]!.jobs.map((j) => j.snakemake_job_id)).toEqual([1, 2])
  })
})

describe("rowLabel", () => {
  it("picks a rule with at least half the jobs", () => {
    expect(rowLabel(["a", "a", "b", "c"])).toBe("a")
  })
  it("cuts the common prefix back to the last underscore", () => {
    expect(rowLabel(["retrieve_x", "retrieve_y", "retrieve_z"])).toBe("retrieve_*")
    expect(rowLabel(["build_a_1", "build_a_2", "build_b"])).toBe("build_*")
  })
  it("falls back to the most frequent rule, first seen on ties", () => {
    expect(rowLabel(["x", "y", "z", "y", "q"])).toBe("y")
    expect(rowLabel(["x", "y", "z"])).toBe("x")
  })
})

describe("lastInput and neighbours", () => {
  const byId = new Map(DAG.map((j) => [j.snakemake_job_id, j]))
  it("takes the upstream that finished last", () => {
    expect(lastInput(byId.get(6)!, byId)?.snakemake_job_id).toBe(5)
    expect(lastInput(byId.get(5)!, byId)?.snakemake_job_id).toBe(2)
  })
  it("ignores missing upstreams and null finishes", () => {
    expect(lastInput(byId.get(1)!, byId)).toBeNull()
    expect(lastInput(byId.get(9)!, byId)?.snakemake_job_id).toBe(7)
    const a = job(1, "a", [], 0, null, "RUNNING")
    const b = job(2, "b", [], 0, null, "RUNNING")
    const c = job(3, "c", [2, 1], null, null, "WAITING" as RunJob["status"])
    const m = new Map([a, b, c].map((j) => [j.snakemake_job_id, j]))
    expect(lastInput(c, m)?.snakemake_job_id).toBe(2)
  })
  it("lists upstream and downstream", () => {
    expect(neighbours(7, DAG)).toEqual({ upstream: [6], downstream: [8, 9] })
    expect(neighbours(1, DAG)).toEqual({ upstream: [], downstream: [4, 5] })
  })
})

describe("firstFailure", () => {
  it("is null without failures", () => {
    expect(firstFailure(DAG)).toBeNull()
  })
  it("reports the earliest failed finish and the failed count", () => {
    const jobs = [
      job(1, "a", [], 0, 10),
      job(2, "b", [1], 10, 40, "FAILED"),
      job(3, "c", [1], 10, 25, "FAILED"),
    ]
    expect(firstFailure(jobs)).toEqual({ at: T0 + 25_000, count: 2 })
  })
})

describe("tickLabels", () => {
  // 6px per glyph plus 4px padding: "0s" spans 16px, "25s" 22px.
  const ticks = [0, 25, 50, 75, 95].map((percent) => ({
    percent,
    label: `${percent}s`,
  }))
  const shown = (out: { showLabel: boolean }[]) => out.map((t) => t.showLabel)

  it("keeps every label that fits without a failure, except the one running off the track", () => {
    expect(shown(tickLabels(ticks, null, 1000))).toEqual([true, true, true, true, true])
    // 95% of 400 = 380, "95s" ends at 402 > 400
    expect(shown(tickLabels(ticks, null, 400))).toEqual([true, true, true, true, false])
  })
  it("hides labels overlapping a failure label anchored to its right (below 50%)", () => {
    // failure at 30% of 1000 = 300px, 20 chars -> [300, 424]; 25s [250, 272] clear, 50s [500..] clear
    expect(shown(tickLabels(ticks, 30, 1000, "x".repeat(20)))).toEqual([
      true,
      true,
      true,
      true,
      true,
    ])
    // 40 chars -> [300, 544]; 50s starts at 500 so it is hidden
    expect(shown(tickLabels(ticks, 30, 1000, "x".repeat(40)))).toEqual([
      true,
      true,
      false,
      true,
      true,
    ])
  })
  it("hides labels overlapping a failure label anchored to its left (from 50%)", () => {
    // failure at 80% of 1000 = 800px, 30 chars -> [616, 800]; 75s [750..] hidden, 50s ends 522 shown
    const out = tickLabels(ticks, 80, 1000, "x".repeat(30))
    expect(shown(out)).toEqual([true, true, true, false, true])
    expect(out.map((t) => t.percent)).toEqual([0, 25, 50, 75, 95])
  })
  it("hides a label that would touch the previously shown one", () => {
    // at 120px labels span [0,16] [30,52] [60,82] [90,112]; 95s starts at 114, inside the gap
    expect(shown(tickLabels(ticks, null, 120))).toEqual([true, true, true, true, false])
    // at 60px 25s starts at 15, inside 0s's [0,16] plus gap
    expect(shown(tickLabels(ticks, null, 60)).slice(0, 2)).toEqual([true, false])
  })
})

describe("tagLines", () => {
  const consoleLines = [
    "[Mon Jan 1 00:00:00 2026]", // 1 untagged
    "rule build:", // 2 -> 3
    "    input: a.nc", // 3 -> 3
    "    jobid: 3", // 4 -> 3
    "    resources: tmpdir=/tmp", // 5 -> 3
    "", // 6 closes
    "[Mon Jan 1 00:00:05 2026]", // 7 untagged
    "localrule all:", // 8 -> 1
    "    jobid: 1", // 9 -> 1
    "Job 7: Solving", // 10 -> 7
    "Finished jobid: 3 (Rule: build)", // 11 -> 3
    "[Mon Jan 1 00:00:09 2026]", // 12 untagged
    "Error in rule solve:", // 13 -> 7 error
    "    jobid: 7", // 14 -> 7 error
    "    output: r.nc", // 15 -> 7 error
    "Exiting because a job failed", // 16 untagged
    "rule orphan:", // 17 no jobid
    "    input: x", // 18 no jobid
    "tail", // 19 untagged
    "checkpoint split:", // 20 -> 9
    "    jobid: 9", // 21 -> 9
    "    output: d", // 22 -> 9
  ]

  it("tags each line by the block grammar", () => {
    const tagged = tagLines(consoleLines)
    expect(tagged.map((l) => l.job)).toEqual([
      null,
      3,
      3,
      3,
      3,
      null,
      null,
      1,
      1,
      7,
      3,
      null,
      7,
      7,
      7,
      null,
      null,
      null,
      null,
      9,
      9,
      9,
    ])
  })

  it("flags only the Error in rule block", () => {
    const errors = tagLines(consoleLines)
      .filter((l) => l.error)
      .map((l) => l.n)
    expect(errors).toEqual([13, 14, 15])
  })

  it("offsets n by firstLineNo and keeps the text", () => {
    const tagged = tagLines(consoleLines, 101)
    expect(tagged[0]).toEqual({
      n: 101,
      text: consoleLines[0],
      job: null,
      error: false,
    })
    expect(tagged[18]!.n).toBe(119)
  })

  it("scopes to a job set or everything for null", () => {
    const tagged = tagLines(consoleLines)
    expect(scopeLines(tagged, null)).toHaveLength(22)
    expect(scopeLines(tagged, new Set([3]))).toHaveLength(5)
    expect(scopeLines(tagged, new Set([3, 7])).map((l) => l.n)).toEqual([
      2, 3, 4, 5, 10, 11, 13, 14, 15,
    ])
    expect(scopeLines(tagged, new Set())).toEqual([])
  })
})

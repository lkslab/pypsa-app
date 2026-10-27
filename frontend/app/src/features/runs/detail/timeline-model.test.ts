import { describe, expect, it } from "vitest"
import type { RunJob } from "@/lib/api/client"
import { jobDepths, lastInput, neighbours, tagLogLines, timelineRows, visibleTickLabels } from "./timeline-model"

const job = (id: number, rule: string, upstream: number[] = [], fields: Partial<RunJob> = {}): RunJob => ({
  snakemake_job_id: id,
  rule,
  status: "COMPLETED",
  upstream,
  ...fields,
})

describe("jobDepths", () => {
  it("puts a job one below its deepest producer", () => {
    // A diamond 1 -> 2, 3 -> 4 with a shortcut 1 -> 4, then a chain 4 -> 5 -> 6.
    const jobs = [job(1, "a"), job(2, "b", [1]), job(3, "c", [2]), job(4, "d", [1, 3]), job(5, "e", [4]), job(6, "f", [5])]
    expect(Object.fromEntries(jobDepths(jobs))).toEqual({ 1: 0, 2: 1, 3: 2, 4: 3, 5: 4, 6: 5 })
  })

  it("ignores producers outside the run and does not loop on a cycle", () => {
    const depths = jobDepths([job(1, "a", [99]), job(2, "b", [3]), job(3, "c", [2])])
    expect(depths.get(1)).toBe(0)
    expect(depths.size).toBe(3)
  })
})

describe("lastInput", () => {
  it("is the producer that finished last", () => {
    const early = job(1, "a", [], { finished_at: "2026-01-01T00:00:10Z" })
    const late = job(2, "b", [], { finished_at: "2026-01-01T00:05:00Z" })
    const consumer = job(3, "c", [1, 2])
    const byId = new Map([early, late, consumer].map((j) => [j.snakemake_job_id, j]))
    expect(lastInput(consumer, byId)).toBe(late)
    expect(lastInput(early, byId)).toBeNull()
  })
})

describe("neighbours", () => {
  it("holds the picked job, its producers and its consumers", () => {
    const jobs = [job(1, "a"), job(2, "b", [1]), job(3, "c", [2]), job(4, "d")]
    expect([...neighbours(2, jobs)].sort()).toEqual([1, 2, 3])
  })
})

describe("timelineRows", () => {
  it("labels a row by its dominant rule and counts its jobs", () => {
    const jobs = [job(1, "solar"), job(2, "build_profile", [1]), job(3, "build_profile", [1]), job(4, "add", [1])]
    const rows = timelineRows(jobs, jobDepths(jobs))
    expect(rows.map((row) => [row.label, row.sub])).toEqual([
      ["solar", "depth 0"],
      ["build_profile", "3 jobs · depth 1"],
    ])
  })

  it("falls back to the prefix of the largest family of rules when none repeats", () => {
    const jobs = [
      job(1, "build_biomass_transport_costs"),
      job(2, "retrieve_cost_data"),
      job(3, "retrieve_jrc_ardeco"),
      job(4, "retrieve_ship_raster"),
    ]
    expect(timelineRows(jobs, jobDepths(jobs))[0]!.label).toBe("retrieve_*")
  })

  it("keeps the first rule when the prefix says nothing", () => {
    const jobs = [job(1, "base_network"), job(2, "build_shapes")]
    expect(timelineRows(jobs, jobDepths(jobs))[0]!.label).toBe("base_network")
  })

  it("orders a row's jobs by start, never-started last", () => {
    const jobs = [
      job(1, "a", [], { started_at: null }),
      job(2, "a", [], { started_at: "2026-01-01T00:00:05Z" }),
      job(3, "a", [], { started_at: "2026-01-01T00:00:01Z" }),
    ]
    expect(timelineRows(jobs, jobDepths(jobs))[0]!.jobs.map((j) => j.snakemake_job_id)).toEqual([3, 2, 1])
  })
})

describe("tagLogLines", () => {
  // Lifted from a real pypsa-eur console (2026-09-23), shortened.
  const lines = [
    "Using workflow specific profile profiles/default for setting default command line arguments.",
    "Job stats:",
    "",
    "[Wed Sep 23 13:10:12 2026]",
    "localrule retrieve_gem_cement_concrete_tracker:",
    "    output: data/gem_gcct/archive/july-2025/Global-Cement-and-Concrete-Tracker.xlsx",
    "    jobid: 106",
    "    resources: tmpdir=/tmp",
    "Select jobs to execute...",
    "[Wed Sep 23 13:10:19 2026]",
    "Finished jobid: 106 (Rule: retrieve_gem_cement_concrete_tracker)",
    "1 of 147 steps (1%) done",
    "[Wed Sep 23 13:10:20 2026]",
    "Job 15: Retrieving JRC ARDECO data",
    "Finished retrieval.",
    "[Wed Sep 23 13:45:42 2026]",
    "Error in rule compose_network:",
    "    message: None",
    "    jobid: 120",
    "    log: logs/tighter-co2/compose_network_2030.log (check log file(s) for error details)",
    "Exiting because a job execution failed. Look below for error messages",
    "[Wed Sep 23 13:45:42 2026]",
    "Error in rule compose_network:",
    "    jobid: 1",
    "    output: resources/reference/networks/composed_2030.nc",
    "Complete log(s): .snakemake/log/2026-09-23T131003.snakemake.log",
    "WorkflowError:",
    "At least one job did not complete successfully.",
  ]

  it("hands each line to the job whose block it sits in", () => {
    expect(tagLogLines(lines)).toEqual([
      null, null, null,
      106, 106, 106, 106, 106, 106,
      106, 106, 106,
      15, 15, 15,
      120, 120, 120, 120, 120,
      null,
      1, 1, 1, 1,
      null, null, null,
    ])
  })

  it("keeps a block's lines pending until its jobid, even at the end of the buffer", () => {
    expect(tagLogLines(["Job 4: x", "[Wed Sep 23 13:10:20 2026]", "rule solve:", "    input: a"])).toEqual([4, 4, 4, 4])
  })
})

describe("visibleTickLabels", () => {
  const ticks = [0, 100, 200, 300, 400].map((x) => ({ x }))

  it("drops labels running off the track or under the failure label", () => {
    expect(visibleTickLabels(ticks, 430, { from: 230, to: 300 }).map((t) => t.x)).toEqual([0, 100, 300])
  })
})

import { describe, expect, it } from "vitest"
import type { RunJob } from "@/lib/api/types"
import { RUN_JOBS } from "@/test/query-harness"
import {
  assignLanes,
  axisTicks,
  maxTicksFor,
  barGeometry,
  buildRows,
  causeClassBadge,
  firstFailure,
  formatWildcards,
  isCached,
  jobDepths,
  jobDuration,
  jobInputEdge,
  lastInput,
  neighbours,
  peakMemory,
  producedFiles,
  requestedMb,
  rowAggregate,
  rowLabel,
  scopeLines,
  tickLabels,
  timeDomain,
  totalCpuSeconds,
  type TaggedLine,
} from "./timeline-model"

const NOW = new Date("2026-01-01T00:05:00Z").getTime()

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

describe("scopeLines", () => {
  const tagged: TaggedLine[] = [
    { n: 1, text: "a", job: null, error: false },
    { n: 2, text: "rule build:", job: 3, error: false },
    { n: 3, text: "Error in rule solve:", job: 7, error: true },
    { n: 4, text: "tail", job: null, error: false },
  ]

  it("scopes to a job set or everything for null", () => {
    expect(scopeLines(tagged, null)).toHaveLength(4)
    expect(scopeLines(tagged, new Set([3, 7])).map((l) => l.n)).toEqual([2, 3])
    expect(scopeLines(tagged, new Set())).toEqual([])
  })
})

describe("rowAggregate", () => {
  it("counts cached, failed, wall max, peak memory and rules", () => {
    const jobs = [
      { ...job(1, "a", [], 0, 5), cache: "HIT", max_rss_mb: 10 },
      { ...job(2, "a", [], 0, 9, "FAILED"), max_rss_mb: 40 },
      { ...job(3, "b", [], 0, 2), max_rss_mb: null },
    ] as RunJob[]
    const agg = rowAggregate({ depth: 0, label: "a", count: 3, jobs }, NOW)
    expect(agg).toEqual({
      jobs: 3,
      cached: 1,
      failed: 1,
      wallMaxSeconds: 9,
      peakRssMb: 40,
      rules: 2,
    })
  })

  it("has null wall and memory when nothing started or reported", () => {
    const agg = rowAggregate({
      depth: 0,
      label: "a",
      count: 1,
      jobs: [job(1, "a", [], null, null, "QUEUED")],
    })
    expect(agg.wallMaxSeconds).toBeNull()
    expect(agg.peakRssMb).toBeNull()
  })
})

describe("isCached", () => {
  it("is true only for a cache hit", () => {
    expect(isCached({ cache: "HIT" } as RunJob)).toBe(true)
    expect(isCached({ cache: "STORED" } as RunJob)).toBe(false)
    expect(isCached({} as RunJob)).toBe(false)
  })
})

describe("jobInputEdge", () => {
  it("names the file joining the last finished producer", () => {
    const jobs = [
      job(1, "a", [], 0, 5),
      job(2, "b", [], 0, 9),
      {
        ...job(3, "c", [1, 2], 10, 20),
        upstream_edges: [
          { job: 1, path: "results/a.nc" },
          { job: 2, path: "results/b.nc" },
        ],
      } as RunJob,
    ]
    const byId = new Map(jobs.map((j) => [j.snakemake_job_id, j]))
    expect(jobInputEdge(byId.get(3)!, byId)).toEqual({ job: 2, path: "results/b.nc" })
  })

  it("is null without an upstream or an edge", () => {
    const solo = job(1, "a", [], 0, 5)
    expect(jobInputEdge(solo, new Map([[1, solo]]))).toBeNull()
    const noEdges = job(2, "b", [1], 6, 7)
    const byId = new Map([
      [1, solo],
      [2, noEdges],
    ])
    expect(jobInputEdge(noEdges, byId)).toBeNull()
  })
})

describe("timeDomain", () => {
  it("runs from the first start to the last finish", () => {
    const domain = timeDomain([job(1, "a", [], 0, 5), job(2, "b", [], 2, 9)], NOW)
    expect(domain).toEqual({ start: T0, end: T0 + 9000, span: 9000 })
  })

  it("is one second wide from now when nothing started", () => {
    expect(timeDomain([job(1, "a", [], null, null, "QUEUED")], NOW).span).toBe(1000)
  })

  it("ends at now while a job runs", () => {
    expect(timeDomain([job(1, "a", [], 0, null, "RUNNING")], NOW).end).toBe(NOW)
  })
})

describe("barGeometry", () => {
  it("spans the whole run at 0 to 100", () => {
    const job = {
      snakemake_job_id: 1,
      rule: "solve",
      status: "COMPLETED" as const,
      started_at: "2026-01-01T00:00:00Z",
      finished_at: "2026-01-01T00:00:10Z",
    }
    const domain = {
      start: new Date("2026-01-01T00:00:00Z").getTime(),
      end: new Date("2026-01-01T00:00:10Z").getTime(),
      span: 10_000,
    }
    expect(barGeometry(job, domain, NOW)).toEqual({ left: 0, width: 100 })
  })

  it("keeps a 0.5 minimum width for a one-second job in a long run", () => {
    const job = {
      snakemake_job_id: 1,
      rule: "solve",
      status: "COMPLETED" as const,
      started_at: "2026-01-01T00:00:00Z",
      finished_at: "2026-01-01T00:00:01Z",
    }
    const domain = {
      start: new Date("2026-01-01T00:00:00Z").getTime(),
      end: new Date("2026-01-01T01:00:00Z").getTime(),
      span: 3_600_000,
    }
    const geometry = barGeometry(job, domain, NOW)
    expect(geometry?.left).toBe(0)
    expect(geometry?.width).toBe(0.5)
  })

  it("ends a running job's bar at now", () => {
    const job = {
      snakemake_job_id: 1,
      rule: "solve",
      status: "RUNNING" as const,
      started_at: "2026-01-01T00:00:00Z",
      finished_at: null,
    }
    const domain = {
      start: new Date("2026-01-01T00:00:00Z").getTime(),
      end: NOW,
      span: NOW - new Date("2026-01-01T00:00:00Z").getTime(),
    }
    const geometry = barGeometry(job, domain, NOW)
    expect(geometry?.left).toBe(0)
    expect(geometry?.width).toBe(100)
  })

  it("returns null for a job without a started_at", () => {
    const job = { snakemake_job_id: 1, rule: "solve", status: "QUEUED" as const }
    const domain = { start: NOW, end: NOW + 1000, span: 1000 }
    expect(barGeometry(job, domain, NOW)).toBeNull()
  })

  it("caps a job ending after domain.end at the right edge", () => {
    const domainStart = new Date("2026-01-01T00:00:00Z").getTime()
    const domain = { start: domainStart, end: domainStart + 10_000, span: 10_000 }
    const job = {
      snakemake_job_id: 1,
      rule: "solve",
      status: "COMPLETED" as const,
      started_at: new Date(domainStart + 5_000).toISOString(),
      finished_at: new Date(domainStart + 20_000).toISOString(),
    }
    const geometry = barGeometry(job, domain, NOW)
    expect(geometry?.left).toBe(50)
    expect(geometry?.width).toBe(50)
    expect((geometry?.left ?? 0) + (geometry?.width ?? 0)).toBe(100)
  })

  it("clamps left to 0 for a job starting before domain.start", () => {
    const domainStart = new Date("2026-01-01T00:00:00Z").getTime()
    const domain = { start: domainStart, end: domainStart + 10_000, span: 10_000 }
    const job = {
      snakemake_job_id: 1,
      rule: "solve",
      status: "COMPLETED" as const,
      started_at: new Date(domainStart - 5_000).toISOString(),
      finished_at: new Date(domainStart + 5_000).toISOString(),
    }
    const geometry = barGeometry(job, domain, NOW)
    expect(geometry?.left).toBe(0)
  })
})

describe("jobDuration", () => {
  it("is null without a started_at", () => {
    const job = { snakemake_job_id: 1, rule: "solve", status: "QUEUED" as const }
    expect(jobDuration(job, NOW)).toBeNull()
  })

  it("measures a finished job", () => {
    const job = {
      snakemake_job_id: 1,
      rule: "solve",
      status: "COMPLETED" as const,
      started_at: "2026-01-01T00:00:00Z",
      finished_at: "2026-01-01T00:00:10Z",
    }
    expect(jobDuration(job, NOW)).toBe(10)
  })

  it("measures a running job against now", () => {
    const job = {
      snakemake_job_id: 1,
      rule: "solve",
      status: "RUNNING" as const,
      started_at: new Date(NOW - 5000).toISOString(),
      finished_at: null,
    }
    expect(jobDuration(job, NOW)).toBe(5)
  })
})

describe("requestedMb", () => {
  it("reads resources.mem_mb", () => {
    const job = {
      snakemake_job_id: 1,
      rule: "solve",
      status: "COMPLETED" as const,
      resources: { mem_mb: 2000 },
    }
    expect(requestedMb(job)).toBe(2000)
  })

  it("is null when absent or not a number", () => {
    expect(
      requestedMb({ snakemake_job_id: 1, rule: "solve", status: "COMPLETED" as const }),
    ).toBeNull()
    expect(
      requestedMb({
        snakemake_job_id: 1,
        rule: "solve",
        status: "COMPLETED" as const,
        resources: { mem_mb: "lots" },
      }),
    ).toBeNull()
  })
})

describe("peakMemory", () => {
  it("names the peaking rule", () => {
    expect(peakMemory(RUN_JOBS.rules)).toEqual({ rule: "per_sample", mb: 42 })
  })

  it("is null with no benchmarks", () => {
    expect(peakMemory([{ rule: "solve", jobs: 1, completed: 1, failed: 0, cached: 0 }])).toBeNull()
  })
})

describe("totalCpuSeconds", () => {
  it("sums non-null cpu seconds", () => {
    expect(totalCpuSeconds(RUN_JOBS.rules)).toBe(1)
  })

  it("is null with none", () => {
    expect(
      totalCpuSeconds([{ rule: "solve", jobs: 1, completed: 1, failed: 0, cached: 0 }]),
    ).toBeNull()
  })
})

describe("formatWildcards", () => {
  it("joins in reported order", () => {
    expect(formatWildcards({ region: "DE", year: 2030 })).toBe("region=DE, year=2030")
  })

  it("is null for empty or absent", () => {
    expect(formatWildcards({})).toBeNull()
    expect(formatWildcards(null)).toBeNull()
    expect(formatWildcards(undefined)).toBeNull()
  })
})

describe("axisTicks", () => {
  it("picks 5 minute steps for a 37 minute span", () => {
    const ticks = axisTicks({ start: 0, end: 37 * 60 * 1000, span: 37 * 60 * 1000 })
    expect(ticks[0]?.label).toBe("0 min")
    expect(ticks[1]?.label).toBe("5 min")
  })

  it("picks 5 second steps for a 40 second span", () => {
    const ticks = axisTicks({ start: 0, end: 40_000, span: 40_000 })
    expect(ticks[0]?.label).toBe("0 s")
    expect(ticks[1]?.label).toBe("5 s")
  })
})

describe("causeClassBadge", () => {
  it("maps every taxonomy value", () => {
    expect(causeClassBadge("config")).toEqual({ label: "Config", variant: "warning" })
    expect(causeClassBadge("input-data")).toEqual({ label: "Input data", variant: "warning" })
    expect(causeClassBadge("solver")).toEqual({ label: "Solver", variant: "destructive" })
    expect(causeClassBadge("resource-kill")).toEqual({
      label: "Resource kill",
      variant: "destructive",
    })
    expect(causeClassBadge("external-transient")).toEqual({
      label: "External outage",
      variant: "info",
    })
    expect(causeClassBadge("scheduler-infra")).toEqual({ label: "Scheduler", variant: "muted" })
  })

  it("has no badge for unknown, null or absent", () => {
    expect(causeClassBadge("unknown")).toBeNull()
    expect(causeClassBadge(null)).toBeNull()
    expect(causeClassBadge(undefined)).toBeNull()
  })
})

describe("producedFiles", () => {
  const withFiles = (
    id: number,
    rule: string,
    upstream: number[],
    inputs: string[],
    outputs: string[],
  ) => ({ ...job(id, rule, upstream, 0, 1), inputs, outputs }) as RunJob

  it("drops consumed outputs and groups by depth, deepest first", () => {
    const jobs = [
      withFiles(1, "a", [], [], ["a.nc", "mid.nc"]),
      withFiles(2, "b", [1], ["mid.nc"], ["z.nc"]),
    ]
    expect(producedFiles(jobs)).toEqual([
      { depth: 1, paths: [{ path: "z.nc", producer: 2 }] },
      { depth: 0, paths: [{ path: "a.nc", producer: 1 }] },
    ])
  })

  it("is empty without jobs", () => {
    expect(producedFiles([])).toEqual([])
  })
})

describe("assignLanes", () => {
  const at = (id: number, start: number, end: number) =>
    ({
      snakemake_job_id: id,
      started_at: new Date(1_700_000_000_000 + start * 1000).toISOString(),
      finished_at: new Date(1_700_000_000_000 + end * 1000).toISOString(),
    }) as unknown as RunJob

  it("stacks overlapping jobs into separate lanes and reuses a freed lane", () => {
    const { lanes, count } = assignLanes([at(1, 0, 10), at(2, 5, 15), at(3, 10, 20)], 0)
    expect(count).toBe(2)
    expect(lanes.get(1)).toBe(0)
    expect(lanes.get(2)).toBe(1)
    expect(lanes.get(3)).toBe(0)
  })
  it("uses one lane when nothing overlaps", () => {
    expect(assignLanes([at(1, 0, 5), at(2, 5, 9)], 0).count).toBe(1)
  })
})

describe("maxTicksFor", () => {
  it("keeps a few ticks on a narrow track and caps wide ones", () => {
    expect(maxTicksFor(150)).toBe(2)
    expect(axisTicks({ start: 0, end: 720_000, span: 720_000 }, maxTicksFor(150)).length).toBe(3)
    expect(maxTicksFor(5000)).toBe(8)
  })
})

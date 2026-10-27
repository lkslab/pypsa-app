import { describe, expect, it } from "vitest"
import type { RunJobsResponse } from "@/lib/api/client"
import { RUN_JOBS } from "@/test/query-harness"
import {
  axisTicks,
  barGeometry,
  buildJobsView,
  causeClassBadge,
  filterLanes,
  formatWildcards,
  jobDuration,
  peakMemory,
  requestedMb,
  totalCpuSeconds,
} from "./jobs-model"

const NOW = new Date("2026-01-01T00:05:00Z").getTime()

describe("buildJobsView", () => {
  it("orders lanes by first start, never-started rules last", () => {
    const view = buildJobsView(RUN_JOBS, NOW)
    expect(view.lanes.map((lane) => lane.rule)).toEqual(["per_sample", "write_output"])
  })

  it("keeps jobs within a lane in snakemake_job_id order", () => {
    const view = buildJobsView(RUN_JOBS, NOW)
    const perSample = view.lanes.find((lane) => lane.rule === "per_sample")
    expect(perSample?.jobs.map((j) => j.snakemake_job_id)).toEqual([1, 2])
  })

  it("picks the failed job as representative, else the longest, else the first", () => {
    const view = buildJobsView(RUN_JOBS, NOW)
    const perSample = view.lanes.find((lane) => lane.rule === "per_sample")
    const writeOutput = view.lanes.find((lane) => lane.rule === "write_output")
    expect(perSample?.representative.snakemake_job_id).toBe(1)
    expect(writeOutput?.representative.snakemake_job_id).toBe(3)
  })

  it("carries the matching rule aggregate onto the lane", () => {
    const view = buildJobsView(RUN_JOBS, NOW)
    const perSample = view.lanes.find((lane) => lane.rule === "per_sample")
    expect(perSample?.aggregate.jobs).toBe(2)
  })

  it("spans from the earliest start to the latest finish", () => {
    const view = buildJobsView(RUN_JOBS, NOW)
    expect(view.domain.start).toBe(new Date("2026-01-01T00:00:00Z").getTime())
    expect(view.domain.end).toBe(new Date("2026-01-01T00:00:03Z").getTime())
  })

  it("records the earliest failed job's finish time", () => {
    const view = buildJobsView(RUN_JOBS, NOW)
    expect(view.failedAt).toBe(new Date("2026-01-01T00:00:03Z").getTime())
  })

  it("ends the domain at now while a job is still running", () => {
    const data: RunJobsResponse = {
      jobs: [
        {
          snakemake_job_id: 1, upstream: [],
          rule: "solve",
          status: "RUNNING",
          started_at: "2026-01-01T00:00:00Z",
          finished_at: null,
        },
      ],
      rules: [{ rule: "solve", jobs: 1, completed: 0, failed: 0, cached: 0 }],
      rulegraph: null,
    }
    const view = buildJobsView(data, NOW)
    expect(view.domain.end).toBe(NOW)
    expect(view.failedAt).toBeNull()
  })

  it("yields a null-geometry view when no job has started", () => {
    const data: RunJobsResponse = {
      jobs: [{ snakemake_job_id: 1, upstream: [], rule: "solve", status: "QUEUED" }],
      rules: [{ rule: "solve", jobs: 1, completed: 0, failed: 0, cached: 0 }],
      rulegraph: null,
    }
    const view = buildJobsView(data, NOW)
    expect(view.lanes).toHaveLength(1)
    expect(view.domain.span).toBe(1000)
    expect(view.domain.start).toBe(NOW)
  })

  it("keeps the domain span at least 1000ms", () => {
    const data: RunJobsResponse = {
      jobs: [
        {
          snakemake_job_id: 1, upstream: [],
          rule: "solve",
          status: "COMPLETED",
          started_at: "2026-01-01T00:00:00Z",
          finished_at: "2026-01-01T00:00:00Z",
        },
      ],
      rules: [{ rule: "solve", jobs: 1, completed: 1, failed: 0, cached: 0 }],
      rulegraph: null,
    }
    const view = buildJobsView(data, NOW)
    expect(view.domain.span).toBe(1000)
  })
})

describe("filterLanes", () => {
  it("matches the rule name case-insensitively", () => {
    const view = buildJobsView(RUN_JOBS, NOW)
    expect(filterLanes(view.lanes, "PER_SAMPLE").map((l) => l.rule)).toEqual(["per_sample"])
  })

  it("matches a wildcard value case-insensitively", () => {
    const view = buildJobsView(RUN_JOBS, NOW)
    expect(filterLanes(view.lanes, "a").map((l) => l.rule)).toEqual(["per_sample"])
  })

  it("returns every lane for an empty query", () => {
    const view = buildJobsView(RUN_JOBS, NOW)
    expect(filterLanes(view.lanes, "")).toHaveLength(view.lanes.length)
  })

  it("returns no lanes when nothing matches", () => {
    const view = buildJobsView(RUN_JOBS, NOW)
    expect(filterLanes(view.lanes, "nope")).toEqual([])
  })
})

describe("barGeometry", () => {
  it("spans the whole run at 0 to 100", () => {
    const job = {
      snakemake_job_id: 1, upstream: [],
      rule: "solve",
      status: "COMPLETED" as const,
      started_at: "2026-01-01T00:00:00Z",
      finished_at: "2026-01-01T00:00:10Z",
    }
    const domain = { start: new Date("2026-01-01T00:00:00Z").getTime(), end: new Date("2026-01-01T00:00:10Z").getTime(), span: 10_000 }
    expect(barGeometry(job, domain, NOW)).toEqual({ left: 0, width: 100 })
  })

  it("keeps a 0.5 minimum width for a one-second job in a long run", () => {
    const job = {
      snakemake_job_id: 1, upstream: [],
      rule: "solve",
      status: "COMPLETED" as const,
      started_at: "2026-01-01T00:00:00Z",
      finished_at: "2026-01-01T00:00:01Z",
    }
    const domain = { start: new Date("2026-01-01T00:00:00Z").getTime(), end: new Date("2026-01-01T01:00:00Z").getTime(), span: 3_600_000 }
    const geometry = barGeometry(job, domain, NOW)
    expect(geometry?.left).toBe(0)
    expect(geometry?.width).toBe(0.5)
  })

  it("ends a running job's bar at now", () => {
    const job = {
      snakemake_job_id: 1, upstream: [],
      rule: "solve",
      status: "RUNNING" as const,
      started_at: "2026-01-01T00:00:00Z",
      finished_at: null,
    }
    const domain = { start: new Date("2026-01-01T00:00:00Z").getTime(), end: NOW, span: NOW - new Date("2026-01-01T00:00:00Z").getTime() }
    const geometry = barGeometry(job, domain, NOW)
    expect(geometry?.left).toBe(0)
    expect(geometry?.width).toBe(100)
  })

  it("returns null for a job without a started_at", () => {
    const job = { snakemake_job_id: 1, upstream: [], rule: "solve", status: "QUEUED" as const }
    const domain = { start: NOW, end: NOW + 1000, span: 1000 }
    expect(barGeometry(job, domain, NOW)).toBeNull()
  })

  it("caps a job ending after domain.end at the right edge", () => {
    const domainStart = new Date("2026-01-01T00:00:00Z").getTime()
    const domain = { start: domainStart, end: domainStart + 10_000, span: 10_000 }
    const job = {
      snakemake_job_id: 1, upstream: [],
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
      snakemake_job_id: 1, upstream: [],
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
    const job = { snakemake_job_id: 1, upstream: [], rule: "solve", status: "QUEUED" as const }
    expect(jobDuration(job, NOW)).toBeNull()
  })

  it("measures a finished job", () => {
    const job = {
      snakemake_job_id: 1, upstream: [],
      rule: "solve",
      status: "COMPLETED" as const,
      started_at: "2026-01-01T00:00:00Z",
      finished_at: "2026-01-01T00:00:10Z",
    }
    expect(jobDuration(job, NOW)).toBe(10)
  })

  it("measures a running job against now", () => {
    const job = {
      snakemake_job_id: 1, upstream: [],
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
    const job = { snakemake_job_id: 1, upstream: [], rule: "solve", status: "COMPLETED" as const, resources: { mem_mb: 2000 } }
    expect(requestedMb(job)).toBe(2000)
  })

  it("is null when absent or not a number", () => {
    expect(requestedMb({ snakemake_job_id: 1, upstream: [], rule: "solve", status: "COMPLETED" as const })).toBeNull()
    expect(
      requestedMb({
        snakemake_job_id: 1, upstream: [],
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
    expect(totalCpuSeconds([{ rule: "solve", jobs: 1, completed: 1, failed: 0, cached: 0 }])).toBeNull()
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
    expect(causeClassBadge("resource-kill")).toEqual({ label: "Resource kill", variant: "destructive" })
    expect(causeClassBadge("external-transient")).toEqual({ label: "External outage", variant: "info" })
    expect(causeClassBadge("scheduler-infra")).toEqual({ label: "Scheduler", variant: "muted" })
  })

  it("has no badge for unknown, null or absent", () => {
    expect(causeClassBadge("unknown")).toBeNull()
    expect(causeClassBadge(null)).toBeNull()
    expect(causeClassBadge(undefined)).toBeNull()
  })
})

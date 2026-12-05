/**
 * useAtItems is the @ picker's data layer. Three project-scoped lists are read
 * through the shared hooks, grouped run/network/report and filtered client-side;
 * a kind whose list failed drops out silently.
 */
import { waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it } from "vitest"
import { renderAppHook, stubFetch, type FetchStub } from "@/test/query-harness"
import type { NetworkEntry, ReportListItem, RunResponse } from "@/lib/api/types"
import { AT_PAGE, useAtItems } from "./at-items"

let http: FetchStub

const RUN: RunResponse = {
  id: "r1",
  project_id: "p1",
  effective_role: "editor",
  backend: { id: "b1", name: "local", is_active: true },
  configfile: "config/test/config.validator.yaml",
  workflow: "https://github.com/PyPSA/pypsa-eur",
  status: "COMPLETED",
  study_id: null,
  created_at: "2026-01-01T00:00:00Z",
  has_config_snapshot: false,
  cancelling: false,
  monitored: false,
  keep: [],
  cost: { amount: 0, currency: "EUR", unpriced: [] },
  cancelled_for_budget: false,
  core_seconds: null,
  work: { up_to_date: false, jobs_computed: 0, cache_hits: 0 },
}

const NETWORK: NetworkEntry = {
  path: "n1",
  name: "Base scenario",
  state: "ready",
  origin: "workflow",
  run_id: "r1",
}

const REPORT: ReportListItem = {
  id: "rep1",
  project_id: "p1",
  effective_role: "editor",
  name: "CO2 targets",
  slug: "overview",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
}

beforeEach(() => {
  http = stubFetch()
  http.route("/api/v1/runs/", {
    data: [RUN],
    meta: { total: 1, count: 1, offset: 0, limit: AT_PAGE },
  })
  http.route("/api/v1/projects/p1/networks", { data: [NETWORK] })
  http.route("/api/v1/reports/", [REPORT])
})

/** Mounts the hook and waits until every list the test routed non-empty has landed. */
async function atItems(query: string, expectedCount: number) {
  const { result } = renderAppHook(() => useAtItems("p1"), { stub: http })
  await waitFor(() => expect(result.current(query)).toHaveLength(expectedCount))
  return result.current(query)
}

describe("useAtItems", () => {
  it("filters reports by name and caps at AT_PAGE", async () => {
    const reports: ReportListItem[] = [
      { ...REPORT, id: "rep1", name: "CO2 targets" },
      { ...REPORT, id: "rep2", name: "Cost breakdown" },
      { ...REPORT, id: "rep3", name: "co2 summary" },
      { ...REPORT, id: "rep4", name: "CO2 overview" },
      { ...REPORT, id: "rep5", name: "CO2 appendix" },
      { ...REPORT, id: "rep6", name: "CO2 extra" },
      { ...REPORT, id: "rep7", name: "Unrelated" },
    ]
    http.route("/api/v1/reports/", reports)
    http.route("/api/v1/runs/", {
      data: [],
      meta: { total: 0, count: 0, offset: 0, limit: AT_PAGE },
    })
    http.route("/api/v1/projects/p1/networks", { data: [] })

    const items = await atItems("co2", AT_PAGE)
    expect(items.map((i) => i.id)).toEqual(["rep1", "rep3", "rep4", "rep5", "rep6"])
  })

  it("filters networks by name, ready only, and caps at AT_PAGE", async () => {
    const entries: NetworkEntry[] = [
      { path: "n1", name: "CO2 targets", state: "ready", origin: "workflow" },
      { path: "n2", name: "Cost breakdown", state: "ready", origin: "workflow" },
      { path: "n3", name: "co2 summary", state: "ready", origin: "workflow" },
      { path: "n4", name: "CO2 overview", state: "ready", origin: "workflow" },
      { path: "n5", name: "CO2 appendix", state: "ready", origin: "workflow" },
      { path: "n6", name: "CO2 extra", state: "ready", origin: "workflow" },
      // Still converting, so it has no record to cite yet, excluded regardless of name.
      { path: "n7", name: "CO2 converting", state: "converting", origin: "workflow" },
    ]
    http.route("/api/v1/projects/p1/networks", { data: entries })
    http.route("/api/v1/runs/", {
      data: [],
      meta: { total: 0, count: 0, offset: 0, limit: AT_PAGE },
    })
    http.route("/api/v1/reports/", [])

    const items = await atItems("co2", AT_PAGE)
    expect(items.map((i) => i.id)).toEqual(["n1", "n3", "n4", "n5", "n6"])
  })

  it("filters runs on their label and caps at AT_PAGE", async () => {
    const runs = Array.from({ length: 7 }, (_, i) => ({
      ...RUN,
      id: `r${i}`,
      configfile: i === 6 ? "config/other.yaml" : `config/co2-${i}.yaml`,
    }))
    http.route("/api/v1/runs/", { data: runs, meta: { total: 7, count: 7, offset: 0, limit: 500 } })
    http.route("/api/v1/projects/p1/networks", { data: [] })
    http.route("/api/v1/reports/", [])

    const items = await atItems("CO2", AT_PAGE)
    expect(items.map((i) => i.id)).toEqual(["r0", "r1", "r2", "r3", "r4"])
  })

  it("emits a network path as the plain id", async () => {
    const path = 'networks/50%"x\n.record'
    http.route("/api/v1/projects/p1/networks", {
      data: [{ path, name: "odd", state: "ready", origin: "upload" }],
    })
    const items = await atItems("odd", 1)
    expect(items[0].id).toBe(path)
  })

  it("returns items grouped run, network, report", async () => {
    const items = await atItems("", 3)
    expect(items.map((i) => i.kind)).toEqual(["run", "network", "report"])

    expect(items[0]).toEqual({
      kind: "run",
      id: "r1",
      label: "config/test/config.validator.yaml",
      meta: "Completed",
      status: "COMPLETED",
    })
    expect(items[1]).toEqual({
      kind: "network",
      id: "n1",
      label: "Base scenario",
      meta: "from run",
    })
    expect(items[2]).toEqual({
      kind: "report",
      id: "rep1",
      label: "CO2 targets",
      meta: expect.stringMatching(/ago$/),
    })
  })

  it("falls back to the run label when configfile is unset", async () => {
    http.route("/api/v1/runs/", {
      data: [{ ...RUN, configfile: null }],
      meta: { total: 1, count: 1, offset: 0, limit: AT_PAGE },
    })
    const items = await atItems("", 3)
    expect(items.find((i) => i.kind === "run")?.label).toBe("pypsa-eur")
  })

  it("labels an uploaded network without a source run", async () => {
    http.route("/api/v1/projects/p1/networks", { data: [{ ...NETWORK, run_id: null }] })
    const items = await atItems("", 3)
    expect(items.find((i) => i.kind === "network")?.meta).toBe("uploaded")
  })

  it("drops the network kind on a 500 but keeps runs and reports, without throwing", async () => {
    http.route("/api/v1/projects/p1/networks", { detail: "boom" }, 500)

    const items = await atItems("", 2)
    expect(items.map((i) => i.kind)).toEqual(["run", "report"])
  })
})

/**
 * fetchAtItems is the @ picker's data layer. Three project-scoped list
 * requests run in parallel, grouped run/network/report, and one failed
 * request drops just that kind.
 */
import { beforeEach, describe, expect, it, vi } from "vitest"
import { stubFetch, type FetchStub } from "@/test/query-harness"
import { api, type NetworkEntry, type ReportListItem, type RunResponse } from "@/lib/api/client"
import { decodeRefId } from "@/lib/network-path"
import { AT_PAGE, fetchAtItems } from "./at-items"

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
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
}

beforeEach(() => {
  http = stubFetch()
  http.route("/api/v1/runs/", { data: [RUN], meta: { total: 1, count: 1, offset: 0, limit: AT_PAGE } })
  http.route("/api/v1/projects/p1/networks", { data: [NETWORK] })
  http.route("/api/v1/reports/", [REPORT])
})

describe("fetchAtItems", () => {
  it("sends a project-only filter_q with no text node on a bare query", async () => {
    await fetchAtItems("p1", "")

    const runReq = http.requests.find((r) => r.path === "/api/v1/runs/")
    const wantFilter = JSON.stringify({ type: "in", field: "project", values: ["p1"] })
    expect(new URL(runReq!.url).searchParams.get("filter_q")).toBe(wantFilter)
  })

  it("adds a text node to runs' filter_q for a non-empty query, never to reports; the network listing takes no query at all", async () => {
    await fetchAtItems("p1", "co2")

    const runReq = http.requests.find((r) => r.path === "/api/v1/runs/")
    const netReq = http.requests.find((r) => r.path === "/api/v1/projects/p1/networks")
    const reportReq = http.requests.find((r) => r.path === "/api/v1/reports/")

    const runFilter = JSON.parse(new URL(runReq!.url).searchParams.get("filter_q")!)
    expect(runFilter).toEqual({
      type: "and",
      children: [
        { type: "text", value: "co2" },
        { type: "in", field: "project", values: ["p1"] },
      ],
    })

    // The listing has no server-side search, so the request carries no query
    // string at all; filtering by name happens client-side below.
    expect(new URL(netReq!.url).search).toBe("")

    const reportFilter = JSON.parse(new URL(reportReq!.url).searchParams.get("filter_q")!)
    expect(reportFilter).toEqual({ type: "in", field: "project", values: ["p1"] })
  })

  it("filters reports client-side by name and caps at AT_PAGE", async () => {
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
    http.route("/api/v1/runs/", { data: [], meta: { total: 0, count: 0, offset: 0, limit: AT_PAGE } })
    http.route("/api/v1/projects/p1/networks", { data: [] })

    const items = await fetchAtItems("p1", "co2")
    const reportItems = items.filter((i) => i.kind === "report")
    expect(reportItems).toHaveLength(AT_PAGE)
    expect(reportItems.map((i) => i.id)).toEqual(["rep1", "rep3", "rep4", "rep5", "rep6"])
  })

  it("filters networks client-side by name, ready only, and caps at AT_PAGE", async () => {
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
    http.route("/api/v1/runs/", { data: [], meta: { total: 0, count: 0, offset: 0, limit: AT_PAGE } })
    http.route("/api/v1/reports/", [])

    const items = await fetchAtItems("p1", "co2")
    const networkItems = items.filter((i) => i.kind === "network")
    expect(networkItems).toHaveLength(AT_PAGE)
    expect(networkItems.map((i) => i.id)).toEqual(["n1", "n3", "n4", "n5", "n6"])
  })

  it("encodes a network path's reserved characters the way the reading side decodes them", async () => {
    const path = 'networks/50%"x\n.record'
    http.route("/api/v1/projects/p1/networks", {
      data: [{ path, name: "odd", state: "ready", origin: "upload" }],
    })
    const items = await fetchAtItems("p1", "odd")
    const id = items.find((i) => i.kind === "network")?.id
    expect(id).toBe("networks/50%25%22x%0A.record")
    expect(decodeRefId(id!)).toBe(path)
  })

  it("returns items grouped run, network, report", async () => {
    const items = await fetchAtItems("p1", "")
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
    const items = await fetchAtItems("p1", "")
    expect(items.find((i) => i.kind === "run")?.label).toBe("pypsa-eur")
  })

  it("labels an uploaded network without a source run", async () => {
    http.route("/api/v1/projects/p1/networks", { data: [{ ...NETWORK, run_id: null }] })
    const items = await fetchAtItems("p1", "")
    expect(items.find((i) => i.kind === "network")?.meta).toBe("uploaded")
  })

  it("drops the network kind on a 500 but keeps runs and reports", async () => {
    http.route("/api/v1/projects/p1/networks", { detail: "boom" }, 500)

    const items = await fetchAtItems("p1", "")
    expect(items.map((i) => i.kind)).toEqual(["run", "report"])
  })

  it("warns naming the kind on a genuine failure", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {})
    http.route("/api/v1/projects/p1/networks", { detail: "boom" }, 500)

    await fetchAtItems("p1", "")

    expect(warn).toHaveBeenCalledTimes(1)
    expect(warn).toHaveBeenCalledWith(expect.stringContaining("network"), expect.anything())
    warn.mockRestore()
  })

  it("drops a kind silently, without warning, when its request is aborted", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {})
    vi.spyOn(api, "GET").mockImplementationOnce(() =>
      Promise.reject(new DOMException("The operation was aborted.", "AbortError")),
    )

    const items = await fetchAtItems("p1", "", new AbortController().signal)

    // The mocked rejection lands on the first `api.GET` call `fetchAtItems` makes (runs).
    expect(items.map((i) => i.kind)).toEqual(["network", "report"])
    expect(warn).not.toHaveBeenCalled()
    warn.mockRestore()
    vi.restoreAllMocks()
  })
})

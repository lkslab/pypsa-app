import { describe, expect, it } from "vitest"
import { waitFor } from "@testing-library/react"
import { renderAppHook, stubFetch } from "@/test/query-harness"
import type { RunJob } from "@/lib/api/types"
import { baseName, dirName, fileKind, useDataFiles } from "./data-card-model"

const NETWORKS = new Set(["results/networks/base.record"])

describe("fileKind", () => {
  it.each([
    ["results/networks/base.record", "network"],
    ["results/base.nc", "grid"],
    ["data/era5.zarr", "grid"],
    ["data/cutout.tif", "grid"],
    ["resources/shapes/regions.geojson", "geometry"],
    ["resources/geo/regions.gpkg", "geometry"],
    ["resources/shapes/regions.shp", "geometry"],
    ["resources/shapes/regions.parquet", "geometry"],
    ["resources/regions.geojson", "other"],
    ["results/costs.csv", "table"],
    ["results/costs.parquet", "table"],
    ["results/costs.xlsx", "table"],
    ["results/plot.png", "figure"],
    ["results/plot.svg", "figure"],
    ["results/plot.pdf", "figure"],
    ["results/plot.html", "figure"],
    ["logs/solve.log", "log"],
    ["config.yaml", "other"],
    ["RESULTS/PLOT.PNG", "figure"],
  ])("%s is %s", (path, kind) => {
    expect(fileKind(path, NETWORKS)).toBe(kind)
  })
})

describe("path parts", () => {
  it("splits directory and basename", () => {
    expect(dirName("a/b/c.nc")).toBe("a/b")
    expect(dirName("c.nc")).toBe("")
    expect(baseName("a/b/c.nc")).toBe("c.nc")
  })
})

const PID = "p1"
const dirListing = (path: string, entries: object[]) => ({
  path,
  entries,
  stale: false,
})
const entry = (path: string, over: object = {}) => ({
  name: baseName(path),
  path,
  kind: "file",
  state: "present",
  size: 10,
  ...over,
})
const job = (status: string, id: number, outputs: string[]) =>
  ({ snakemake_job_id: id, rule: "r", status, outputs }) as RunJob

describe("useDataFiles", () => {
  it("maps entry and producer to a state, one query per directory", async () => {
    const http = stubFetch()
    http.route(`/api/v1/projects/${PID}/networks`, { data: [] })
    http.route(`/api/v1/projects/${PID}/workdir`, (req) => {
      const dir = new URL(req.url, "http://x").searchParams.get("path")
      return dir === "a"
        ? dirListing("a", [
            entry("a/present.csv"),
            entry("a/filling.csv", {
              state: "filling",
              size: 100,
              bytes_done: 40,
              bytes_total: 100,
            }),
            entry("a/remote.csv", { state: "remote" }),
          ])
        : dirListing("b", [])
    })
    const jobs = [
      job("FAILED", 2, ["b/failed.csv"]),
      job("QUEUED", 3, ["b/queued.csv"]),
      job("RUNNING", 4, ["b/running.csv"]),
      job("COMPLETED", 5, ["b/done.csv"]),
    ]
    const paths = [
      "a/present.csv",
      "a/filling.csv",
      "a/remote.csv",
      "a/other.csv",
      "b/failed.csv",
      "b/queued.csv",
      "b/running.csv",
      "b/done.csv",
    ]
    const { result } = renderAppHook(() => useDataFiles(PID, paths, { jobs, live: false }), {
      stub: http,
    })
    await waitFor(() => expect(result.current[0].state).toBe("ready"))
    await waitFor(() =>
      expect(http.requests.filter((r) => r.path.endsWith("/workdir"))).toHaveLength(2),
    )
    expect(result.current.map((f) => f.state)).toEqual([
      "ready",
      "fetching",
      "remote",
      "missing",
      "not_produced",
      "not_produced",
      "not_produced",
      "missing",
    ])
    expect(result.current[1]).toMatchObject({ bytesDone: 40, bytesTotal: 100 })
    expect(result.current[4].producer).toBe(2)
  })

  it("keeps a never-finished producer pending only while the run is live", async () => {
    const http = stubFetch()
    http.route(`/api/v1/projects/${PID}/networks`, { data: [] })
    http.route(`/api/v1/projects/${PID}/workdir`, () => dirListing("b", []))
    const jobs = [job("QUEUED", 3, ["b/queued.csv"]), job("RUNNING", 4, ["b/running.csv"])]
    const paths = ["b/queued.csv", "b/running.csv"]
    const { result } = renderAppHook(() => useDataFiles(PID, paths, { jobs, live: true }), {
      stub: http,
    })
    await waitFor(() =>
      expect(http.requests.filter((r) => r.path.endsWith("/workdir"))).toHaveLength(1),
    )
    await waitFor(() => expect(result.current.map((f) => f.state)).toEqual(["pending", "pending"]))
  })
})

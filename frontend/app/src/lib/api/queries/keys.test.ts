/**
 * Every factory's output pinned to the literal array queries.ts used to write
 * inline. A key's shape changing silently breaks invalidation elsewhere, so
 * each shape is asserted once, in one place.
 */
import { hashKey } from "@tanstack/react-query"
import { describe, expect, it } from "vitest"
import type { ChartDefinition } from "@/lib/api/client"
import { keys } from "./keys"
import type { MapValuesKey } from "./networks"

describe("keys", () => {
  it("matches the literal array each factory replaces", () => {
    expect(keys.version()).toEqual(["version"])

    expect(keys.projectNetworks("p1")).toEqual(["project-networks", "p1"])
    expect(keys.networkData("p1", "a/b.record")).toEqual(["network-data", "p1", "a/b.record"])
    expect(keys.networkDetail("p1", "a/b.record")).toEqual(["network-data", "p1", "a/b.record", "detail"])
    expect(keys.projectNetworkData("p1")).toEqual(["network-data", "p1"])
    expect(keys.components("p1", "n1", "generators", { limit: 10 })).toEqual([
      "network-data",
      "p1",
      "n1",
      "components",
      "generators",
      { limit: 10 },
    ])
    expect(keys.mapGeo("p1", "n1", "AC")).toEqual(["network-data", "p1", "n1", "map-geo", "AC"])
    expect(keys.mapGeo("p1", "n1", undefined)).toEqual(["network-data", "p1", "n1", "map-geo", ""])

    expect(keys.mapSnapshots("p1", "n1")).toEqual(["network-data", "p1", "n1", "map-snapshots"])
    expect(keys.mapSources("p1", "n1", "AC")).toEqual(["network-data", "p1", "n1", "map-sources", "AC"])
    expect(keys.mapSources("p1", undefined, undefined)).toEqual(["network-data", "p1", undefined, "map-sources", ""])

  })

  it("keys map values on one params object under the network's prefix, hashed by sorted keys", () => {
    const params: MapValuesKey = {
      projectId: "p1",
      path: "n1",
      carrier: "AC",
      target: "bus",
      source: { ref: "s:optimal_capacity", kind: "statistic" },
      step: "D",
      window: { start: "a", end: "b" },
    }
    expect(keys.mapValues(params)).toEqual(["network-data", "p1", "n1", "map-values", params])
    const reordered: MapValuesKey = { window: { end: "b", start: "a" }, step: "D", source: { kind: "statistic", ref: "s:optimal_capacity" }, target: "bus", carrier: "AC", path: "n1", projectId: "p1" }
    expect(hashKey(keys.mapValues(reordered))).toBe(hashKey(keys.mapValues(params)))
    expect(hashKey(keys.mapValues({ ...params, step: "W" }))).not.toBe(hashKey(keys.mapValues(params)))
  })

  it("keys a chart render on the request body, hashed by sorted keys", () => {
    const a: ChartDefinition = { source: "sankey", form: "sankey", query: { threshold: 0.01 }, networks: ["a.record"] }
    const b: ChartDefinition = { networks: ["a.record"], query: { threshold: 0.01 }, form: "sankey", source: "sankey" }
    expect(keys.chartRender("p1", a)).toEqual(["chart-render", "p1", a])
    expect(keys.chartRender("p1", null)).toEqual(["chart-render", "p1", null])
    expect(hashKey(keys.chartRender("p1", a))).toBe(hashKey(keys.chartRender("p1", b)))
    expect(hashKey(keys.chartRender("p1", a))).not.toBe(hashKey(keys.chartRender("p1", { ...a, networks: ["b.record"] })))
  })
})

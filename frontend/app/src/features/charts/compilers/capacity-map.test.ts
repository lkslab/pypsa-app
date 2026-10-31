import { describe, expect, it } from "vitest"
import { carrierColor } from "@/lib/registry/carriers"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { compileChart } from "./index"
import { compileOptions, fixture, legendLabels, legendOf, objectItems, one, seriesOf } from "./test-fixtures"

describe("compileCapacityMap", () => {
  it("draws a pie per bus on the named basemap, framed on the buses", () => {
    const payload = fixture("capacity_map.capacity_map")
    if (payload.data.kind !== "geo") throw new Error("expected a map")
    const { option, height } = compileChart(payload, compileOptions(payload, false))
    const geo = one(option.geo, "geo")
    expect(geo.map).toBe("europe_countries")
    expect(geo.roam).toBe(false)
    expect(geo.itemStyle).toMatchObject({ areaColor: chartTheme(false).land, borderColor: chartTheme(false).landBorder, borderWidth: 0.5 })
    const lons = payload.data.pies.map((p) => p.lon)
    const lats = payload.data.pies.map((p) => p.lat)
    const [[west, north], [east, south]] = geo.boundingCoords ?? []
    expect(west).toBeLessThanOrEqual(Math.min(...lons) - 1.5)
    expect(east).toBeGreaterThanOrEqual(Math.max(...lons) + 1.5)
    expect(north).toBeGreaterThanOrEqual(Math.max(...lats) + 1)
    expect(south).toBeLessThanOrEqual(Math.min(...lats) - 1)
    const pies = seriesOf(option)
    expect(pies).toHaveLength(3)
    const totals = payload.data.pies.map((p) => p.slices.reduce((sum, s) => sum + s.value, 0))
    const largest = Math.max(...totals)
    pies.forEach((pie, i) => {
      if (pie.type !== "pie") throw new Error("expected a pie series")
      expect(pie.center).toEqual([payload.data.kind === "geo" ? payload.data.pies[i].lon : 0, payload.data.kind === "geo" ? payload.data.pies[i].lat : 0])
      expect(pie.radius).toBe(Math.round((6 + 22 * Math.sqrt(totals[i] / largest)) * 10) / 10)
      expect(pie.label?.show).toBe(false)
    })
    const [first] = pies
    if (first.type !== "pie") throw new Error("expected a pie series")
    expect(objectItems(first.data)[0].itemStyle?.color).toBe(carrierColor("gas", payload.carriers ?? {}, false))
    expect(legendLabels(legendOf(option))).toEqual(["Gas", "Wind"])
    expect(height).toBe(480 + 22)
    expect(geo.bottom).toBe(8 + 22)
  })

  it("compiles the scigrid map with a pie per bus and a legend of every carrier", () => {
    const payload = fixture("capacity_map.capacity_map.scigrid")
    const { option } = compileChart(payload, compileOptions(payload, true))
    expect(seriesOf(option)).toHaveLength(489)
    expect(legendLabels(legendOf(option)).length).toBe(15)
  })
})

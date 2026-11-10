import { describe, expect, it } from "vitest"
import { carrierColor } from "@/lib/registry/carriers"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { compileChart } from "./index"
import {
  compileOptions,
  fixture,
  legendLabels,
  legendOf,
  objectItems,
  one,
  seriesOf,
} from "./test-fixtures"

describe("compileCapacityMap", () => {
  it("draws a pie per bus on the named basemap, framed on the buses", () => {
    const payload = fixture("capacity_map.capacity_map")
    if (payload.data.kind !== "geo") throw new Error("expected a map")
    const { option, height } = compileChart(payload, compileOptions(payload, false))
    const geo = one(option.geo, "geo")
    expect(geo.map).toBe("europe_countries")
    expect(geo.roam).toBe(false)
    expect(geo.itemStyle).toMatchObject({
      areaColor: chartTheme(false).land,
      borderColor: chartTheme(false).landBorder,
      borderWidth: 0.5,
    })
    const lons = payload.data.pies.map((p) => p.lon)
    const lats = payload.data.pies.map((p) => p.lat)
    const [[west, north], [east, south]] = geo.boundingCoords ?? []
    expect(west).toBeLessThanOrEqual(Math.min(...lons) - 1.5)
    expect(east).toBeGreaterThanOrEqual(Math.max(...lons) + 1.5)
    expect(north).toBeGreaterThanOrEqual(Math.max(...lats) + 1)
    expect(south).toBeLessThanOrEqual(Math.min(...lats) - 1)
    const pies = seriesOf(option)
    expect(pies).toHaveLength(3)
    // area-true radii at a 28px cap over the fixture totals 2649.76, 4090.81 and 1533.60 MW
    pies.forEach((pie, i) => {
      if (pie.type !== "pie") throw new Error("expected a pie series")
      expect(pie.center).toEqual([
        payload.data.kind === "geo" ? payload.data.pies[i].lon : 0,
        payload.data.kind === "geo" ? payload.data.pies[i].lat : 0,
      ])
      expect(pie.radius).toBeCloseTo([22.535, 28, 17.144][i]!, 3)
      expect(pie.label?.show).toBe(false)
    })
    const [first] = pies
    if (first.type !== "pie") throw new Error("expected a pie series")
    expect(objectItems(first.data)[0].itemStyle?.color).toBe(
      carrierColor("gas", payload.carriers ?? {}, false),
    )
    expect(objectItems(first.data)[0].itemStyle).toMatchObject({
      borderColor: chartTheme(false).ink,
      borderWidth: 1.15,
    })
    expect(option.tooltip).toMatchObject({
      backgroundColor: chartTheme(false).surface,
      borderColor: chartTheme(false).steelLight,
    })
    expect(legendLabels(legendOf(option))).toEqual(["Gas", "Wind"])
    expect(height).toBe(480 + 21)
    expect(geo.bottom).toBe(8 + 21)
  })

  it("compiles the scigrid map with a pie per bus and a legend of every carrier", () => {
    const payload = fixture("capacity_map.capacity_map.scigrid")
    const { option } = compileChart(payload, compileOptions(payload, true))
    expect(seriesOf(option)).toHaveLength(489)
    expect(legendLabels(legendOf(option)).length).toBe(15)
  })
})

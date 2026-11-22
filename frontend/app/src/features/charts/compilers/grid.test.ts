import type { PiecewiseVisualMapComponentOption } from "echarts"
import { describe, expect, it } from "vitest"
import { colorRamp } from "@/components/map"
import { compileChart } from "./index"
import { compileOptions, fixture, one, seriesOf } from "./test-fixtures"
import type { ChartRenderResponse } from "@/lib/api/types"

type Query = Record<string, unknown>

/** The grid fixture with `query` merged over its own and `values` swapped when given. */
function gridWith(query: Query, values?: (number | null)[][]): ChartRenderResponse {
  const base = fixture("grid.cells")
  if (base.definition.source !== "grid" || base.data.kind !== "grid") throw new Error("not a grid")
  return {
    ...base,
    definition: { ...base.definition, query: { ...base.definition.query, ...query } },
    data: { ...base.data, values: values ?? base.data.values },
  } as ChartRenderResponse
}

function visualMapOf(payload: ChartRenderResponse) {
  const { option } = compileChart(payload, compileOptions(payload, false))
  return { option, map: one(option.visualMap, "visualMap") }
}

describe("compileGrid", () => {
  it("draws one custom series of cells on a geo frame of the bbox", () => {
    const payload = fixture("grid.cells")
    const { option } = compileChart(payload, compileOptions(payload, false))
    const [series] = seriesOf(option)
    expect(seriesOf(option)).toHaveLength(1)
    expect(series?.type).toBe("custom")
    expect(series?.data).toHaveLength(36)
    const geo = one(option.geo, "geo")
    expect(geo.roam).toBe(false)
    expect(geo.boundingCoords).toEqual([
      [6, 53],
      [12, 47],
    ])
    expect(geo.map).toBe("europe_countries")
  })

  it("registers an empty frame outside Europe and the context features when given", () => {
    const payload = fixture("grid.cells")
    const compiled = compileChart(payload, compileOptions(payload, false))
    expect(compiled.maps).toBeUndefined()
    const far = gridWith({})
    if (far.data.kind !== "grid") throw new Error("not a grid")
    far.data = { ...far.data, bbox: [100, -10, 110, 0] }
    const out = compileChart(far, compileOptions(far, false))
    expect(out.maps?.map((m) => m.key)).toEqual(["empty"])
    const ctx = {
      type: "Feature",
      properties: {},
      geometry: { type: "Point", coordinates: [8, 50] },
    }
    far.data = { ...far.data, context: [ctx] }
    const withCtx = compileChart(far, compileOptions(far, false))
    expect(withCtx.maps).toHaveLength(1)
    expect(withCtx.maps?.[0]?.key).toMatch(/^ctx-/)
    expect(one(withCtx.option.geo, "geo").map).toBe(withCtx.maps?.[0]?.key)
  })

  it("colours a positive field continuously with viridis and the unit in the legend", () => {
    const { map } = visualMapOf(fixture("grid.cells"))
    if (map.type !== "continuous") throw new Error("expected continuous")
    expect(map.inRange?.color).toEqual(colorRamp("viridis", 16))
    expect(map.min).toBeCloseTo(0.2304493976)
    expect(map.max).toBeCloseTo(0.5194769526)
  })

  it("omits a dimensionless unit from the scale labels and tooltip", () => {
    for (const [unit, shown] of [
      ["1", false],
      ["", false],
      ["EUR/kW", true],
    ] as const) {
      const payload = { ...gridWith({}), unit } as ChartRenderResponse
      const { option, map } = visualMapOf(payload)
      const format = (map.formatter as (v: number) => string)(0.5)
      expect(format.includes("EUR")).toBe(shown)
      const tip = (one(option.tooltip, "tooltip").formatter as (p: unknown) => string)({
        name: "",
        value: [0, 0, 0.5],
      })
      expect(tip.includes("EUR")).toBe(shown)
    }
  })

  it("switches to a symmetric rdbu domain once values cross zero", () => {
    const { map } = visualMapOf(
      gridWith({}, [
        [-3, 1],
        [2, null],
      ]),
    )
    if (map.type !== "continuous") throw new Error("expected continuous")
    expect(map.min).toBe(-3)
    expect(map.max).toBe(3)
    expect(map.inRange?.color).toEqual(colorRamp("rdbu", 16))
  })

  it("pins the domain to query.range", () => {
    const { map } = visualMapOf(gridWith({ range: [0, 1] }))
    if (map.type !== "continuous") throw new Error("expected continuous")
    expect([map.min, map.max]).toEqual([0, 1])
  })

  it("turns a band count and a list of edges into piecewise pieces", () => {
    const counted = visualMapOf(gridWith({ bands: 4, range: [0, 0.7] })).map
    if (counted.type !== "piecewise") throw new Error("expected piecewise")
    const countedPieces = (counted as PiecewiseVisualMapComponentOption).pieces ?? []
    expect(countedPieces.filter((p) => p.min !== undefined && p.max !== undefined)).toHaveLength(4)
    expect(countedPieces.at(-2)?.max).toBe(0.7)
    const edged = visualMapOf(gridWith({ bands: [0.2, 0.3, 0.4, 0.6] })).map
    if (edged.type !== "piecewise") throw new Error("expected piecewise")
    const pieces = (edged as PiecewiseVisualMapComponentOption).pieces ?? []
    expect(pieces.slice(1, -1).map((p) => [p.min, p.max])).toEqual([
      [0.2, 0.3],
      [0.3, 0.4],
      [0.4, 0.6],
    ])
    // Values beyond the edges stay on the end colours.
    expect(pieces[0]).toMatchObject({ lt: 0.2, color: pieces[1]?.color })
    expect(pieces.at(-1)).toMatchObject({ gt: 0.6, color: pieces.at(-2)?.color })
  })
})

describe("colorRamp", () => {
  it("samples n colours end to end", () => {
    const ramp = colorRamp("viridis", 3)
    expect(ramp).toHaveLength(3)
    expect(ramp[0]).toBe("rgb(68, 1, 84)")
    expect(ramp[2]).toBe("rgb(253, 231, 37)")
    expect(colorRamp("rdbu", 16)).toHaveLength(16)
  })
})

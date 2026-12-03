import { describe, expect, it } from "vitest"
import type { Schemas } from "@/lib/api/types"
import { liftForDark } from "@/lib/registry/colour"
import { compileChart, compileStyled } from "../compilers"
import {
  compileOptions,
  fixture,
  gridsOf,
  legendOf,
  one,
  seriesOf,
  tableFixture,
  yAxesOf,
  xAxesOf,
} from "../compilers/test-fixtures"
import type { ChartPayload, Compiled, TablePayload } from "../compilers/types"

type Style = Schemas["ChartStyle"]
type Row = [string, string, number | null]

const CATEGORIES = ["a", "b", "c"]

/** A vertical bar table: a bar per category, a series per carrier. */
function bars(style: Style, opts: { rows?: Row[]; form?: "bar" | "stacked_bar" } = {}) {
  const base = tableFixture("statistics.bar")
  const rows =
    opts.rows ??
    CATEGORIES.flatMap((x, i): Row[] => [
      [x, "wind", 10 + i],
      [x, "solar", 20 + i],
    ])
  return {
    ...base,
    definition: { ...base.definition, form: opts.form ?? "bar", style },
    data: {
      ...base.data,
      columns: ["x", "carrier", "value"],
      rows,
      encoding: { ...base.data.encoding, x: "x", series: "carrier" },
    },
  } as TablePayload
}

/** The bar table with the first series on the secondary axis, over a category x. */
function dual(style: Style) {
  const payload = bars(style)
  return {
    ...payload,
    data: {
      ...payload.data,
      encoding: {
        ...payload.data.encoding,
        series_specs: { solar: { axis: "secondary" } },
      },
    },
    definition: { ...payload.definition, form: "line" },
  } as TablePayload
}

const compile = (payload: ChartPayload, isDark = false, extra = {}) =>
  compileStyled(payload, compileOptions(payload, isDark, extra))

const colorOf = (payload: ChartPayload, name: string, isDark: boolean) => {
  const series = seriesOf(compile(payload, isDark).option).find((s) => s.name === name)
  return (series as { itemStyle?: { color?: string } } | undefined)?.itemStyle?.color
}

describe("colour overrides", () => {
  it("colours the series, lifted in dark mode like a carrier colour", () => {
    const payload = bars({ colors: { wind: "blue" } })
    expect(colorOf(payload, "wind", false)).toBe("blue")
    expect(colorOf(payload, "wind", true)).toBe(liftForDark("blue"))
    expect(colorOf(payload, "solar", false)).not.toBe("blue")
  })
})

describe("axes", () => {
  it("sets bounds and a log scale on the y axis", () => {
    const payload = bars({ axes: { y: { min: 1, max: 100, log: true } } })
    const [y] = yAxesOf(compile(payload).option)
    expect(y).toMatchObject({ type: "log", min: 1, max: 100 })
    expect(y).not.toHaveProperty("interval")
  })

  it("stays linear on a log request when the data holds a zero", () => {
    const rows: Row[] = [
      ["a", "wind", 0],
      ["b", "wind", 5],
    ]
    const [y] = yAxesOf(compile(bars({ axes: { y: { log: true } } }, { rows })).option)
    expect(y.type).toBe("value")
  })

  it("stays linear on a log request with a non-positive min", () => {
    const [y] = yAxesOf(compile(bars({ axes: { y: { min: 0, log: true } } })).option)
    expect(y).toMatchObject({ type: "value", min: 0 })
  })

  it("leaves a category x axis alone", () => {
    const [x] = xAxesOf(compile(bars({ axes: { x: { min: 3, log: true } } })).option)
    expect(x.type).toBe("category")
    expect(x).not.toHaveProperty("min")
  })

  it("hits only the secondary axis with y2", () => {
    const option = compile(dual({ axes: { y2: { max: 77, log: false } } })).option
    const [primary, secondary] = yAxesOf(option)
    expect(secondary).toMatchObject({ id: "secondary", max: 77 })
    expect(primary.max).not.toBe(77)
  })

  it("keeps y off the secondary axis", () => {
    const [primary, secondary] = yAxesOf(
      compile(dual({ axes: { y: { max: 55, log: false } } })).option,
    )
    expect(primary.max).toBe(55)
    expect(secondary.max).not.toBe(55)
  })

  it("swaps x and y on horizontal bars", () => {
    const names = ["alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta"]
    const rows = names.map((x, i): Row => [x, "wind", 10 + i])
    const option = compile(bars({ axes: { y: { max: 500, log: false } } }, { rows })).option
    expect(xAxesOf(option)[0]).toMatchObject({ type: "value", max: 500 })
    expect(yAxesOf(option)[0].max).toBeUndefined()
  })
})

describe("legend", () => {
  const natural = (style: Style) => compile(bars(style))

  it("moves to the right and gives the plot the room and height back", () => {
    const base = natural({})
    const right = natural({ legend: "right" })
    expect(legendOf(right.option)).toMatchObject({ orient: "vertical", right: 0, top: "middle" })
    expect(legendOf(right.option)).not.toHaveProperty("left")
    expect(legendOf(right.option)).not.toHaveProperty("bottom")
    expect(Number(gridsOf(right.option)[0].right)).toBeGreaterThan(
      Number(gridsOf(base.option)[0].right),
    )
    expect(Number(gridsOf(right.option)[0].bottom)).toBeLessThan(
      Number(gridsOf(base.option)[0].bottom),
    )
    expect(right.height).toBeLessThan(base.height)
  })

  it("is removed when hidden, with the height it took", () => {
    const base = natural({})
    const hidden = natural({ legend: "hidden" })
    expect(hidden.option.legend).toBeUndefined()
    expect(hidden.height).toBeLessThan(base.height)
  })

  it("keeps the height when a fixed height is laid out into", () => {
    const hidden = compile(bars({ legend: "hidden" }), false, { height: 500 })
    expect(hidden.height).toBe(500)
  })
})

describe("legend on maps", () => {
  const styled = (name: string, legend: "right" | "hidden") => {
    const base = fixture(name)
    const payload = { ...base, definition: { ...base.definition, style: { legend } } }
    const natural = compileStyled(base, compileOptions(base, false))
    return {
      natural,
      out: compileStyled(payload, compileOptions(payload, false)),
    }
  }
  const geoBottom = (option: Compiled["option"]) => Number(one(option.geo, "geo").bottom)

  it.each(["hidden", "right"] as const)("gives the geo reserve back with a %s legend", (legend) => {
    const { natural, out } = styled("capacity_map.capacity_map", legend)
    expect(natural.height - out.height).toBeGreaterThan(0)
    expect(geoBottom(natural.option) - geoBottom(out.option)).toBe(natural.height - out.height)
  })

  it("sizes a geometry legend from its category dimension", () => {
    const base = fixture("geometry.points")
    const payload = { ...base, definition: { ...base.definition, style: { legend: "hidden" } } }
    const natural = compileStyled(base, compileOptions(base, false))
    const out = compileStyled(payload as typeof base, compileOptions(base, false))
    expect(geoBottom(natural.option) - geoBottom(out.option)).toBe(natural.height - out.height)
  })
})

describe("height", () => {
  it("clamps to the allowed range", () => {
    expect(compile(bars({ height: 2000 })).height).toBe(960)
    expect(compile(bars({ height: 100 })).height).toBe(240)
    expect(compile(bars({ height: 500 })).height).toBe(500)
  })

  it("is ignored when a height is laid out into", () => {
    expect(compile(bars({ height: 500 }), false, { height: 640 }).height).toBe(640)
  })
})

describe("sort on bars", () => {
  const rows: Row[] = [
    ["a", "wind", 1],
    ["b", "wind", 9],
    ["c", "wind", 5],
  ]
  const categories = (style: Style) => {
    const [x] = xAxesOf(compile(bars(style, { rows })).option)
    return (x as { data?: unknown }).data
  }

  it("puts the largest bar first on desc", () => {
    expect(categories({ sort: "desc" })).toEqual(["b", "c", "a"])
  })

  it("orders by label on alpha", () => {
    expect(categories({ sort: "alpha" })).toEqual(["a", "b", "c"])
  })

  it("keeps the sort on horizontal bars", () => {
    const many = ["h", "g", "f", "e", "d", "c", "b", "a"].map((x, i): Row => [x, "wind", 10 - i])
    const [y] = yAxesOf(compile(bars({ sort: "alpha" }, { rows: many })).option)
    expect((y as { data?: unknown }).data).toEqual(["a", "b", "c", "d", "e", "f", "g", "h"])
  })

  it("draws listed series first", () => {
    const names = seriesOf(compile(bars({ series_order: ["solar"] })).option).map((s) => s.name)
    expect(names.slice(0, 2)).toEqual(["solar", "wind"])
  })
})

describe("non-cartesian options", () => {
  it("ignore axes and sort", () => {
    const base = tableFixture("statistics.heatmap")
    const payload = {
      ...base,
      definition: {
        ...base.definition,
        style: { axes: { y: { max: 3, log: false } }, sort: "desc" },
      },
    } as ChartPayload
    expect(() => compile(payload)).not.toThrow()
  })
})

describe("compileChart", () => {
  it("merges the patch after the style, so the patch wins", () => {
    const payload = bars({ axes: { y: { max: 50, log: false } } })
    const patched = {
      ...payload,
      definition: { ...payload.definition, echarts: { yAxis: [{ max: 99 }] } },
    } as ChartPayload
    const options = compileOptions(patched, false)
    expect(yAxesOf(compileStyled(patched, options).option)[0].max).toBe(50)
    expect(yAxesOf(compileChart(patched, options).option)[0].max).toBe(99)
  })

  it("keeps the compiled formatters", () => {
    const payload = bars({})
    const { option } = compileChart(payload, compileOptions(payload, false))
    expect(typeof legendOf(option).formatter).toBe("function")
  })
})

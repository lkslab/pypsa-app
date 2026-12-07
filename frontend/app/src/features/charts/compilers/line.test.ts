import { describe, expect, it } from "vitest"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { luminance, mix, parseColor } from "@/lib/registry/colour"
import { compileChart } from "./index"
import { compileLine } from "./line"
import { LABEL_INK_MIX } from "./reference-lines"
import {
  compileOptions,
  fixture,
  gridsOf,
  list,
  one,
  seriesOf,
  tableFixture,
  xAxesOf,
  yAxesOf,
} from "./test-fixtures"
import type { Encoding, TablePayload } from "./types"

/** A time table of `points` snapshots with a series per name, on the attribute line fixture's frame. */
function timeTable(
  names: string[],
  patch: Partial<Encoding>,
  points = 4,
  unit = "MW",
): TablePayload {
  const base = tableFixture("attribute.line")
  const rows = names.flatMap((name) =>
    Array.from({ length: points }, (_, i): [string, string, number] => [
      new Date(Date.UTC(2015, 0, 1, i)).toISOString().slice(0, 19),
      name,
      10 + i,
    ]),
  )
  return {
    ...base,
    unit,
    data: {
      ...base.data,
      columns: ["step", "name", "value"],
      rows,
      encoding: { ...base.data.encoding, series: "name", ...patch },
    },
  }
}

const compile = (payload: TablePayload, isDark = false) =>
  compileChart(payload, compileOptions(payload, isDark))
const lineSeries = (payload: TablePayload) => {
  const series = seriesOf(compile(payload).option)
  return series.map((entry) => {
    if (entry.type !== "line") throw new Error("expected a line series")
    return entry
  })
}

describe("compileLine", () => {
  it("draws a time x as iso pairs on a time axis", () => {
    const payload = fixture("attribute.line")
    const { option, height } = compileChart(payload, compileOptions(payload, false))
    expect(one(option.xAxis, "xAxis").type).toBe("time")
    const [series] = seriesOf(option)
    if (series.type !== "line") throw new Error("expected a line series")
    expect(series.data?.[0]).toEqual(["2015-01-01T00:00:00", 0])
    expect(series.showSymbol).toBe(false)
    expect(series.lineStyle?.color).toBe(chartTheme(false).categorical[0])
    expect(height).toBe(360)
    expect(one(option.tooltip, "tooltip").axisPointer?.type).toBe("cross")
  })

  it("draws a category x with aligned values", () => {
    const payload = fixture("statistics.line")
    const { option } = compileChart(payload, compileOptions(payload, false))
    const x = one(option.xAxis, "xAxis")
    expect(x.type).toBe("category")
    if (payload.data.kind !== "table") throw new Error("expected a table")
    expect(x.type === "category" && x.data).toEqual(payload.data.rows.map((row) => row[0]))
    const [series] = seriesOf(option)
    if (series.type !== "line") throw new Error("expected a line series")
    expect(series.data).toHaveLength(3)
    expect(series.areaStyle).toBeUndefined()
  })

  it("stacks areas in plain sign stacks with a filled area in the series colour", () => {
    const payload = fixture("statistics.area")
    const { option } = compileChart(payload, compileOptions(payload, true))
    const [series] = seriesOf(option)
    if (series.type !== "line") throw new Error("expected a line series")
    expect(["supply", "withdrawal"]).toContain(series.stack)
    expect(series.stackStrategy).toBe("all")
    const theme = chartTheme(true)
    expect(series.areaStyle?.color).toBe(series.itemStyle?.color)
    expect(series.areaStyle?.opacity).toBe(0.88)
    expect(series.lineStyle).toMatchObject({ color: theme.surface, width: 0.86 })
  })

  it("puts secondary series on a right axis named with their unit", () => {
    const payload = timeTable(["power", "soc"], {
      series_specs: {
        power: { axis: "primary" },
        soc: { axis: "secondary", unit: "MWh" },
      },
    })
    const { option } = compile(payload)
    const [power, soc] = lineSeries(payload)
    expect(power.yAxisIndex ?? 0).toBe(0)
    expect(soc.yAxisIndex).toBe(1)
    const [, right] = yAxesOf(option)
    expect(right.name).toBe("MWh")
    expect(right.position).toBe("right")
    expect(right.id).toBe("secondary")
    expect(yAxesOf(option)[0].id).toBeUndefined()
    expect(right.splitLine).toEqual({ show: false })
    expect(gridsOf(option)).toHaveLength(1)
  })

  it("colours a series by its carrier", () => {
    const payload = timeTable(["power"], {
      series_specs: { power: { axis: "primary", carrier: "solar" } },
    })
    const plain = timeTable(["power"], {})
    expect(lineSeries(payload)[0].lineStyle?.color).not.toBe(lineSeries(plain)[0].lineStyle?.color)
  })

  it("stacks the layout into two grids with linked x axes", () => {
    const payload = timeTable(["power", "soc"], {
      layout: "stacked",
      series_specs: { soc: { axis: "secondary", unit: "MWh" } },
    })
    const { option, height } = compile(payload)
    expect(gridsOf(option)).toHaveLength(2)
    const x = xAxesOf(option)
    expect(x).toHaveLength(2)
    expect(x[0].axisLabel?.show).toBe(false)
    expect(x[1].gridIndex).toBe(1)
    expect(yAxesOf(option)[1].gridIndex).toBe(1)
    expect(yAxesOf(option)[1].id).toBe("secondary")
    expect(option.axisPointer).toEqual({ link: [{ xAxisIndex: "all" }] })
    const [, soc] = lineSeries(payload)
    expect(soc).toMatchObject({ xAxisIndex: 1, yAxisIndex: 1 })
    expect(height).toBeGreaterThan(360 + 150)
  })

  it("hangs a secondary reference line on a secondary series", () => {
    const payload = timeTable(["power", "soc"], {
      series_specs: { soc: { axis: "secondary", unit: "MWh" } },
      reference_lines: [
        {
          value: 90,
          axis: "secondary",
          orientation: "horizontal",
          label: "capacity",
          series: "soc",
        },
      ],
    })
    const [power, soc] = lineSeries(payload)
    expect(power.markLine).toBeUndefined()
    const data = soc.markLine?.data
    expect(data).toHaveLength(1)
    expect(data?.[0]).toMatchObject({ yAxis: 90, lineStyle: { type: "dashed" } })
  })

  it("widens the axis to cover a reference value above the data and skips mean lines", () => {
    const payload = timeTable(["power"], {
      reference_lines: [
        { value: 500, axis: "primary", orientation: "horizontal" },
        { value: "mean", axis: "primary", orientation: "horizontal" },
      ],
    })
    const { option } = compile(payload)
    const [axis] = yAxesOf(option)
    expect(Number(axis.max)).toBeGreaterThanOrEqual(500)
    expect(lineSeries(payload)[0].markLine?.data).toHaveLength(1)
  })

  it("stacks areas on the primary axis only", () => {
    const payload = timeTable(["a", "b", "soc"], {
      series_specs: { soc: { axis: "secondary", unit: "MWh" } },
    })
    const { option } = compileLine(payload, compileOptions(payload, false), { area: true })
    const [a, , soc] = seriesOf(option).map((entry) => {
      if (entry.type !== "line") throw new Error("expected a line series")
      return entry
    })
    expect(a.stack).toBe("supply")
    expect(a.areaStyle).toBeDefined()
    expect(soc.stack).toBeUndefined()
    expect(soc.areaStyle).toBeUndefined()
  })

  it("sizes a stacked area axis to each sign's own stack", () => {
    const base = timeTable(["discharge", "charge"], {
      reference_lines: [
        { value: 100, axis: "primary", orientation: "horizontal", series: "discharge" },
      ],
    })
    const stamp = (i: number) => new Date(Date.UTC(2015, 0, 1, i)).toISOString().slice(0, 19)
    const payload: TablePayload = {
      ...base,
      data: {
        ...base.data,
        rows: [
          [stamp(0), "discharge", 100],
          [stamp(0), "charge", 0],
          [stamp(1), "discharge", 0],
          [stamp(1), "charge", -5],
        ],
      },
    }
    const { option } = compileLine(payload, compileOptions(payload, false), { area: true })
    const [axis] = yAxesOf(option)
    expect(Number(axis.max)).toBeGreaterThanOrEqual(100)
    expect(Number(axis.min)).toBeLessThanOrEqual(-5)
    expect(Number(axis.min)).toBeGreaterThan(-100)
  })

  it("adds the zoom past 500 time points and not below", () => {
    const long = compile(timeTable(["power"], {}, 501))
    expect(list(long.option.dataZoom).map((zoom) => zoom.type)).toEqual(["slider", "inside"])
    const [series] = seriesOf(long.option)
    expect(series.type === "line" && series.sampling).toBe("lttb")
    const short = compile(timeTable(["power"], {}, 500))
    expect(short.option.dataZoom).toBeUndefined()
    expect(long.height).toBeGreaterThan(short.height)
  })

  it("draws a dispatch table as stacked areas", () => {
    const payload = timeTable(["power"], {})
    const dispatch = {
      ...payload,
      definition: fixture("dispatch.generator").definition,
    }
    const [series] = seriesOf(compile(dispatch).option)
    expect(series.type === "line" && series.stack).toBe("supply")
  })

  it("aligns every area on the stamps of the panel, 0 where a series has none", () => {
    // The engine drops zero rows: `b` lacks the second stamp, and a stack by position would
    // shift every band above it from there on.
    const base = timeTable(["a", "b"], {})
    const stamp = (i: number) => new Date(Date.UTC(2015, 0, 1, i)).toISOString().slice(0, 19)
    const payload: TablePayload = {
      ...base,
      data: {
        ...base.data,
        rows: [
          [stamp(0), "a", 1],
          [stamp(1), "a", 2],
          [stamp(2), "a", 3],
          [stamp(0), "b", 5],
          [stamp(2), "b", 7],
        ],
      },
    }
    const { option } = compileLine(payload, compileOptions(payload, false), { area: true })
    const [, b] = seriesOf(option)
    expect(b.data).toEqual([
      [stamp(0), 5],
      [stamp(1), 0],
      [stamp(2), 7],
    ])
  })

  it("splits an area that changes sign into a supply and a withdrawal half of one name", () => {
    const base = timeTable(["battery"], {})
    const stamp = (i: number) => new Date(Date.UTC(2015, 0, 1, i)).toISOString().slice(0, 19)
    const payload: TablePayload = {
      ...base,
      data: {
        ...base.data,
        rows: [
          [stamp(0), "battery", 4],
          [stamp(1), "battery", -3],
        ],
      },
    }
    const { option } = compileLine(payload, compileOptions(payload, false), { area: true })
    const halves = seriesOf(option)
    expect(halves.map((h) => [h.name, h.type === "line" && h.stack, h.data])).toEqual([
      [
        "battery",
        "supply",
        [
          [stamp(0), 4],
          [stamp(1), 0],
        ],
      ],
      [
        "battery",
        "withdrawal",
        [
          [stamp(0), 0],
          [stamp(1), -3],
        ],
      ],
    ])
  })

  it("samples long lines but never a stacked area", () => {
    const payload = timeTable(["a", "b"], {}, 501)
    const { option } = compileLine(payload, compileOptions(payload, false), { area: true })
    for (const series of seriesOf(option))
      expect(series.type === "line" && series.sampling).toBe(undefined)
  })

  it.each([false, true])(
    "draws a carrier's repeat area darker than the first (dark=%s)",
    (dark) => {
      const carrier = { axis: "primary" as const, carrier: "solar" }
      const payload = timeTable(["Discharge", "Charge"], {
        series_specs: { Discharge: carrier, Charge: carrier },
      })
      const { option } = compileLine(payload, compileOptions(payload, dark), { area: true })
      const [first, repeat] = seriesOf(option).map((entry) => {
        if (entry.type !== "line") throw new Error("expected a line series")
        return luminance(parseColor(String(entry.itemStyle?.color))!)
      })
      expect(first! - repeat!).toBeGreaterThan(0.05)
    },
  )

  it("keeps two carriers that share a colour at that colour", () => {
    const payload = {
      ...timeTable(["solar", "wind"], {
        series_specs: {
          solar: { axis: "primary" as const, carrier: "solar" },
          wind: { axis: "primary" as const, carrier: "wind" },
        },
      }),
      carriers: { solar: { color: "#336699" }, wind: { color: "#336699" } },
    }
    const { option } = compileLine(payload, compileOptions(payload, false), { area: true })
    const colours = seriesOf(option).map((entry) => entry.type === "line" && entry.itemStyle?.color)
    expect(colours).toEqual(["#336699", "#336699"])
  })

  it("tells a carrier's areas and its secondary line apart", () => {
    const carrier = { axis: "primary" as const, carrier: "solar" }
    const payload = timeTable(["Discharge", "Charge", "soc"], {
      layout: "stacked",
      series_specs: {
        Discharge: carrier,
        Charge: carrier,
        soc: { axis: "secondary", unit: "MWh", carrier: "solar" },
      },
    })
    const { option } = compileLine(payload, compileOptions(payload, false), { area: true })
    const [discharge, charge, soc] = seriesOf(option).map((entry) => {
      if (entry.type !== "line") throw new Error("expected a line series")
      return entry
    })
    const colours = [discharge, charge, soc].map((entry) => entry.itemStyle?.color)
    expect(new Set(colours).size).toBe(3)
    expect(charge.areaStyle?.color).toBe(charge.itemStyle?.color)
    expect(soc.itemStyle?.color).toBe(chartTheme(false).ink)
  })

  it("shows zero state of charge while hiding zero primary area values", () => {
    const payload = timeTable(["Discharge", "State of charge"], {
      layout: "stacked",
      series_specs: { "State of charge": { axis: "secondary", unit: "MWh" } },
    })
    const { option } = compileLine(payload, compileOptions(payload, false), { area: true })
    const tip = one(option.tooltip, "tooltip").formatter as (points: unknown) => string
    const name = "2015-01-01T00:00:00"
    const html = tip([
      { name, seriesName: "Discharge", value: [name, 0] },
      { name, seriesName: "State of charge", value: [name, 0] },
    ])
    expect(html).toContain("State of charge <b>0</b> MWh")
    expect(html).not.toContain("Discharge")
  })

  it("draws the upper stacked grid's x spine muted, the lower's in ink", () => {
    const payload = timeTable(["power", "soc"], {
      layout: "stacked",
      series_specs: { soc: { axis: "secondary", unit: "MWh" } },
    })
    const [upper, lower] = xAxesOf(compile(payload).option)
    const theme = chartTheme(false)
    expect(upper.axisLine?.show).toBe(true)
    expect(upper.axisLine?.lineStyle?.color).toBe(theme.steel)
    expect(lower.axisLine?.lineStyle?.color).toBe(theme.ink)
  })

  it("keeps the stacked grids apart by more than a tick label and an axis name", () => {
    const payload = timeTable(["power", "soc"], {
      layout: "stacked",
      series_specs: { soc: { axis: "secondary", unit: "MWh" } },
    })
    const [upper, lower] = gridsOf(compile(payload).option)
    expect(Number(lower.top) - (Number(upper.top) + Number(upper.height))).toBeGreaterThanOrEqual(
      44,
    )
  })

  it("draws a reference label darker than its line, keeping the halo", () => {
    const payload = timeTable(["power"], {
      series_specs: { power: { axis: "primary", carrier: "solar" } },
      reference_lines: [
        {
          value: 20,
          axis: "primary",
          orientation: "horizontal",
          label: "capacity",
          series: "power",
        },
      ],
    })
    const [series] = lineSeries(payload)
    const mark = series.markLine?.data?.[0] as {
      lineStyle: { color: string }
      label: { color: string; textBorderColor: string; textBorderWidth: number }
    }
    expect(mark.label.color).not.toBe(mark.lineStyle.color)
    expect(mark.label.color).toBe(mix(mark.lineStyle.color, chartTheme(false).ink, LABEL_INK_MIX))
    expect(mark.label.textBorderColor).toBe(chartTheme(false).surface)
    expect(mark.label.textBorderWidth).toBeGreaterThan(0)
  })
})

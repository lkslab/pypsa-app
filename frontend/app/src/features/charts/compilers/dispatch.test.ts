import type { DataZoomComponentOption, LineSeriesOption } from "echarts"
import { describe, expect, it } from "vitest"
import type { Schemas } from "@/lib/api/types"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { DEFAULT_HEIGHT, UNIT_BAND } from "./axes"
import { PANEL_GAP_PX, SLIDER_PX, TIME_LABELS_PX } from "./dispatch"
import { compileChart } from "./index"
import {
  compileOptions,
  gridsOf,
  keysIn,
  list,
  seriesOf,
  stringsIn,
  xAxesOf,
  yAxesOf,
} from "./test-fixtures"
import type { ChartPayload } from "./types"

type Dispatch = Extract<Schemas["ChartData"], { kind: "dispatch" }>

const POINTS = 8760
const HOUR = 3_600_000
const START = Date.UTC(2013, 0, 1)
const snapshots = Array.from({ length: POINTS }, (_, i) =>
  new Date(START + i * HOUR).toISOString().slice(0, 19),
)
const wave = (scale: number) =>
  Array.from({ length: POINTS }, (_, i) => Math.max(0, Math.sin(i / 7)) * scale)

const storage = (over: Partial<Dispatch> = {}): Dispatch => ({
  kind: "dispatch",
  form: "storage",
  layout: "stacked",
  carrier: "battery",
  snapshots,
  discharge: wave(80),
  charge: wave(60).map((v) => -v),
  output: [],
  state_of_charge: wave(300),
  energy_capacity: 400,
  energy_unit: "MWh",
  power_capacity: 100,
  power_unit: "MW",
  ...over,
})

const generator = (over: Partial<Dispatch> = {}): Dispatch => ({
  kind: "dispatch",
  form: "generator",
  layout: "stacked",
  carrier: "solar",
  snapshots,
  discharge: [],
  charge: [],
  output: wave(800),
  state_of_charge: null,
  energy_capacity: null,
  energy_unit: null,
  power_capacity: 1000,
  power_unit: "MW",
  ...over,
})

const payloadOf = (data: Dispatch): ChartPayload => ({
  definition: {
    source: "dispatch",
    form: data.form,
    networks: ["n"],
    query: { carrier: data.carrier },
  },
  data,
  unit: data.power_unit,
  notes: [],
  carriers: { [data.carrier]: { color: "#123456", nice_name: "Carrier" } },
  networks: [{ id: "n", name: "Network" }],
  lint: {
    facet: null,
    notes: [],
    panels: 1,
    points: POINTS,
    series: null,
    series_count: 3,
    unit: "MW",
    x: null,
  },
})

const compile = (data: Dispatch, isDark = false, extra = {}) => {
  const payload = payloadOf(data)
  return compileChart(payload, compileOptions(payload, isDark, extra))
}

interface Line {
  yAxis: number
  lineStyle: { type: string; color: string }
  label: { formatter: string; position: string }
}
const linesOf = (series: ReturnType<typeof seriesOf>[number]): Line[] =>
  (series.markLine as { data: Line[] } | undefined)?.data ?? []
const allLines = (series: ReturnType<typeof seriesOf>) => series.flatMap(linesOf)
const linesSeries = (option: ReturnType<typeof compile>["option"]) =>
  seriesOf(option) as LineSeriesOption[]
const zoomOf = (option: ReturnType<typeof compile>["option"]) =>
  list(option.dataZoom) as DataZoomComponentOption[]

describe("dispatch compiler", () => {
  it("stacks two grids with two x axes, the top labels hidden, and one zoom pair over both", () => {
    const { option } = compile(storage())
    expect(gridsOf(option)).toHaveLength(2)
    const xs = xAxesOf(option)
    expect(xs).toHaveLength(2)
    expect(xs.map((x) => x.gridIndex)).toEqual([0, 1])
    expect(xs[0].axisLabel?.show).toBe(false)
    expect(xs[1].axisLabel?.show).not.toBe(false)
    const zooms = zoomOf(option)
    expect(zooms.map((z) => z.type)).toEqual(["slider", "inside"])
    for (const z of zooms) expect(z.xAxisIndex).toEqual([0, 1])
    expect(option.axisPointer).toEqual({ link: [{ xAxisIndex: "all" }] })
  })

  it("draws a single storage in one grid with a right axis without split lines", () => {
    const { option } = compile(storage({ layout: "single" }))
    expect(gridsOf(option)).toHaveLength(1)
    expect(xAxesOf(option)).toHaveLength(1)
    const [left, right] = yAxesOf(option)
    expect(left.position).not.toBe("right")
    expect(right.position).toBe("right")
    expect(right.splitLine?.show).toBe(false)
    for (const z of zoomOf(option)) expect(z.xAxisIndex).toEqual([0])
    const soc = linesSeries(option).find((s) => s.name === "State of charge")
    expect(soc?.yAxisIndex).toBe(1)
    expect(soc?.lineStyle?.color).toBe(chartTheme(false).ink)
  })

  it("draws a generator in one grid", () => {
    const { option } = compile(generator())
    expect(gridsOf(option)).toHaveLength(1)
    expect(xAxesOf(option)).toHaveLength(1)
    expect(yAxesOf(option)).toHaveLength(1)
    expect(seriesOf(option)).toHaveLength(3)
  })

  it("ignores the layout for a generator", () => {
    const { option } = compile(generator({ layout: "single" }))
    expect(gridsOf(option)).toHaveLength(1)
    expect(yAxesOf(option)).toHaveLength(1)
  })

  it("draws each measurement as an average step line and silent max and min envelopes", () => {
    const { option } = compile(storage())
    const series = linesSeries(option)
    // Discharge and charge with two envelopes each, and the state of charge.
    expect(series).toHaveLength(7)
    for (const [at, name] of [
      [0, "Discharge"],
      [3, "Charge"],
    ] as const) {
      const [line, high, low] = series.slice(at, at + 3)
      expect(line).toMatchObject({ name, step: "end", sampling: "average", z: 3 })
      expect(line.silent).toBeUndefined()
      expect(high.step).toBe("end")
      expect(low.step).toBe("end")
      expect(high).toMatchObject({ sampling: "max", silent: true, tooltip: { show: false } })
      expect(low).toMatchObject({ sampling: "min", silent: true, tooltip: { show: false } })
      expect(high.lineStyle).toMatchObject({ width: 0 })
      expect(low.areaStyle).toMatchObject({ opacity: 0.15 })
    }
    const soc = series[6]
    expect(soc).toMatchObject({ name: "State of charge", sampling: "average" })
    expect(soc.step).toBeUndefined()
    expect(series[0].data).toHaveLength(POINTS)
  })

  it("puts the state of charge on the lower grid, the power on the upper", () => {
    const series = linesSeries(compile(storage()).option)
    expect(series.slice(0, 6).map((s) => [s.xAxisIndex, s.yAxisIndex])).toEqual(
      Array(6).fill([0, 0]),
    )
    expect([series[6].xAxisIndex, series[6].yAxisIndex]).toEqual([1, 1])
  })

  it("draws no legend and names the axes by what they read", () => {
    const stacked = compile(storage()).option
    expect(stacked.legend).toBeUndefined()
    expect(yAxesOf(stacked).map((y) => y.name)).toEqual([
      "MW · discharge up, charge down",
      "MWh · state of charge",
    ])
    const single = compile(generator()).option
    expect(single.legend).toBeUndefined()
    expect(yAxesOf(single).map((y) => y.name)).toEqual(["MW"])
  })

  it("marks plus and minus the power capacity and the energy capacity", () => {
    const { option } = compile(storage())
    const lines = allLines(seriesOf(option))
    expect(lines.map((l) => [l.yAxis, l.label.formatter])).toEqual([
      [100, "+100 MW"],
      [-100, "−100 MW"],
      [400, "capacity 400 MWh"],
    ])
    for (const line of lines) expect(line.lineStyle.type).toBe("dashed")
    // On the first series of each panel.
    expect(linesOf(seriesOf(option)[0])).toHaveLength(2)
    expect(linesOf(seriesOf(option)[6])).toHaveLength(1)
  })

  it("scales the capacity labels to the quantity", () => {
    const { option } = compile(storage({ power_capacity: 1500, energy_capacity: 6000 }))
    expect(allLines(seriesOf(option)).map((l) => l.label.formatter)).toEqual([
      "+1.5 GW",
      "−1.5 GW",
      "capacity 6 GWh",
    ])
  })

  it("sits the plus label below its line in the single layout", () => {
    const stacked = allLines(seriesOf(compile(storage()).option))
    const single = allLines(seriesOf(compile(storage({ layout: "single" })).option))
    expect(stacked[0].label.position).toBe("insideEndTop")
    expect(single[0].label.position).toBe("insideEndBottom")
  })

  it("lifts the minus label above its line in both layouts", () => {
    for (const layout of ["stacked", "single"] as const) {
      const lines = allLines(seriesOf(compile(storage({ layout })).option))
      expect(lines[1].label.position).toBe("insideEndTop")
    }
  })

  it("draws the stacked state-of-charge line at 1.5px", () => {
    const soc = linesSeries(compile(storage()).option)[6]
    expect(soc.lineStyle).toMatchObject({ width: 1.5 })
  })

  it("marks the generator at its capacity", () => {
    const lines = allLines(seriesOf(compile(generator()).option))
    expect(lines.map((l) => [l.yAxis, l.label.formatter])).toEqual([[1000, "capacity 1 GW"]])
  })

  it("draws no power mark line for a Store carrier but keeps the energy one", () => {
    const { option } = compile(storage({ power_capacity: null }))
    const lines = allLines(seriesOf(option))
    expect(lines.map((l) => l.yAxis)).toEqual([400])
  })

  it("draws no energy mark line without an energy capacity", () => {
    const { option } = compile(storage({ energy_capacity: null }))
    expect(allLines(seriesOf(option)).map((l) => l.yAxis)).toEqual([100, -100])
  })

  it("sets the power axis symmetric at the nice ceiling of the capacity", () => {
    const [power, soc] = yAxesOf(compile(storage({ power_capacity: 120 })).option)
    expect([power.min, power.max]).toEqual([-150, 150])
    expect([soc.min, soc.max]).toEqual([0, 400])
    const [store] = yAxesOf(compile(storage({ power_capacity: null })).option)
    // The largest withdrawal or supply is 80 MW.
    expect([store.min, store.max]).toEqual([-80, 80])
  })

  it("tops the generator axis at the nice ceiling of its capacity", () => {
    const [power] = yAxesOf(compile(generator({ power_capacity: 900 })).option)
    expect([power.min, power.max]).toEqual([0, 1000])
  })

  it("styles the slider from the theme", () => {
    for (const isDark of [false, true]) {
      const theme = chartTheme(isDark)
      const slider = zoomOf(compile(storage(), isDark).option)[0] as DataZoomComponentOption & {
        borderColor: string
        fillerColor: string
        handleStyle: { color: string; borderColor: string }
        textStyle: { color: string }
        labelFormatter: (value: number) => string
      }
      expect(slider.borderColor).toBe(theme.steelLight)
      expect(slider.handleStyle).toEqual({ color: theme.surface, borderColor: theme.steel })
      expect(slider.textStyle.color).toBe(theme.muted)
      expect(slider.fillerColor).toMatch(/^rgba\(\d+, \d+, \d+, 0\.25\)$/)
      expect(slider.labelFormatter(Date.UTC(2013, 2, 5, 12))).toMatch(/^\d+ Mar$/)
    }
  })

  it("heights follow the layout", () => {
    expect(compile(generator()).height).toBe(DEFAULT_HEIGHT)
    expect(compile(storage()).height).toBe(
      UNIT_BAND + 200 + PANEL_GAP_PX + 150 + TIME_LABELS_PX + SLIDER_PX,
    )
    expect(compile(storage({ layout: "single" })).height).toBe(UNIT_BAND + 300 + SLIDER_PX)
    expect(PANEL_GAP_PX).toBe(28)
    expect(SLIDER_PX).toBe(40)
    expect(TIME_LABELS_PX).toBe(24)
  })

  it("lays the stacked panels into a given height", () => {
    const { option, height } = compile(storage(), false, { height: 700 })
    expect(height).toBe(700)
    const [top, bottom] = gridsOf(option) as { top: number; height: number }[]
    expect(top.top).toBe(UNIT_BAND)
    expect(bottom.top).toBe(top.top + top.height + PANEL_GAP_PX)
    expect(bottom.top + bottom.height + TIME_LABELS_PX + SLIDER_PX).toBe(700)
  })

  it("shows the timestamp and each named series with its unit in the tooltip", () => {
    const { option } = compile(storage())
    const tooltip = option.tooltip as {
      trigger: string
      axisPointer: { type: string }
      formatter: (params: unknown) => string
    }
    expect(tooltip.trigger).toBe("axis")
    expect(tooltip.axisPointer.type).toBe("cross")
    const point = (seriesName: string, seriesIndex: number, value: number) => ({
      seriesName,
      seriesIndex,
      marker: "",
      value: ["2013-03-05T14:00:00", value],
    })
    const html = tooltip.formatter([
      point("Discharge", 0, 80),
      point("_Dischargemax", 1, 80),
      point("State of charge", 6, 250),
    ])
    expect(html).toContain("05 Mar, 14:00")
    expect(html).toContain("Discharge <b>80</b> MW")
    expect(html).toContain("State of charge <b>250</b> MWh")
    expect(html).not.toContain("_Discharge")
  })

  it("takes every colour from the theme or the carrier", () => {
    for (const isDark of [false, true]) {
      const theme = chartTheme(isDark)
      const carrierColour = (data: Dispatch) =>
        compileOptions(payloadOf(data), isDark).style.colorFor(data.carrier, "carrier")
      const allowed = new Set<string>([
        theme.ink,
        theme.muted,
        theme.surface,
        theme.steel,
        theme.steelLight,
        theme.pale,
        "transparent",
      ])
      for (const data of [storage(), storage({ layout: "single" }), generator()]) {
        const { option } = compile(data, isDark)
        allowed.add(carrierColour(data))
        const colours = stringsIn(option).filter((text) => /^(#|rgb)/.test(text))
        expect(colours.length).toBeGreaterThan(0)
        for (const colour of colours) {
          if (colour.startsWith("rgba")) expect(colour).toMatch(/^rgba\(\d+, \d+, \d+, 0\.25\)$/)
          else expect(allowed.has(colour), colour).toBe(true)
        }
      }
    }
  })

  it("hooks no zoom resampling", () => {
    const { option } = compile(storage())
    expect(keysIn(option).has("dataZoomHook")).toBe(false)
    expect(keysIn(option).has("rangeStart")).toBe(false)
  })
})

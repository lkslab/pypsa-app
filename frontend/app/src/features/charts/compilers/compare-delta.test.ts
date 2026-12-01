import { describe, expect, it } from "vitest"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { houseViolations } from "../gallery/invariants"
import { compileCompareDelta, crossesZero, waterfallSteps } from "./compare-delta"
import { BASE, deltaPayload, MEMBERS } from "./compare-fixtures"
import type { CompareKnobs } from "./compare"
import { compileOptions, seriesOf } from "./test-fixtures"
import type { Row } from "./series"

const COLUMNS = ["network", "sector", "value", "change"]
const KNOBS: CompareKnobs = {
  metric: "system_cost",
  relative: "change",
  curve: "duration",
}

// Reference total 100 (Power 60, Heat 40); the member has Power 90, Heat 30, Fuels 10.
const ONE: Row[] = [
  ["m-150", "Power", 90, 30],
  ["m-150", "Heat", 30, -10],
  ["m-150", "Fuels", 10, 10],
]
const TWO: Row[] = [...ONE, ["m-50", "Power", 70, 10], ["m-50", "Heat", 30, -10]]

describe("waterfallSteps", () => {
  it("runs from the reference total through the steps in row order to the member total", () => {
    const bridge = waterfallSteps(ONE, COLUMNS)
    expect(bridge).toEqual({
      start: 100,
      steps: [
        { group: "Power", change: 30 },
        { group: "Heat", change: -10 },
        { group: "Fuels", change: 10 },
      ],
      end: 130,
    })
    expect(bridge!.start + bridge!.steps.reduce((sum, s) => sum + s.change, 0)).toBe(bridge!.end)
  })

  it("is null on a zero crossing, but not on touching zero", () => {
    const crossing: Row[] = [
      ["m", "Power", -20, -120],
      ["m", "Heat", 0, 0],
    ]
    expect(waterfallSteps(crossing, COLUMNS)).toBeNull()
    const touching: Row[] = [
      ["m", "Power", 0, -100],
      ["m", "Heat", 0, 0],
    ]
    expect(waterfallSteps(touching, COLUMNS)).not.toBeNull()
  })

  it("is null without a change column, a group column to read, or a number", () => {
    expect(waterfallSteps(ONE, ["network", "sector", "value", "other"])).toBeNull()
    expect(waterfallSteps(ONE, ["network", "sector", "facet", "value", "change"])).toBeNull()
    expect(waterfallSteps([["m", "Power", 1, null]], COLUMNS)).toBeNull()
    expect(waterfallSteps([], COLUMNS)).toBeNull()
  })

  it("agrees with the server's rule on its edge cases", () => {
    expect(crossesZero(10, [-5, -5])).toBe(false)
    expect(crossesZero(10, [-5, -6])).toBe(true)
    expect(crossesZero(0, [5, -5, -5])).toBe(true)
    expect(crossesZero(-10, [20, -10])).toBe(true)
    expect(crossesZero(10, [-10 - 1e-12, 5])).toBe(false)
  })
})

describe("compileCompareDelta", () => {
  const compile = (rows: Row[], knobs: CompareKnobs = KNOBS, isDark = false) => {
    const payload = deltaPayload(rows, "EUR", MEMBERS)
    return compileCompareDelta(payload, knobs, compileOptions(payload, isDark))
  }

  it("draws a waterfall for one member: a transparent base, steps in row order, solid end bars", () => {
    const { option } = compile(ONE)
    const [base, steps, totals] = seriesOf(option)
    expect(base).toMatchObject({
      name: "_base",
      itemStyle: { color: "transparent" },
    })
    expect(base.data).toEqual([null, 100, 120, 120, null])
    const stepValues = (steps.data as { value: number | null }[]).map((d) => d.value)
    expect(stepValues).toEqual([null, 30, 10, 10, null])
    expect(totals.data).toEqual([100, null, null, null, 130])
    const axis = (option.xAxis as { data: string[] }).data
    expect(axis).toEqual([BASE, "Power", "Heat", "Fuels", "m-150"])
    expect(option.yAxis).not.toHaveProperty("breaks")
  })

  it("draws the waterfall for absolute relative, not for percent change or a facet", () => {
    const absolute = compile(ONE, { ...KNOBS, relative: "absolute" }).option
    expect(seriesOf(absolute)[0]).toMatchObject({ name: "_base" })
    const percent = compile(ONE, {
      ...KNOBS,
      relative: "percent_change",
    }).option
    expect(seriesOf(percent)[0]).not.toMatchObject({ name: "_base" })
    const payload = deltaPayload(ONE, "EUR", MEMBERS)
    payload.data = {
      ...payload.data,
      columns: [...payload.data.columns, "horizon"],
      rows: payload.data.rows.map((row) => [...row, "2030"]),
      encoding: { ...payload.data.encoding, facet: "horizon" },
    }
    const faceted = compileCompareDelta(payload, KNOBS, compileOptions(payload, false)).option
    expect(seriesOf(faceted)[0]).not.toMatchObject({ name: "_base" })
  })

  it("draws a negative bridge below zero", () => {
    const { option } = compile([
      ["m-150", "Power", -90, -30],
      ["m-150", "Heat", -30, 10],
    ])
    const [base, steps, totals] = seriesOf(option)
    expect(base.data).toEqual([null, -100, -120, null])
    expect((steps.data as { value: number | null }[]).map((d) => d.value)).toEqual([
      null,
      -30,
      -10,
      null,
    ])
    expect(totals.data).toEqual([-100, null, null, -120])
  })

  it("falls back to the stacked change with a net marker for two members, a crossing or percent change", () => {
    const stacked = compile(TWO).option
    const marker = seriesOf(stacked).find((s) => s.type === "scatter")
    expect(marker).toBeDefined()
    const crossing = compile([
      ["m-150", "Power", -20, -120],
      ["m-150", "Heat", 0, 0],
    ]).option
    expect(seriesOf(crossing).some((s) => s.type === "bar" && s.name === "Power")).toBe(true)
    const percent = compile(ONE, {
      ...KNOBS,
      relative: "percent_change",
    }).option
    expect(seriesOf(percent).some((s) => s.type === "bar" && s.name === "Power")).toBe(true)
    const bars = seriesOf(stacked).filter((s) => s.type === "bar")
    expect(bars.map((s) => s.data)).toEqual([
      [30, 10],
      [-10, -10],
      [10, null],
    ])
  })

  it("puts % on the axis under percent change and draws no marker for a balance", () => {
    const percent = deltaPayload(ONE, "EUR")
    const { option } = compileCompareDelta(
      { ...percent, unit: "%" },
      { ...KNOBS, relative: "percent_change" },
      compileOptions(percent, false),
    )
    expect((option.yAxis as { name: string }).name).toBe("%")
    const balance = compile(TWO, { ...KNOBS, metric: "energy_balance" }).option
    expect(seriesOf(balance).some((s) => s.type === "scatter")).toBe(false)
  })

  it.each([false, true])("keeps the house style (dark: %s)", (isDark) => {
    for (const rows of [ONE, TWO]) {
      const { option } = compile(rows, KNOBS, isDark)
      expect(houseViolations(option, chartTheme(isDark))).toEqual([])
    }
  })
})

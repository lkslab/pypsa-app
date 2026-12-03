import { describe, expect, it } from "vitest"
import type { EChartsOption, ScatterSeriesOption } from "echarts"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { houseViolations } from "../gallery/invariants"
import type { CompareKnobs } from "./compare"
import { BASE, dotsPayload } from "./compare-fixtures"
import { compileCompareDots } from "./compare-dots"
import type { Row } from "./series"
import type { Encoding, TablePayload } from "./types"
import { compileOptions, seriesOf } from "./test-fixtures"

const ABSOLUTE: CompareKnobs = {
  metric: "system_cost",
  relative: "absolute",
  curve: "duration",
}
const CHANGE: CompareKnobs = { ...ABSOLUTE, relative: "change" }

// Rows come group by group, members in order, as the server sends them.
const ABSOLUTE_ROWS: Row[] = [
  ["m-base", "Power", 60],
  ["m-50", "Power", 70],
  ["m-150", "Power", 90],
  ["m-base", "Heat", 40],
  ["m-50", "Heat", 30],
  ["m-150", "Heat", 35],
]
const CHANGE_ROWS: Row[] = [
  ["m-50", "Power", 70, 10],
  ["m-150", "Power", 90, 30],
  ["m-50", "Heat", 30, -10],
  ["m-150", "Heat", 35, -5],
]

const rangeLines = (option: EChartsOption) => {
  const range = seriesOf(option).find((s) => s.name === "range")
  const data = (range as { markLine: { data: unknown[] } }).markLine.data
  return data
}

describe("compileCompareDots", () => {
  it("lists the groups in row order with the first at the top, and a coloured scatter per member", () => {
    const payload = dotsPayload(ABSOLUTE_ROWS, false)
    const { option } = compileCompareDots(payload, ABSOLUTE, compileOptions(payload, false))
    expect(option.yAxis).toMatchObject({
      type: "category",
      data: ["Power", "Heat"],
      inverse: true,
    })
    const scatters = seriesOf(option).filter(
      (s): s is ScatterSeriesOption => s.type === "scatter" && s.name !== "range",
    )
    expect(scatters.map((s) => s.name)).toEqual([BASE, "m-50", "m-150"])
    const palette = compileOptions(payload, false).palette
    scatters.forEach((s) =>
      expect(s.itemStyle).toMatchObject({
        color: palette.colorFor(String(s.name), "network"),
      }),
    )
    expect(scatters[2].data).toEqual([
      [90, "Power"],
      [35, "Heat"],
    ])
  })

  it("lists the groups in the recorded x order", () => {
    const payload = dotsPayload(ABSOLUTE_ROWS, false)
    const encoding: Encoding = { ...payload.data.encoding, x_order: ["Heat", "Power"] }
    const ordered: TablePayload = { ...payload, data: { ...payload.data, encoding } }
    const { option } = compileCompareDots(ordered, ABSOLUTE, compileOptions(ordered, false))
    const y = option.yAxis as { data?: string[] }
    expect(y.data).toEqual(["Heat", "Power"])
  })

  it("rings every dot in the surface colour so coincident ones stay apart", () => {
    const payload = dotsPayload(ABSOLUTE_ROWS, false)
    const { option } = compileCompareDots(payload, ABSOLUTE, compileOptions(payload, true))
    const dots = seriesOf(option).filter(
      (s): s is ScatterSeriesOption => s.type === "scatter" && s.name !== "range",
    )
    dots.forEach((s) =>
      expect(s.itemStyle).toMatchObject({
        borderColor: chartTheme(true).surface,
        borderWidth: expect.any(Number),
      }),
    )
  })

  it("draws a range line from the lowest to the highest dot of each row", () => {
    const payload = dotsPayload(ABSOLUTE_ROWS, false)
    const { option } = compileCompareDots(payload, ABSOLUTE, compileOptions(payload, false))
    expect(rangeLines(option)).toEqual([
      [{ coord: [60, "Power"] }, { coord: [90, "Power"] }],
      [{ coord: [30, "Heat"] }, { coord: [40, "Heat"] }],
    ])
  })

  it("plots the change with a zero line in change modes", () => {
    const payload = dotsPayload(CHANGE_ROWS, true)
    const { option } = compileCompareDots(payload, CHANGE, compileOptions(payload, false))
    const scatters = seriesOf(option).filter(
      (s): s is ScatterSeriesOption => s.type === "scatter" && s.name !== "range",
    )
    expect(scatters.map((s) => s.name)).toEqual(["m-50", "m-150"])
    expect(scatters[0].data).toEqual([
      [10, "Power"],
      [-10, "Heat"],
    ])
    expect(rangeLines(option)).toContainEqual({ xAxis: 0 })
    expect(rangeLines(option)[0]).toEqual([{ coord: [10, "Power"] }, { coord: [30, "Power"] }])
  })

  it("has no zero line for absolute values", () => {
    const payload = dotsPayload(ABSOLUTE_ROWS, false)
    const { option } = compileCompareDots(payload, ABSOLUTE, compileOptions(payload, false))
    expect(rangeLines(option)).not.toContainEqual({ xAxis: 0 })
  })

  it("adds the change against the reference to an absolute dot's tooltip", () => {
    const payload = dotsPayload(ABSOLUTE_ROWS, false)
    const { option } = compileCompareDots(payload, ABSOLUTE, compileOptions(payload, false))
    const tooltip = (option.tooltip as { formatter: (p: unknown) => string }).formatter
    const html = tooltip({ seriesName: "m-150", value: [90, "Power"] })
    expect(html).toContain("vs Base")
    expect(html).toContain("(+50.0%)")
  })

  it.each([false, true])("keeps the house style (dark: %s)", (isDark) => {
    for (const [rows, change, knobs] of [
      [ABSOLUTE_ROWS, false, ABSOLUTE],
      [CHANGE_ROWS, true, CHANGE],
    ] as const) {
      const payload = dotsPayload([...rows], change)
      const { option } = compileCompareDots(payload, knobs, compileOptions(payload, isDark))
      expect(houseViolations(option, chartTheme(isDark))).toEqual([])
    }
  })
})

import { describe, expect, it } from "vitest"
import { bindFigure } from "@/components/chart"
import type { ChartResponse } from "@/lib/api/client"
import { CARRIER_TOKENS, chartTheme } from "@/lib/registry/chart-tokens"
import { hashColor } from "@/lib/registry/carriers"
import { chartStyle } from "./chart-style"

const NET_A = "11111111-1111-4111-8111-111111111111"
const NET_B = "22222222-2222-4222-8222-222222222222"

function chart(spec: Partial<ChartResponse["spec"]>): Pick<ChartResponse, "networks" | "spec"> {
  return {
    networks: [
      { id: NET_A, name: "Base case" },
      { id: NET_B, name: "Net zero" },
    ],
    spec: { recipe: "statistics", option: {}, height: 360, ...spec },
  }
}

const bar = (name: string, dimension: string) => ({
  type: "bar",
  name,
  colorKey: { dimension, value: name },
  data: [1],
})

const colorsOf = (option: unknown) =>
  (option as { series: { itemStyle?: { color?: string } }[] }).series.map((s) => s.itemStyle?.color)

describe("chartStyle through bindFigure", () => {
  it.each([false, true])("colours carrier series from the tokens (dark: %s)", (isDark) => {
    const spec = chart({ option: { series: [bar("onwind", "carrier"), bar("solar", "carrier")] } })
    const out = bindFigure(spec.spec, chartStyle(spec, isDark))
    expect(colorsOf(out.option)).toEqual([CARRIER_TOKENS.onwind.color, CARRIER_TOKENS.solar.color])
  })

  it("themes the chrome per mode", () => {
    const spec = chart({ option: { xAxis: { type: "category", data: ["a"] }, yAxis: {}, series: [bar("onwind", "carrier")] } })
    for (const isDark of [false, true]) {
      const { option } = bindFigure(spec.spec, chartStyle(spec, isDark))
      const theme = chartTheme(isDark)
      expect((option as { textStyle: { color: string } }).textStyle.color).toBe(theme.ink)
      expect((option as { yAxis: { splitLine: { lineStyle: { color: string } } } }).yAxis.splitLine.lineStyle.color).toBe(theme.grid)
    }
    expect(chartTheme(false).ink).not.toBe(chartTheme(true).ink)
  })

  it("colours network series from the categorical palette in network order, and names them", () => {
    const spec = chart({
      option: { series: [bar(NET_B, "network"), bar(NET_A, "network")], legend: { data: [NET_A, NET_B] } },
    })
    const style = chartStyle(spec, true)
    const out = bindFigure(spec.spec, style)
    const palette = chartTheme(true).categorical
    expect(palette.length).toBeGreaterThanOrEqual(12)
    expect(colorsOf(out.option)).toEqual([palette[1], palette[0]])
    const legend = (out.option as { legend: { formatter: (n: string) => string } }).legend
    expect(legend.formatter(NET_A)).toBe("Base case")
    expect(style.nameFor(NET_B.replaceAll("-", ""), "network")).toBe("Net zero")
  })

  it("uses the record's colour and name when the token is missing", () => {
    const spec = chart({
      option: { series: [bar("my-own-carrier", "carrier")] },
      carriers: { "my-own-carrier": { color: "#123abc", nice_name: "Mine" } },
    })
    const style = chartStyle(spec, false)
    expect(colorsOf(bindFigure(spec.spec, style).option)).toEqual(["#123abc"])
    expect(style.nameFor("my-own-carrier", "carrier")).toBe("Mine")
  })

  it("prefers the token to the record, and hashes when neither knows the carrier", () => {
    const spec = chart({
      option: { series: [bar("solar", "carrier"), bar("mystery", "carrier")] },
      carriers: { solar: { color: "#000000", nice_name: "Sun" }, mystery: { color: "nan" } },
    })
    const style = chartStyle(spec, false)
    expect(colorsOf(bindFigure(spec.spec, style).option)).toEqual([CARRIER_TOKENS.solar.color, hashColor("mystery")])
    expect(style.nameFor("solar", "carrier")).toBe(CARRIER_TOKENS.solar.niceName)
    expect(style.nameFor("mystery", "carrier")).toBe("mystery")
  })

  it("retries with a trailing -Carrier stripped", () => {
    const spec = chart({ option: { series: [bar("solar-Carrier", "carrier")] } })
    const style = chartStyle(spec, false)
    expect(colorsOf(bindFigure(spec.spec, style).option)).toEqual([CARRIER_TOKENS.solar.color])
    expect(style.nameFor("solar-Carrier", "carrier")).toBe(CARRIER_TOKENS.solar.niceName)
  })

  it("colours a heatmap's visualMap from the theme ramp and names its rows", () => {
    const spec = chart({
      option: {
        xAxis: { type: "category", data: ["t0"] },
        yAxis: { type: "category", data: ["onwind"] },
        visualMap: { type: "continuous", colorKey: { dimension: "value", value: "diverging" } },
        series: [{ type: "heatmap", data: [[0, 0, 1]] }],
      },
      encoding: { x: "snapshot", series: "carrier", time: true },
    })
    const out = bindFigure(spec.spec, chartStyle(spec, true))
    const vm = (out.option as { visualMap: { inRange: { color: string[] } } }).visualMap
    expect(vm.inRange.color).toEqual(chartTheme(true).diverging)
    const axis = (out.option as { yAxis: { axisLabel: { formatter: (v: string) => string } } }).yAxis
    expect(axis.axisLabel.formatter("onwind")).toBe(CARRIER_TOKENS.onwind.niceName)
  })
})

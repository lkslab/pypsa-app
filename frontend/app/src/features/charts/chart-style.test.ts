import { describe, expect, it } from "vitest"
import { bindFigure } from "@/components/chart"
import type { ChartRenderResponse } from "@/lib/api/client"
import { CARRIER_TOKENS, chartTheme } from "@/lib/registry/chart-tokens"
import { liftForDark } from "@/lib/registry/colour"
import { hashColor } from "@/lib/registry/carriers"
import { chartStyle } from "./chart-style"

const NET_A = "results/networks/base.record"
const NET_B = "results/networks/net-zero.record"

function chart(spec: Partial<ChartRenderResponse["spec"]>): Pick<ChartRenderResponse, "networks" | "spec"> {
  return {
    networks: [
      { id: NET_A, name: "Base case" },
      { id: NET_B, name: "Net zero" },
    ],
    spec: { source: "statistics", form: "bar", option: {}, height: 360, ...spec },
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
    const lift = isDark ? liftForDark : (c: string) => c
    expect(colorsOf(out.option)).toEqual([lift(CARRIER_TOKENS.onwind.color), lift(CARRIER_TOKENS.solar.color)])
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
    expect(style.nameFor(NET_B, "network")).toBe("Net zero")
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
    expect(style.nameFor("mystery", "carrier")).toBe("Mystery")
  })

  it("prefers a curated display name over the token's, without touching the colour", () => {
    const spec = chart({ option: { series: [bar("urban central heat", "bus_carrier"), bar("H2", "carrier")] } })
    const style = chartStyle(spec, false)
    expect(style.nameFor("urban central heat", "bus_carrier")).toBe("District heat")
    expect(style.nameFor("H2", "carrier")).toBe("Hydrogen")
    expect(style.nameFor("Urban Central Heat", "bus_carrier")).toBe("District heat")
    expect(style.colorFor("H2", "carrier")).toBe(CARRIER_TOKENS.H2.color)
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

  it("resolves display names case-insensitively and through aliases, to one colour per carrier", () => {
    const spec = chart({ option: { series: [bar("Wind Onshore", "carrier"), bar("onwind", "carrier"), bar("Lignite", "bus_carrier"), bar("Brown Coal", "carrier")] } })
    const [a, b, c, d] = colorsOf(bindFigure(spec.spec, chartStyle(spec, false)).option)
    expect(a).toBe(CARRIER_TOKENS.onwind.color)
    expect(b).toBe(a)
    expect(c).toBe(CARRIER_TOKENS.lignite.color)
    expect(d).toBe(c)
  })

  it("falls back to a stable hash colour, never the cycling palette", () => {
    const spec = chart({ option: { series: [bar("Multiple", "carrier"), bar("Mixed bag", "carrier")] } })
    expect(colorsOf(bindFigure(spec.spec, chartStyle(spec, false)).option)).toEqual([hashColor("Multiple"), hashColor("Mixed bag")])
  })

  it("lifts very dark carrier colours on the dark ground only", () => {
    const spec = chart({ carriers: { "Custom demand": { color: "#0a1a3a" } }, option: { series: [bar("Custom demand", "carrier")] } })
    const light = colorsOf(bindFigure(spec.spec, chartStyle(spec, false)).option)[0]
    const dark = colorsOf(bindFigure(spec.spec, chartStyle(spec, true)).option)[0]
    expect(light).toBe("#0a1a3a")
    expect(dark).not.toBe(light)
  })

  it("drops the -Carrier suffix from the displayed name", () => {
    const spec = chart({ option: {} })
    expect(chartStyle(spec, false).nameFor("foo bar-Carrier", "carrier")).toBe("Foo Bar")
  })

  it("paints treemap labels in the ink that reads on each fill", () => {
    const spec = chart({
      carriers: { pale: { color: "#f5e6a0" }, deep: { color: "#0d366b" } },
      option: {
        series: [
          {
            type: "treemap",
            data: [
              { name: "pale", colorKey: { dimension: "carrier", value: "pale" } },
              { name: "deep", colorKey: { dimension: "carrier", value: "deep" } },
            ],
          },
        ],
      },
    })
    const items = (bindFigure(spec.spec, chartStyle(spec, false)).option as { series: { data: { label: { color: string } }[] }[] }).series[0].data
    expect(items[0].label.color).not.toBe(items[1].label.color)
  })

  it("themes the map land and tick formatting", () => {
    const spec = chart({ option: { geo: { map: "m" }, yAxis: { type: "value" }, series: [] } })
    const { option } = bindFigure(spec.spec, chartStyle(spec, true))
    const o = option as { geo: { itemStyle: { areaColor: string } }; yAxis: { axisLabel: { formatter: (v: number) => string } } }
    expect(o.geo.itemStyle.areaColor).toBe(chartTheme(true).land)
    expect(o.yAxis.axisLabel.formatter(1.1e-13)).toBe("1.1e-13")
    expect(o.yAxis.axisLabel.formatter(150000)).toBe("150,000")
  })
})

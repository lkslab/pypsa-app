import { describe, expect, it } from "vitest"
import { chartTheme } from "@/lib/registry/chart-tokens"
import type { EChartsOption } from "echarts"
import { houseLegend } from "../compilers/legend"
import { house, isHouseFormatter, nameLabel, quantityLabel } from "../compilers/labels"
import { CHART_FONT, FONT } from "../compilers/theme"
import type { Compiled } from "../compilers/types"
import { basemapViolations, colourViolations, houseViolations } from "./invariants"

const theme = chartTheme(false)
const base = { textStyle: { fontFamily: CHART_FONT, fontSize: FONT.text } }
const withZoom = (zoom: object): EChartsOption => ({ ...base, dataZoom: [zoom] }) as EChartsOption

const hexAlpha = (hex: string, alpha: number): string => {
  const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16))
  return `rgba(${r}, ${g}, ${b}, ${alpha})`
}

describe("zoom slider colours", () => {
  it("passes a slider styled from the theme, with alpha", () => {
    const option = withZoom({
      type: "slider",
      borderColor: theme.steelLight,
      fillerColor: hexAlpha(theme.steel, 0.25),
      backgroundColor: "transparent",
      handleStyle: { color: theme.surface, borderColor: theme.steel },
    })
    expect(houseViolations(option, theme)).toEqual([])
  })

  it("flags a slider colour outside the theme", () => {
    const option = withZoom({
      type: "slider",
      fillerColor: "rgba(255, 0, 1, 0.25)",
    })
    expect(houseViolations(option, theme)).toEqual([
      "dataZoom[0].fillerColor: colour rgba(255, 0, 1, 0.25) is not a theme colour",
    ])
  })
})

describe("colourViolations", () => {
  it("accepts an allowed carrier colour and flags any other", () => {
    const option = {
      series: [{ itemStyle: { color: "#123456" } }, { lineStyle: { color: "#654321" } }],
    }
    expect(colourViolations(option, theme, ["#123456"])).toEqual([
      "option.series[1].lineStyle.color: colour #654321 is not a theme colour",
    ])
  })
})

describe("formatter callbacks", () => {
  const tooltip = {
    backgroundColor: theme.surface,
    borderColor: theme.steelLight,
  }
  const shown = (extra: object): EChartsOption => ({ ...base, ...extra }) as EChartsOption

  it("flags an unmarked label formatter with its path", () => {
    const option = shown({
      series: [{ type: "line", label: { formatter: () => "x" } }],
    })
    expect(houseViolations(option, theme)).toEqual([
      "series[0].label.formatter: a function formatter that is not a house formatter",
    ])
  })

  it("flags an unmarked tooltip formatter", () => {
    const option = shown({ tooltip: { ...tooltip, formatter: () => "x" } })
    const found = houseViolations(option, theme)
    expect(found).toContain("tooltip[0]: the tooltip formatter is not a house formatter")
    expect(found).toContain("tooltip.formatter: a function formatter that is not a house formatter")
  })

  it("flags a shown series tooltip without a house formatter, not a hidden one", () => {
    const option = shown({
      series: [
        { type: "line", tooltip: { show: false } },
        { type: "line", tooltip: { ...tooltip } },
      ],
    })
    expect(houseViolations(option, theme)).toEqual([
      "series[1].tooltip: the tooltip formatter is not a house formatter",
    ])
  })

  it("passes a factory-built formatter", () => {
    const option = shown({
      tooltip: { ...tooltip, formatter: house(() => "x") },
      xAxis: {
        type: "category",
        axisLabel: { formatter: nameLabel((id) => id) },
      },
      series: [{ type: "line", label: { formatter: quantityLabel("MW") } }],
    })
    expect(houseViolations(option, theme).filter((line) => /formatter/.test(line))).toEqual([])
  })

  it("passes a string formatter", () => {
    const option = shown({
      series: [{ type: "line", label: { formatter: "{c} MW" } }],
    })
    expect(houseViolations(option, theme)).toEqual([])
  })

  it("marks only what house() was given", () => {
    expect(isHouseFormatter(house(() => 1))).toBe(true)
    expect(isHouseFormatter(() => 1)).toBe(false)
    expect(isHouseFormatter("{c}")).toBe(false)
  })
})

describe("legends", () => {
  const legend = houseLegend(["A", "B"], (id) => id, 600, theme).legend as object
  const line = (name: string) => ({ type: "line", name })
  const shown = (extra: object): EChartsOption => ({ ...base, ...extra }) as EChartsOption
  const named = [line("A"), line("B")]

  it("passes the house legend over two named series", () => {
    expect(houseViolations(shown({ legend, series: named }), theme)).toEqual([])
  })

  it("flags a bespoke legend: a round icon", () => {
    const option = shown({
      legend: { ...legend, icon: "circle" },
      series: named,
    })
    expect(houseViolations(option, theme)).toEqual([
      "legend[0]: not the house legend (icon, swatch, gap, padding, position, border, formatter)",
    ])
  })

  const right = {
    ...legend,
    orient: "vertical",
    right: 0,
    top: "middle",
    left: undefined,
    bottom: undefined,
  }

  it("passes the right legend when the right placement is asked for", () => {
    const option = shown({ legend: right, series: named })
    expect(houseViolations(option, theme, { legend: "right" })).toEqual([])
  })

  it("flags the right legend when the bottom one is expected", () => {
    const option = shown({ legend: right, series: named })
    expect(houseViolations(option, theme)).toHaveLength(1)
  })

  it("passes a hidden legend with no legend over named series", () => {
    expect(houseViolations(shown({ series: named }), theme, { legend: "hidden" })).toEqual([])
  })

  it("flags a legend at the left top", () => {
    const option = shown({
      legend: { ...legend, bottom: undefined, left: 0, top: 0 },
      series: named,
    })
    expect(houseViolations(option, theme, { legend: "right" })).toHaveLength(1)
    expect(houseViolations(option, theme)).toHaveLength(1)
  })

  it("flags a legend with an unmarked formatter", () => {
    const option = shown({
      legend: { ...legend, formatter: (n: string) => n },
      series: named,
    })
    const found = houseViolations(option, theme)
    expect(found).toContain(
      "legend[0]: not the house legend (icon, swatch, gap, padding, position, border, formatter)",
    )
  })

  it("flags two named line series without a legend", () => {
    expect(houseViolations(shown({ series: named }), theme)).toEqual([
      "legend: 2 named series (A, B) but no house legend",
    ])
  })

  it("passes named series that all draw in one explicit colour without a legend", () => {
    const tinted = (name: string, color: string) => ({
      ...line(name),
      itemStyle: { color },
      lineStyle: { color },
    })
    const same = [tinted("A", "#123456"), tinted("B", "#123456")]
    expect(houseViolations(shown({ series: same }), theme)).toEqual([])
  })

  it("flags named series in different colours, or without an explicit colour, lacking a legend", () => {
    const tinted = (name: string, color: string) => ({
      ...line(name),
      itemStyle: { color },
    })
    const message = ["legend: 2 named series (A, B) but no house legend"]
    const differ = [tinted("A", "#123456"), tinted("B", "#654321")]
    expect(houseViolations(shown({ series: differ }), theme)).toEqual(message)
    const bare = [tinted("A", "#123456"), line("B")]
    expect(houseViolations(shown({ series: bare }), theme)).toEqual(message)
  })

  it("ignores series named with a leading underscore", () => {
    expect(houseViolations(shown({ series: [line("A"), line("_band")] }), theme)).toEqual([])
  })

  it("passes a sankey without a legend", () => {
    const option = shown({
      series: [
        { type: "sankey", name: "A" },
        { type: "sankey", name: "B" },
      ],
    })
    expect(houseViolations(option, theme)).toEqual([])
  })

  it("passes a heatmap with a visualMap", () => {
    const option = shown({
      visualMap: { min: 0, max: 1 },
      series: [
        { type: "heatmap", name: "A" },
        { type: "heatmap", name: "B" },
      ],
    })
    expect(houseViolations(option, theme)).toEqual([])
  })
})

describe("house() call sites", () => {
  const sources = import.meta.glob("../compilers/*.ts", {
    query: "?raw",
    import: "default",
    eager: true,
  }) as Record<string, string>
  const MAY_MARK = ["labels.ts", "tooltip.ts", "legend.ts", "axes.ts"]

  it("are only in the shared modules", () => {
    const callers = Object.entries(sources)
      .filter(([file, source]) => !file.endsWith(".test.ts") && /\bhouse\(/.test(source))
      .map(([file]) => file.split("/").pop())
      .sort()
    expect(callers.filter((file) => !MAY_MARK.includes(file!))).toEqual([])
    expect(callers).toEqual(expect.arrayContaining(["labels.ts", "tooltip.ts"]))
  })
})

describe("basemapViolations", () => {
  const onEurope = (extra: Partial<Compiled>): Compiled => ({
    option: {
      geo: { map: "europe_countries" },
      series: [{ type: "map", map: "europe_countries" }],
    },
    height: 100,
    ...extra,
  })

  it("flags a map name the compiled result does not carry", () => {
    expect(basemapViolations(onEurope({}))).toEqual([
      'geo[0].map: "europe_countries" is a basemap outside the compiled result',
      'series[0].map: "europe_countries" is a basemap outside the compiled result',
    ])
  })

  it("passes the map named by compiled.basemap", () => {
    expect(basemapViolations(onEurope({ basemap: "europe_countries" }))).toEqual([])
  })

  it("passes a map registered through compiled.maps", () => {
    const maps = [{ key: "europe_countries", geojson: {} as never }]
    expect(basemapViolations(onEurope({ maps }))).toEqual([])
  })

  it("passes an option that names no map", () => {
    expect(basemapViolations({ option: { series: [] }, height: 100 })).toEqual([])
  })
})

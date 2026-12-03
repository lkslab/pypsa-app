import type { EChartsOption } from "echarts"
import { describe, expect, it } from "vitest"
import type { ChartDefinition, ChartRenderResponse } from "@/lib/api/types"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { mix } from "@/lib/registry/colour"
import { CHART_FONT } from "../compilers/theme"
import { compileChart } from "../compilers"
import { LABEL_INK_MIX, REPEAT_SHADE } from "../compilers/line"
import { formatQuantity } from "../format"
import { GRAPH_SECTORS_ID } from "../compilers/graph-sectors"
import { SANKEY_RETURNS_ID } from "../compilers/sankey-returns"
import { chartStyle } from "../style"
import { basemapViolations, colourViolations, houseViolations } from "./invariants"
import { renderFixture, renderFixtureSvg } from "./ssr"

type Source = ChartDefinition["source"]
type FormOf<S extends Source> = Extract<ChartDefinition, { source: S }>["form"]

/** Every (source, form) the union declares; the type holds this table to the union in both directions. */
const DECLARED = {
  statistics: ["bar", "stacked_bar", "line", "area", "duration_curve", "heatmap"],
  compare: ["stacked", "delta", "dots", "lines", "scorecard"],
  attribute: ["bar", "line", "heatmap"],
  sankey: ["sankey"],
  cost_treemap: ["cost_treemap"],
  capacity_map: ["capacity_map"],
  conversion_graph: ["conversion_graph"],
  table: ["bar", "stacked_bar", "line", "area", "heatmap"],
  grid: ["cells"],
  geometry: ["choropleth", "points", "lines"],
  dispatch: ["storage", "generator"],
} as const satisfies { [S in Source]: readonly FormOf<S>[] }

/** Compiles only while no declared form is missing from `DECLARED`. */
type Missing = { [S in Source]: Exclude<FormOf<S>, (typeof DECLARED)[S][number]> }[Source]
const NONE_MISSING: [Missing] extends [never] ? true : never = true
void NONE_MISSING

const modules = import.meta.glob<ChartRenderResponse>("./fixtures/*.json", {
  eager: true,
  import: "default",
})
const fixtures = Object.entries(modules).map(([file, payload]) => ({
  name: file.replace("./fixtures/", "").replace(/\.json$/, ""),
  payload,
}))

describe("gallery fixtures", () => {
  it("cover every (source, form) the definition union declares", () => {
    const present = new Set(
      fixtures.map(({ payload }) => `${payload.definition.source}.${payload.definition.form}`),
    )
    const declared = Object.entries(DECLARED).flatMap(([source, forms]) =>
      (forms as readonly string[]).map((form) => `${source}.${form}`),
    )
    expect(declared.filter((key) => !present.has(key))).toEqual([])
  })

  describe.each(fixtures)("$name", ({ payload }) => {
    it.each(["light", "dark"] as const)("keeps the house rules in %s", async (mode) => {
      const isDark = mode === "dark"
      const compiled = compileChart(payload, {
        width: 900,
        isDark,
        style: chartStyle(payload, isDark),
      })
      const { option } = compiled
      const theme = chartTheme(isDark)
      expect(houseViolations(option, theme)).toEqual([])
      expect(basemapViolations(compiled)).toEqual([])
      const { graphic } = await renderFixture(payload, mode)
      expect(houseViolations({ ...option, graphic } as EChartsOption, theme)).toEqual([])
      if (payload.definition.source === "dispatch") {
        const style = chartStyle(payload, isDark)
        const carriers = Object.keys(payload.carriers ?? {}).map((id) =>
          style.colorFor(id, "carrier"),
        )
        // A carrier's repeat areas and reference labels are its colour stepped toward black or the ink.
        const derived = carriers.flatMap((colour) => [
          mix(colour, "#000000", REPEAT_SHADE),
          mix(colour, theme.ink, LABEL_INK_MIX),
        ])
        expect(colourViolations(option, theme, [...carriers, ...derived])).toEqual([])
      }
    })

    it.each(["light", "dark"] as const)("renders an SVG in %s", async (mode) => {
      const svg = await renderFixtureSvg(payload, mode)
      expect(svg.length).toBeGreaterThan(0)
      expect(svg.startsWith("<svg")).toBe(true)
      expect(svg.includes("<path") || svg.includes("<rect")).toBe(true)
    })
  })
})

describe("the overlay fixtures", () => {
  const find = (name: string) => {
    const payload = fixtures.find((f) => f.name === name)?.payload
    if (!payload) throw new Error(`no ${name} fixture`)
    return payload
  }
  const hasGroup = (graphic: unknown, id: string): boolean => {
    const walk = (value: unknown): boolean =>
      Array.isArray(value)
        ? value.some(walk)
        : typeof value === "object" && value !== null
          ? (value as { id?: unknown }).id === id || Object.values(value).some(walk)
          : false
    return walk(graphic)
  }

  it.each(["light", "dark"] as const)("draws the sankey return pipe in %s", async (mode) => {
    const payload = find("sankey.sankey.loop")
    if (payload.data.kind !== "sankey") throw new Error("not a sankey")
    const returns = payload.data.returns ?? []
    expect(returns.length).toBeGreaterThan(0)
    const { svg, graphic } = await renderFixture(payload, mode)
    expect(hasGroup(graphic, SANKEY_RETURNS_ID)).toBe(true)
    expect(svg).not.toContain("back to")
    for (const link of returns) expect(svg).toContain(formatQuantity(link.value, payload.unit))
  })

  it.each(["light", "dark"] as const)("draws the sector ellipses in %s", async (mode) => {
    const payload = find("conversion_graph.conversion_graph.sectors")
    if (payload.data.kind !== "graph") throw new Error("not a graph")
    const sectors = payload.data.sectors ?? []
    expect(sectors.length).toBeGreaterThanOrEqual(3)
    const { svg, graphic } = await renderFixture(payload, mode)
    expect(hasGroup(graphic, GRAPH_SECTORS_ID)).toBe(true)
    for (const sector of sectors) expect(svg).toContain(`>${sector.name}<`)
  })
})

describe("the compare bridge fixture", () => {
  it("compiles to a waterfall whose last bar is the second member's total", () => {
    const payload = fixtures.find(({ name }) => name === "compare.delta.bridge")?.payload
    if (!payload || payload.data.kind !== "table") throw new Error("no bridge fixture")
    const { columns, rows } = payload.data
    const value = columns.indexOf("value")
    const total = rows.reduce((sum, row) => sum + Number(row[value]), 0)
    const { option } = compileChart(payload, {
      width: 900,
      isDark: false,
      style: chartStyle(payload, false),
    })
    const series = (Array.isArray(option.series) ? option.series : []) as {
      name?: string
      data?: (number | null)[]
    }[]
    const ends = (series.find((item) => item.name === "_totals")?.data ?? []).filter(
      (v): v is number => v !== null,
    )
    expect(ends.at(-1)).toBeCloseTo(total, 3)
  })
})

describe("gallery categories", () => {
  const classed = fixtures.filter(
    ({ payload }) => payload.data.kind === "grid" && payload.data.categories,
  )

  it("holds a classed grid whose classes compile to one swatch piece each", () => {
    expect(classed.length).toBeGreaterThan(0)
    for (const { payload } of classed) {
      const data = payload.data
      if (data.kind !== "grid") throw new Error("not a grid")
      const { option } = compileChart(payload, {
        width: 900,
        isDark: false,
        style: chartStyle(payload, false),
      })
      const map = [option.visualMap].flat()[0] as { type: string; pieces: { label: string }[] }
      expect(map.type).toBe("piecewise")
      expect(map.pieces.map((piece) => piece.label)).toEqual(data.categories!.map((c) => c.label))
    }
  })
})

describe("houseViolations", () => {
  it("names the missing font and bar border of a stripped option", () => {
    const theme = chartTheme(false)
    const stripped: EChartsOption = {
      textStyle: { fontSize: 11 },
      series: [{ type: "bar" as const, data: [1] }],
    }
    const violations = houseViolations(stripped, theme)
    expect(violations).toEqual([
      expect.stringContaining("textStyle: font family"),
      expect.stringContaining("series[0]: unstacked bar border"),
    ])
  })

  it("names an absent root text style", () => {
    expect(houseViolations({ series: [] }, chartTheme(false))).toEqual([
      expect.stringContaining("no root text style"),
    ])
  })

  it("checks the font of treemap upper labels and end labels", () => {
    const option: EChartsOption = {
      textStyle: { fontFamily: CHART_FONT, fontSize: 12 },
      series: [{ type: "treemap" as const, upperLabel: { fontSize: 9 } }],
    }
    expect(houseViolations(option, chartTheme(false))).toEqual([
      expect.stringContaining("series[0].upperLabel: font size 9"),
    ])
  })

  it("names a class piece without a colour", () => {
    const option: EChartsOption = {
      textStyle: { fontFamily: CHART_FONT, fontSize: 12 },
      visualMap: { type: "piecewise", pieces: [{ value: 0, label: "Urban" }] },
      series: [],
    }
    expect(houseViolations(option, chartTheme(false))).toEqual([
      expect.stringContaining("class piece lacks a colour"),
    ])
  })

  it("treats an untyped x axis as a category axis", () => {
    const option: EChartsOption = {
      textStyle: { fontFamily: CHART_FONT, fontSize: 12 },
      xAxis: { splitLine: { show: true } },
      series: [],
    }
    expect(houseViolations(option, chartTheme(false)).join()).toContain(
      "category axis has a split line",
    )
  })
})

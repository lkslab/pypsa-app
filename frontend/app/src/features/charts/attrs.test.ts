import { describe, expect, it } from "vitest"
import { parseAttrs } from "@/lib/directive"
import { CHART_ATTRS, chartDirective, definitionFromAttrs } from "./attrs"

const line = (directive: string) => parseAttrs(directive.slice("::chart{".length, -1))

describe("definitionFromAttrs", () => {
  it("parses the backend's attr order", () => {
    const definition = {
      source: "statistics",
      form: "bar",
      query: { metric: "x" },
      networks: ["a.record"],
    }
    const directive = `::chart{source="statistics" form="bar" networks='["a.record"]' query='{"metric":"x"}' title="T" width="1/2"}`
    const parsed = definitionFromAttrs(line(directive))
    expect(parsed.definition).toEqual(definition)
    expect(parsed.problem).toBeNull()
    expect(parsed.frame).toMatchObject({ title: "T", width: "1/2", caption: null })
  })

  it("parses facet after query", () => {
    const definition = {
      source: "statistics",
      form: "bar",
      query: { metric: "x" },
      networks: ["a.record"],
      facet: "network",
    }
    const directive = `::chart{source="statistics" form="bar" networks='["a.record"]' query='{"metric":"x"}' facet="network" title="T"}`
    expect(definitionFromAttrs(line(directive)).definition).toEqual(definition)
    expect(CHART_ATTRS.indexOf("facet")).toBe(CHART_ATTRS.indexOf("query") + 1)
  })

  it("a node's facet attr reaches the definition, a null one is left off", () => {
    const { definition } = definitionFromAttrs({
      source: "statistics",
      form: "bar",
      networks: '["a"]',
      query: null,
      facet: "carrier",
    })
    expect(definition).toHaveProperty("facet", "carrier")
    expect(
      definitionFromAttrs({ source: "statistics", form: "bar", networks: '["a"]', facet: null })
        .definition,
    ).not.toHaveProperty("facet")
  })

  it("parses fold and marks after facet", () => {
    const directive = `::chart{source="statistics" form="duration_curve" networks='["a.record"]' query='{"metric":"x"}' facet="network" fold="3" marks='{"mean":true,"above":[100]}'}`
    expect(definitionFromAttrs(line(directive)).definition).toEqual({
      source: "statistics",
      form: "duration_curve",
      query: { metric: "x" },
      networks: ["a.record"],
      facet: "network",
      fold: 3,
      marks: { mean: true, above: [100] },
    })
    expect(CHART_ATTRS.indexOf("fold")).toBe(CHART_ATTRS.indexOf("facet") + 1)
    expect(CHART_ATTRS.indexOf("marks")).toBe(CHART_ATTRS.indexOf("fold") + 1)
  })

  it("leaves fold and marks off when absent and names bad ones", () => {
    const base = { source: "statistics", form: "bar", networks: '["a"]' }
    const { definition } = definitionFromAttrs({ ...base, fold: null, marks: null })
    expect(definition).not.toHaveProperty("fold")
    expect(definition).not.toHaveProperty("marks")
    expect(definitionFromAttrs({ ...base, fold: "x" }).problem).toBe("fold is not a number")
    expect(definitionFromAttrs({ ...base, marks: "{" }).problem).toBe("marks is not valid JSON")
    expect(definitionFromAttrs({ ...base, marks: "[1]" }).problem).toBe("marks is not an object")
  })

  it("parses style and echarts after marks and names bad ones", () => {
    const base = { source: "statistics", form: "bar", networks: '["a"]' }
    const { definition } = definitionFromAttrs({
      ...base,
      style: '{"legend":"right"}',
      echarts: '{"animation":false}',
    })
    expect(definition).toMatchObject({ style: { legend: "right" }, echarts: { animation: false } })
    expect(CHART_ATTRS.indexOf("style")).toBe(CHART_ATTRS.indexOf("marks") + 1)
    expect(CHART_ATTRS.indexOf("echarts")).toBe(CHART_ATTRS.indexOf("style") + 1)
    const bare = definitionFromAttrs({ ...base, style: null, echarts: null }).definition
    expect(bare).not.toHaveProperty("style")
    expect(bare).not.toHaveProperty("echarts")
    for (const key of ["style", "echarts"]) {
      expect(definitionFromAttrs({ ...base, [key]: "{" }).problem).toBe(`${key} is not valid JSON`)
      expect(definitionFromAttrs({ ...base, [key]: "[1]" }).problem).toBe(`${key} is not an object`)
    }
  })

  it("writes style and echarts compact and omits them when empty", () => {
    const def = {
      source: "statistics",
      form: "bar",
      query: {},
      networks: ["a"],
      style: { legend: "right" },
      echarts: { animation: false },
    } as unknown as Parameters<typeof chartDirective>[0]
    expect(chartDirective(def)).toBe(
      `::chart{source="statistics" form="bar" networks='["a"]' style='{"legend":"right"}' echarts='{"animation":false}'}`,
    )
    const empty = { ...def, style: {}, echarts: {} } as typeof def
    expect(chartDirective(empty)).toBe(`::chart{source="statistics" form="bar" networks='["a"]'}`)
  })

  it("parses a single-form source with its form and an empty query", () => {
    const directive = `::chart{source="sankey" form="sankey" networks='["a.record"]'}`
    expect(definitionFromAttrs(line(directive)).definition).toEqual({
      source: "sankey",
      form: "sankey",
      query: {},
      networks: ["a.record"],
    })
  })

  it("round-trips the attrs a node holds", () => {
    const attrs = {
      source: "statistics",
      form: "stacked_bar",
      networks: '["a.record","b.record"]',
      query: '{"metric":"supply","groupby":["carrier"]}',
      facet: "network",
      title: "T",
      subtitle: "S",
      caption: "C",
      credit: "Src",
      width: "1/2",
    }
    const { definition, frame } = definitionFromAttrs(attrs)
    expect(definition).toEqual({
      source: "statistics",
      form: "stacked_bar",
      networks: ["a.record", "b.record"],
      query: { metric: "supply", groupby: ["carrier"] },
      facet: "network",
    })
    expect(frame).toEqual({ title: "T", subtitle: "S", caption: "C", credit: "Src", width: "1/2" })
  })

  it("survives a path with } and a quote", () => {
    const directive = `::chart{source="statistics" form="bar" networks='["a}b\\'c.record"]'}`
    expect(definitionFromAttrs(line(directive)).definition).toHaveProperty("networks", [
      `a}b'c.record`,
    ])
  })

  it("round-trips a files directive", () => {
    const directive = `::chart{source="geometry" form="lines" files='["inputs/lines.geojson"]' query='{"geometry":"line"}' credit="Src"}`
    const parsed = definitionFromAttrs(line(directive))
    expect(parsed.problem).toBeNull()
    expect(parsed.definition).toEqual({
      source: "geometry",
      form: "lines",
      query: { geometry: "line" },
      files: ["inputs/lines.geojson"],
    })
    expect(parsed.definition).not.toHaveProperty("networks")
    expect(parsed.frame.credit).toBe("Src")
    expect(CHART_ATTRS.indexOf("files")).toBe(CHART_ATTRS.indexOf("networks") + 1)
  })

  it("refuses a directive with neither networks nor files, and a malformed files list", () => {
    expect(definitionFromAttrs({ source: "geometry", form: "lines" }).problem).toBe(
      "no networks or files",
    )
    expect(definitionFromAttrs({ source: "geometry", form: "lines", files: "x" }).problem).toBe(
      "files is not valid JSON",
    )
    expect(definitionFromAttrs({ source: "geometry", form: "lines", files: "[1]" }).problem).toBe(
      "files is not a list of paths",
    )
  })

  it("refuses a missing form", () => {
    const parsed = definitionFromAttrs({ source: "sankey", networks: '["a.record"]' })
    expect(parsed.definition).toBeNull()
    expect(parsed.problem).toBe("no form")
  })

  it("names what is wrong, keeping the frame", () => {
    expect(definitionFromAttrs({ networks: "[]" }).problem).toBe("no source")
    expect(definitionFromAttrs({ source: "statistics", form: "bar" }).problem).toBe(
      "no networks or files",
    )
    expect(
      definitionFromAttrs({ source: "statistics", form: "bar", networks: "not json" }).problem,
    ).toBe("networks is not valid JSON")
    expect(
      definitionFromAttrs({ source: "statistics", form: "bar", networks: "[1]" }).problem,
    ).toBe("networks is not a list of paths")
    expect(
      definitionFromAttrs({ source: "statistics", form: "bar", networks: "[]", query: "[" })
        .problem,
    ).toBe("query is not valid JSON")
    expect(
      definitionFromAttrs({ source: "statistics", form: "bar", networks: "[]", query: "[1]" })
        .problem,
    ).toBe("query is not an object")
    expect(definitionFromAttrs({ networks: "[]", title: "T" }).frame).toMatchObject({ title: "T" })
  })
})

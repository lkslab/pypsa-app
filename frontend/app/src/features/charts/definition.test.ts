import { describe, expect, it } from "vitest"
import { parseAttrs } from "@/lib/directive-attrs"
import { CHART_ATTRS, canonicalJSON, definitionKey, parseChartAttrs, parseChartDirective } from "./definition"

const line = (directive: string) => parseAttrs(directive.slice("::chart{".length, -1))

describe("parseChartAttrs", () => {
  it("parses the backend's attr order", () => {
    const definition = { source: "statistics", form: "bar", query: { metric: "x" }, networks: ["a.record"] }
    const directive = `::chart{source="statistics" form="bar" networks='["a.record"]' query='{"metric":"x"}' title="T" width="1/2"}`
    const parsed = parseChartAttrs(line(directive))
    expect(parsed.definition).toEqual(definition)
    expect(parsed.frame).toMatchObject({ title: "T", width: "1/2", caption: null })
  })

  it("keeps an explicitly empty frame field apart from a missing one", () => {
    const directive = `::chart{source="statistics" form="bar" networks='["a.record"]' query='{"metric":"x"}' title="" width=""}`
    expect(parseChartAttrs(line(directive)).frame).toMatchObject({ title: "", subtitle: null, width: null })
  })

  it("parses facet after query", () => {
    const definition = { source: "statistics", form: "bar", query: { metric: "x" }, networks: ["a.record"], facet: "network" }
    const directive = `::chart{source="statistics" form="bar" networks='["a.record"]' query='{"metric":"x"}' facet="network" title="T"}`
    expect(parseChartAttrs(line(directive)).definition).toEqual(definition)
    expect(CHART_ATTRS.indexOf("facet")).toBe(CHART_ATTRS.indexOf("query") + 1)
  })

  it("a node's facet attr reaches the definition", () => {
    const { definition } = parseChartAttrs({ source: "statistics", form: "bar", networks: '["a"]', query: null, facet: "carrier" })
    expect(definition?.facet).toBe("carrier")
    expect(parseChartAttrs({ source: "statistics", networks: '["a"]', facet: null }).definition).not.toHaveProperty("facet")
  })

  it("parses a special source without form and with an empty query", () => {
    const directive = `::chart{source="sankey" networks='["a.record"]'}`
    expect(parseChartAttrs(line(directive)).definition).toEqual({
      source: "sankey",
      form: null,
      query: {},
      networks: ["a.record"],
    })
  })

  it("survives a path with } and a quote", () => {
    const directive = `::chart{source="statistics" form="bar" networks='["a}b\\'c.record"]'}`
    expect(parseChartAttrs(line(directive)).definition?.networks).toEqual([`a}b'c.record`])
  })

  it("names what is wrong", () => {
    expect(parseChartAttrs({ networks: "[]" }).problem).toBe("no source")
    expect(parseChartAttrs({ source: "statistics" }).problem).toBe("no networks")
    expect(parseChartAttrs({ source: "statistics", networks: "[1]" }).problem).toBe("networks is not a list of paths")
    expect(parseChartAttrs({ source: "statistics", networks: "[]", query: "[" }).problem).toBe("query is not valid JSON")
  })

  it("lets an input source go without networks", () => {
    const parsed = parseChartAttrs({ source: "resource_map", query: '{"layer":"co2_storage","run":"demo"}' })
    expect(parsed.problem).toBeNull()
    expect(parsed.definition).toEqual({
      source: "resource_map",
      form: null,
      query: { layer: "co2_storage", run: "demo" },
      networks: [],
    })
  })

  it("lets a store-table input source go without networks, as a board sends it to the report", () => {
    const parsed = parseChartAttrs({ source: "industry_heat", query: '{"window":{"countries":["DE"]}}' })
    expect(parsed.problem).toBeNull()
    expect(parsed.definition?.networks).toEqual([])
  })
})

describe("canonicalJSON", () => {
  it("sorts keys at every depth", () => {
    expect(canonicalJSON({ b: 1, a: { d: 1, c: [{ z: 1, y: 2 }] } })).toBe('{"a":{"c":[{"y":2,"z":1}],"d":1},"b":1}')
  })
})

describe("Python parity", () => {
  it("unescapes any backslash pair like Python's _unescape", () => {
    expect(parseAttrs('title="a\\\\b\\nc\\qd"').title).toBe("a\\b\ncqd")
  })

  it("keys a chat special and a parsed special alike", () => {
    const chat = { source: "sankey", form: "sankey", query: {}, networks: ["a"] }
    const report = { source: "sankey", form: null, query: {}, networks: ["a"] }
    expect(definitionKey(chat)).toBe(definitionKey(report))
  })

  it("keys a null facet like a missing one", () => {
    const chat = { source: "statistics", form: "bar", query: {}, networks: ["a"], facet: null }
    const report = { source: "statistics", form: "bar", query: {}, networks: ["a"] }
    expect(definitionKey(chat)).toBe(definitionKey(report))
  })
})

describe("parseChartDirective", () => {
  it("parses a line and refuses junk and incomplete ones", () => {
    expect(parseChartDirective(`::chart{source="statistics" networks='["a"]'}`)).toMatchObject({ ok: true })
    expect(parseChartDirective("hello")).toEqual({ ok: false, problem: "not a ::chart{...} directive" })
    expect(parseChartDirective(`::chart{source="statistics"}`)).toEqual({ ok: false, problem: "no networks" })
  })
})

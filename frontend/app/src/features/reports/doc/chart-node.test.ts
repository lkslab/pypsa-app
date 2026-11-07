import { describe, expect, it } from "vitest"
import { chartAttrsFromLine, chartLine } from "./chart-node"

describe("chartAttrsFromLine", () => {
  it("parses one ::chart{...} line into its attrs", () => {
    expect(
      chartAttrsFromLine(
        `::chart{source="statistics" form="bar" networks='["a.record"]' query='{"metric":"x"}'}`,
      ),
    ).toEqual({
      source: "statistics",
      form: "bar",
      networks: '["a.record"]',
      query: '{"metric":"x"}',
    })
  })

  it("tolerates surrounding whitespace and keeps unknown attrs", () => {
    expect(
      chartAttrsFromLine(`  ::chart{source="sankey" form="sankey" networks='["a"]' legacy="x"}\n`),
    ).toEqual({
      source: "sankey",
      form: "sankey",
      networks: '["a"]',
      legacy: "x",
    })
  })

  it("refuses anything that is not a ::chart{...} line", () => {
    expect(chartAttrsFromLine("hello")).toBeNull()
    expect(chartAttrsFromLine("::chart")).toEqual({})
    expect(chartAttrsFromLine(`::plot{source="statistics"}`)).toBeNull()
    expect(chartAttrsFromLine(`text ::chart{source="statistics"}`)).toBeNull()
  })
})

describe("chartLine", () => {
  it("writes the attrs back as one quoted directive line", () => {
    const attrs = {
      source: "statistics",
      form: "bar",
      networks: '["a.record"]',
      query: '{"metric":"x"}',
      title: "T",
    }
    expect(chartLine(attrs)).toBe(
      `::chart{source="statistics" form="bar" networks='["a.record"]' query='{"metric":"x"}' title="T"}`,
    )
    expect(chartAttrsFromLine(chartLine(attrs))).toEqual(attrs)
  })

  it("writes a bare ::chart for no attrs", () => {
    expect(chartLine({})).toBe("::chart")
  })
})

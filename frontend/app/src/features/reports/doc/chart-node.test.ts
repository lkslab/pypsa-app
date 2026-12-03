import { describe, expect, it } from "vitest"
import { newReportEditor } from "./editor"
import { chartAttrsFromLine, chartLine, chartOrdinal } from "./chart-node"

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

describe("chartOrdinal", () => {
  it("counts chart nodes in document order, inside rows too", () => {
    const md = [
      '::chart{source="statistics" title="A"}',
      ':::row\n\n::chart{source="statistics" title="B"}\n\n::chart{source="statistics" title="C"}\n\n:::',
      '::chart{source="statistics" title="D"}',
    ].join("\n\n")
    const editor = newReportEditor({ content: md, editable: true })
    const found: [string, number][] = []
    editor.state.doc.descendants((node, pos) => {
      if (node.type.name === "chartDirective") {
        found.push([node.attrs.title as string, chartOrdinal(editor.state.doc, pos)])
      }
    })
    expect(found).toEqual([
      ["A", 1],
      ["B", 2],
      ["C", 3],
      ["D", 4],
    ])
  })

  it("counts line-anchored ::chart lines in code and opaque blocks, as the backend does", () => {
    const md = [
      '```\n::chart{source="statistics" title="fenced"}\n```',
      ':::unknown\n::chart{source="statistics" title="opaque"}\n:::',
      '::chart{source="statistics" title="A"}',
    ].join("\n\n")
    const editor = newReportEditor({ content: md, editable: true })
    const found: [string, number][] = []
    editor.state.doc.descendants((node, pos) => {
      if (node.type.name === "chartDirective") {
        found.push([node.attrs.title as string, chartOrdinal(editor.state.doc, pos)])
      }
    })
    expect(found).toEqual([["A", 3]])
  })
})

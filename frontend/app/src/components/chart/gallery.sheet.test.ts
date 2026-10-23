import { describe, expect, it } from "vitest"
import type { FigureSpec } from "./figure-spec"
import { docState, flatHtml, type GalleryDoc, groupByPlot, renderSvg, summaryTable, sweepHtml } from "./gallery.sheet"

const spec: FigureSpec = {
  version: 1,
  option: { xAxis: { type: "category", data: ["a"] }, yAxis: { type: "value" }, series: [{ type: "bar", name: "x", data: [1] }] },
  datasets: {},
}

const doc = (over: Partial<GalleryDoc>): GalleryDoc => ({
  case: "sankey",
  source: "sankey",
  form: "sankey",
  networks: [{ id: "n", name: "N" }],
  slug: "eur",
  profile: { solved: true, bus_count: 4 },
  spec,
  ...over,
})

const plot12 = { number: 12, name: "Storage dispatch and state of charge" }
const plot3 = { number: 3, name: "Emissions by source" }

describe("docState", () => {
  it("reads drawn, skipped or error, and a doc with none of them as an error", () => {
    expect(docState(doc({}))).toBe("drawn")
    expect(docState(doc({ spec: null, skipped: "unsolved" }))).toBe("skipped")
    expect(docState(doc({ spec: null, error: { type: "ChartRenderError", message: "no" } }))).toBe("error")
    expect(docState(doc({ spec: null }))).toBe("error")
  })
})

describe("groupByPlot", () => {
  it("orders numbered plots first and untagged cases alphabetically after, records by slug", () => {
    const groups = groupByPlot([
      doc({ case: "statistics-bar", source: "statistics", form: "bar" }),
      doc({ case: "12-storage-dispatch", plot: plot12, slug: "gb" }),
      doc({ case: "capacity-map" }),
      doc({ case: "12-storage-dispatch", plot: plot12, slug: "earth" }),
      doc({ case: "03-emissions", plot: plot3 }),
    ])
    expect(groups.map((g) => g.name)).toEqual(["Emissions by source", "Storage dispatch and state of charge", "capacity-map", "statistics-bar"])
    expect(groups[1].docs.map((d) => d.slug)).toEqual(["earth", "gb"])
  })
})

describe("sweepHtml", () => {
  const docs = [
    doc({ case: "12-storage-dispatch", plot: plot12, slug: "gb" }),
    doc({ case: "12-storage-dispatch", plot: plot12, slug: "earth", spec: null, skipped: "no storage carrier" }),
    doc({ case: "12-storage-dispatch", plot: plot12, slug: "eur", spec: null, error: { type: "ChartRenderError", message: "never operates" } }),
    doc({ case: "statistics-bar", source: "statistics", form: "bar", slug: "gb" }),
  ]
  const html = sweepHtml(docs)

  it("heads a numbered section with its counts and shows the three row states", () => {
    expect(html).toContain('<h2 id="plot-12">12 · Storage dispatch and state of charge <small>12-storage-dispatch · sankey / sankey</small> <span class="counts">1 drawn · 1 not applicable · 1 refused</span></h2>')
    expect(html).toContain('<div class="row" id="12-storage-dispatch--gb">')
    expect(html).toMatch(/<img src="12-storage-dispatch--gb-light\.svg\?v=[0-9a-z]+"/)
    expect(html).toContain('<p class="skip">not applicable: no storage carrier</p>')
    expect(html).toContain("<b>ChartRenderError</b> never operates")
    expect(html).toContain('<h2 id="case-statistics-bar">statistics-bar <small>statistics / bar</small>')
    expect(html.indexOf('id="plot-12"')).toBeLessThan(html.indexOf('id="case-statistics-bar"'))
  })

  it("lays out the plot × record matrix with a cell per pair linking to the row and the reason on hover", () => {
    const table = summaryTable(groupByPlot(docs))
    expect(table).toContain('<a href="#12-storage-dispatch--gb" class="ok" title="drawn">✓</a>')
    expect(table).toContain('<a href="#12-storage-dispatch--earth" class="skip" title="no storage carrier">–</a>')
    expect(table).toContain('<a href="#12-storage-dispatch--eur" class="err" title="ChartRenderError: never operates">✗</a>')
    expect(table).toContain('<a href="#plot-12">12 Storage dispatch and state of charge</a>')
    // the untagged case has no earth or eur row (two empty cells), plus the count row's corner
    expect(table.match(/<td><\/td>/g)?.length).toBe(3)
    expect(table).toContain("<th>drawn / n.a. / refused</th>")
  })

  it("keeps the flat gallery as it was for docs without a slug", () => {
    const flat = flatHtml([doc({ slug: null })])
    expect(flat).toContain("<h1>Chart gallery</h1>")
    expect(flat).toContain('<section><h2>sankey <small>sankey / sankey</small></h2>')
    expect(flat).not.toContain("matrix")
  })
})

describe("renderSvg", () => {
  it("draws a slider, a mark line and sampled series on two grids in both modes", () => {
    const points = Array.from({ length: 30 }, (_, i) => [`2013-01-${String(1 + (i % 28)).padStart(2, "0")}T0${i % 10}:00:00`, (i % 7) - 3])
    const option = {
      grid: [{ top: 36, height: 120 }, { top: 200, height: 120 }],
      xAxis: [{ type: "time", gridIndex: 0 }, { type: "time", gridIndex: 1 }],
      yAxis: [{ type: "value", name: "MW", gridIndex: 0 }, { type: "value", name: "MWh", gridIndex: 1 }],
      dataZoom: [{ type: "slider", xAxisIndex: [0, 1], bottom: 4, height: 24 }],
      series: [
        { type: "line", name: "battery", data: points, sampling: "average", markLine: { data: [{ yAxis: 2, name: "capacity" }] }, colorKey: { dimension: "carrier", value: "battery" } },
        { type: "line", name: "battery", data: points, sampling: "max", xAxisIndex: 1, yAxisIndex: 1, colorKey: { dimension: "carrier", value: "battery" } },
      ],
    }
    const twoPanel = doc({ case: "dispatch", source: "dispatch", form: "storage", spec: { version: 1, option, datasets: {}, height: 400 } as FigureSpec })
    const light = renderSvg(twoPanel, twoPanel.spec as FigureSpec, "light")
    const dark = renderSvg(twoPanel, twoPanel.spec as FigureSpec, "dark")
    expect(light).toContain("<svg")
    expect(light).toContain("capacity")
    expect(light).not.toBe(dark)
    expect(light).toContain('fill="#ffffff"')
    expect(dark).toContain('fill="#18181b"')
  })
})

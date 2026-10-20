import { describe, expect, it, vi } from "vitest"
import type { ECharts } from "echarts"
import { DETAIL_ZOOM, detailLabels, overlayGraphSectors, sectorElements, type SectorRegion, type SectorStyle } from "./graph-sectors"

const style: SectorStyle = {
  ink: "#1f2a36",
  surface: "#ffffff",
  fontFamily: "Plex",
  fontSize: 11,
  fontWeight: 500,
  fillOpacity: 0.09,
  strokeOpacity: 0.45,
}
const regions: SectorRegion[] = [
  { name: "Power", cx: 100, cy: 50, rx: 40, ry: 20, color: "#2563a6" },
  { name: "Other", cx: 300, cy: 50, rx: 10, ry: 10 },
]
// series coordinates doubled and shifted: what a fitted view does
const toPixel = (x: number, y: number): [number, number] => [x * 2 + 8, y * 2 + 8]

describe("sectorElements", () => {
  it("draws each region as an ellipse in its hue under the nodes, its name at the upper left", () => {
    const elements = sectorElements(regions, style, toPixel, "g")
    expect(elements.map((e) => e.type)).toEqual(["ellipse", "text", "ellipse", "text"])
    const [ellipse, label] = elements
    expect(ellipse).toMatchObject({
      id: "g-0",
      silent: true,
      z: -1,
      shape: { cx: 208, cy: 108, rx: 80, ry: 40 },
      style: { fill: "#2563a6", fillOpacity: 0.09, stroke: "#2563a6", strokeOpacity: 0.45, lineWidth: 1 },
    })
    expect(label).toMatchObject({
      id: "g-0-label",
      x: 208 - 80 * Math.SQRT1_2 - 3,
      y: 108 - 40 * Math.SQRT1_2 - 3,
      style: { text: "Power", fill: "#1f2a36", fontFamily: "Plex", fontSize: 11, fontWeight: 500, align: "right", verticalAlign: "bottom" },
    })
    // a region without a hue takes the ink
    expect(elements[2]).toMatchObject({ style: { fill: "#1f2a36" } })
  })

  it("skips a region the view cannot place", () => {
    const partial = (x: number, y: number): [number, number] | null => (x > 200 ? null : toPixel(x, y))
    expect(sectorElements(regions, style, partial, "g")).toHaveLength(2)
  })
})

interface FakeSeries {
  seriesIndex: number
  subType: string
  option: Record<string, unknown>
  coordinateSystem?: { getZoom?: () => number; getRoamTransform?: () => number[] }
}

function fakeChart(series: FakeSeries[]) {
  const calls: Record<string, unknown>[] = []
  const chart = {
    setOption: vi.fn((option: Record<string, unknown>) => {
      calls.push(option)
    }),
    convertToPixel: vi.fn((_finder: unknown, value: number[]) => toPixel(value[0], value[1])),
    getModel: () => ({
      getSeriesCount: () => series.length,
      getSeriesByIndex: (i: number) => series[i],
    }),
  }
  return { chart: chart as unknown as ECharts, calls }
}

describe("overlayGraphSectors", () => {
  it("is a no-op without a graph that carries sectors", () => {
    const { chart, calls } = fakeChart([{ seriesIndex: 0, subType: "graph", option: {} }])
    overlayGraphSectors(chart)
    expect(calls).toEqual([])
  })

  it("converts each ellipse through the series' view and sets one graphic group, restyled by the series", () => {
    const { chart, calls } = fakeChart([
      { seriesIndex: 0, subType: "sankey", option: { sectors: regions } },
      {
        seriesIndex: 1,
        subType: "graph",
        option: { sectors: [...regions, { name: "broken", cx: "x" }], sectorStyle: { fillOpacity: 0.2, fontSize: 13 } },
      },
    ])
    overlayGraphSectors(chart)
    expect(calls).toHaveLength(1)
    const [group] = (calls[0].graphic as { id: string; children: Record<string, unknown>[] }[])
    expect(group.id).toBe("graph-sectors")
    expect(group.children.map((c) => c.id)).toEqual(["graph-sectors-1-0", "graph-sectors-1-0-label", "graph-sectors-1-1", "graph-sectors-1-1-label"])
    expect(group.children[0]).toMatchObject({ shape: { cx: 208, cy: 108, rx: 80, ry: 40 }, style: { fillOpacity: 0.2 } })
    expect(group.children[1]).toMatchObject({ style: { fontSize: 13 } })
  })
})

describe("detailLabels", () => {
  it("shows a dense graph's component labels past the detail zoom and hides them below it", () => {
    const series: FakeSeries = {
      seriesIndex: 0,
      subType: "graph",
      option: { sectors: [], detailLabels: true, label: { show: false } },
      coordinateSystem: { getZoom: () => DETAIL_ZOOM },
    }
    const { chart, calls } = fakeChart([series])
    detailLabels(chart)
    expect(calls).toEqual([{ series: [{ seriesIndex: 0, label: { show: true } }] }])
    series.option.label = { show: true }
    detailLabels(chart)
    expect(calls).toHaveLength(1)
    series.coordinateSystem = { getZoom: () => 1 }
    detailLabels(chart)
    expect(calls[1]).toEqual({ series: [{ seriesIndex: 0, label: { show: false } }] })
    // the newer view keeps the zoom in its roam transform's first entry
    series.option.label = { show: false }
    series.coordinateSystem = { getRoamTransform: () => [DETAIL_ZOOM, 0, 0, DETAIL_ZOOM, 10, -4] }
    detailLabels(chart)
    expect(calls[2]).toEqual({ series: [{ seriesIndex: 0, label: { show: true } }] })
  })

  it("leaves a graph that keeps its labels at rest alone", () => {
    const { chart, calls } = fakeChart([
      { seriesIndex: 0, subType: "graph", option: { sectors: [] }, coordinateSystem: { getZoom: () => 3 } },
    ])
    detailLabels(chart)
    expect(calls).toEqual([])
  })
})

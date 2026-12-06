import { describe, expect, it, vi } from "vitest"
import { compileChart } from "./index"
import { markGeometry } from "./duration-marks"
import type { ReferenceLine } from "./types"
import { renderFixtureSvg } from "../gallery/ssr"
import { compileOptions, fixture, seriesOf } from "./test-fixtures"

// Renders with the real library through the SVG/SSR renderer, which needs no canvas.
vi.unmock("echarts")

interface Line {
  yAxis: number
  lineStyle: { type: string }
  label: { formatter: string }
}
interface Point {
  coord: number[]
  label: {
    formatter: string
    align: string
    verticalAlign: string
    offset: number[]
  }
}

const lines = (value: ReferenceLine["value"][], share?: "above" | "below"): ReferenceLine[] =>
  value.map((v) => ({
    value: v,
    axis: "primary",
    orientation: "horizontal",
    ...(share && { share }),
  }))

const curve = {
  name: "AC",
  values: [1500, 1400, 1000, 0.3, 0.2, 0.1, 0.1, 0.1, 0.1, 0.1],
}

describe("markGeometry", () => {
  const geometry = markGeometry(
    [curve],
    [...lines(["mean"]), ...lines([100], "above"), ...lines([10], "below")],
  )

  it("puts the mean at the arithmetic mean", () => {
    const expected = curve.values.reduce((a, b) => a + b, 0) / curve.values.length
    expect(geometry.means).toEqual([{ name: "AC", y: expected }])
  })

  it("crosses at the share above and labels the shares", () => {
    const [above, below] = geometry.thresholds
    expect(above.labels[0].x).toBe(30)
    expect(above.labels[0].text).toBe(">100: 30 %")
    expect(below.labels[0].x).toBe(30)
    expect(below.labels[0].text).toBe("<10: 70 %")
  })

  it("draws no line for a threshold outside the range but still labels the edge", () => {
    const out = markGeometry(
      [curve],
      [...lines([5000], "above"), ...lines([0], "below")],
    ).thresholds
    expect(out.map((t) => t.line)).toEqual([false, false])
    expect(out[0].y).toBe(1500)
    expect(out[0].labels[0]).toMatchObject({ x: 0, text: ">5,000: 0 %" })
    expect(out[1].y).toBe(0.1)
    expect(out[1].labels[0]).toMatchObject({ x: 100, text: "<0: 0 %" })
  })

  it("draws nothing for absent marks", () => {
    expect(markGeometry([curve], [])).toEqual({ means: [], thresholds: [] })
  })
})

describe("duration curve marks", () => {
  it("draws a dashed mean with its value and unit, and the threshold lines and labels", () => {
    const payload = fixture("statistics.duration_curve.marks")
    const { option } = compileChart(payload, compileOptions(payload, false))
    const [entry, holder] = seriesOf(option)
    if (entry.type !== "line" || holder.type !== "line") throw new Error("expected line series")
    const lines = (entry.markLine as { data: Line[] }).data
    expect(lines).toHaveLength(1)
    expect(lines[0].lineStyle.type).toBe("dashed")
    expect(lines[0].label.formatter).toContain("currency")
    // Thresholds sit on their own series, so hiding a curve keeps them.
    expect(holder.name).toBeUndefined()
    expect((holder.markLine as { data: Line[] }).data.map((l) => l.yAxis)).toEqual([100, 10])
    const points = (entry.markPoint as { data: Point[] }).data
    expect(points.map((p) => p.label.formatter)).toEqual([">100: 40 %", "<10: 60 %"])
    // One sample past the crossing, so the steep drop stays clear of the text.
    expect(points[0].coord[0]).toBe(50)
    // Right of the crossing and above its line, so neither line strikes the text.
    for (const p of points) {
      expect(p.label).toMatchObject({ align: "left", verticalAlign: "bottom" })
      expect(p.label.offset[0]).toBeGreaterThan(0)
      expect(p.label.offset[1]).toBeLessThan(0)
    }
  })

  it("renders the threshold labels and the mean label into the SVG", async () => {
    const payload = fixture("statistics.duration_curve.marks")
    for (const mode of ["light", "dark"] as const) {
      const svg = await renderFixtureSvg(payload, mode)
      expect(svg).toContain("&gt;100: 40 %")
      expect(svg).toContain("&lt;10: 60 %")
      expect(svg).toContain("currency")
    }
  })

  it("draws no marks without them", () => {
    const payload = fixture("statistics.duration_curve")
    const { option } = compileChart(payload, compileOptions(payload, false))
    for (const entry of seriesOf(option)) {
      expect(entry.markLine).toBeUndefined()
      expect(entry.markPoint).toBeUndefined()
    }
  })
})

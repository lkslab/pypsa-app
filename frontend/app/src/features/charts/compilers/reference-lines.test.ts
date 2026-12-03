import { describe, expect, it } from "vitest"
import { compileChart } from "./index"
import { compileOptions, seriesOf, tableFixture } from "./test-fixtures"
import type { ReferenceLine, TablePayload } from "./types"

interface Mark {
  xAxis?: number | string
  yAxis?: number
  lineStyle: { type: string }
  label: { formatter: string }
}

const horizontal: ReferenceLine = {
  value: 50,
  axis: "primary",
  orientation: "horizontal",
  label: "limit",
}
const vertical = (value: string | number, label?: string): ReferenceLine => ({
  value,
  axis: "primary",
  orientation: "vertical",
  ...(label && { label }),
})

function withLines(payload: TablePayload, lines: ReferenceLine[]): TablePayload {
  return {
    ...payload,
    data: {
      ...payload.data,
      encoding: { ...payload.data.encoding, reference_lines: lines },
    },
  }
}

/** Every dashed reference mark the series of a compiled payload carry. */
function marksOf(payload: TablePayload): Mark[] {
  const { option } = compileChart(payload, compileOptions(payload, false))
  return seriesOf(option).flatMap((entry) =>
    ((entry.markLine as { data?: Mark[] } | undefined)?.data ?? []).filter(
      (mark) => mark.lineStyle.type === "dashed",
    ),
  )
}

describe("reference lines on bars", () => {
  const base = tableFixture("statistics.bar")
  const categories = base.data.rows.map((row) => String(row[0]))

  it("draws a horizontal and a vertical line on a vertical bar chart", () => {
    const payload = withLines(base, [horizontal, vertical(categories[0], "home")])
    const marks = marksOf(payload)
    expect(marks.find((m) => m.yAxis === 50)?.label.formatter).toBe("limit")
    expect(marks.find((m) => m.xAxis === categories[0])?.label.formatter).toBe("home")
  })

  it("swaps the mark axes on horizontal bars, so the value stays the value axis", () => {
    const rows = Array.from({ length: 30 }, (_, i): [string, number] => [`carrier ${i}`, i + 1])
    const wide = withLines({ ...base, data: { ...base.data, rows } }, [
      horizontal,
      vertical("carrier 3"),
    ])
    const marks = marksOf(wide)
    expect(marks.find((m) => m.xAxis === 50)).toBeDefined()
    expect(marks.find((m) => (m.yAxis as unknown) === "carrier 3")).toBeDefined()
  })
})

describe("reference lines on lines", () => {
  it("draws a vertical ISO time line", () => {
    const iso = "2015-01-01T02:00:00"
    const payload = withLines(tableFixture("attribute.line"), [vertical(iso, "event")])
    const marks = marksOf(payload)
    expect(marks).toHaveLength(1)
    expect(marks[0].xAxis).toBe(iso)
    expect(marks[0].label.formatter).toBe("event")
  })
})

describe("reference lines on facets", () => {
  it("draws the line in every panel", () => {
    const payload = withLines(tableFixture("statistics.stacked_bar.facet"), [horizontal])
    expect(marksOf(payload).filter((m) => m.yAxis === 50)).toHaveLength(2)
  })
})

describe("reference lines on a duration curve", () => {
  it("draws a numeric line without share as a dashed mark", () => {
    const payload = withLines(tableFixture("statistics.duration_curve"), [horizontal])
    expect(marksOf(payload).filter((m) => m.yAxis === 50)).toHaveLength(1)
  })
})

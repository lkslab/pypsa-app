import { render, screen } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { MapLegend } from "./legend"

const entries = [
  { carrier: "wind", name: "Wind", color: "#111111", hidden: false },
  { carrier: "solar", name: "Solar", color: "#222222", hidden: true },
]

const references = {
  circles: [
    { value: 900, radiusPx: 36 },
    { value: 200, radiusPx: 18 },
  ],
  line: { value: 500, widthPx: 8 },
}

describe("MapLegend", () => {
  it("renders title, unit and entry names", () => {
    render(
      <MapLegend
        title="Optimal capacity"
        unit="MW"
        entries={entries}
        onToggle={vi.fn()}
        references={references}
        split={false}
      />,
    )
    expect(screen.getByText("Optimal capacity")).toBeInTheDocument()
    expect(screen.getByText("MW")).toBeInTheDocument()
    expect(screen.getByText("Wind")).toBeInTheDocument()
    expect(screen.getByText("Solar")).toBeInTheDocument()
  })

  it("fires onToggle with the carrier when a row is clicked", () => {
    const onToggle = vi.fn()
    render(<MapLegend title="t" unit="MW" entries={entries} onToggle={onToggle} references={references} split={false} />)
    screen.getByText("Wind").closest("button")!.click()
    expect(onToggle).toHaveBeenCalledWith("wind")
  })

  it("dims a hidden entry", () => {
    render(<MapLegend title="t" unit="MW" entries={entries} onToggle={vi.fn()} references={references} split={false} />)
    const windButton = screen.getByText("Wind").closest("button")!
    const solarButton = screen.getByText("Solar").closest("button")!
    expect(solarButton.className).not.toBe(windButton.className)
  })

  it("renders reference circles at the given radii, larger value gets larger radius", () => {
    const { container } = render(
      <MapLegend title="t" unit="MW" entries={entries} onToggle={vi.fn()} references={references} split={false} />,
    )
    const circles = container.querySelectorAll("circle")
    expect(circles).toHaveLength(2)
    const radii = Array.from(circles).map((c) => Number(c.getAttribute("r")))
    expect(radii).toEqual([36, 18])
    expect(radii[0]).toBeGreaterThan(radii[1])
    expect(screen.getByText("900 MW")).toBeInTheDocument()
    expect(screen.getByText("200 MW")).toBeInTheDocument()
  })

  it("renders the reference line at its width when present", () => {
    const { container } = render(
      <MapLegend title="t" unit="MW" entries={entries} onToggle={vi.fn()} references={references} split={false} />,
    )
    const line = container.querySelector("line")
    expect(line).not.toBeNull()
    expect(line!.getAttribute("stroke-width")).toBe("8")
    expect(screen.getByText("500 MW")).toBeInTheDocument()
  })

  it("formats the reference line with lineUnit when it differs from the circle unit", () => {
    render(
      <MapLegend
        title="t"
        unit="MW"
        lineUnit="currency"
        entries={entries}
        onToggle={vi.fn()}
        references={references}
        split={false}
      />,
    )
    // Circles keep the bus unit (MW formatting).
    expect(screen.getByText("900 MW")).toBeInTheDocument()
    expect(screen.getByText("200 MW")).toBeInTheDocument()
    // The line uses lineUnit (currency formatting drops the "MW" suffix).
    expect(screen.queryByText("500 MW")).not.toBeInTheDocument()
    expect(screen.getByText("500")).toBeInTheDocument()
  })

  it("falls back to unit for the line when lineUnit is not given", () => {
    render(<MapLegend title="t" unit="MW" entries={entries} onToggle={vi.fn()} references={references} split={false} />)
    expect(screen.getByText("500 MW")).toBeInTheDocument()
  })

  it("renders no line when references.line is null", () => {
    const { container } = render(
      <MapLegend
        title="t"
        unit="MW"
        entries={entries}
        onToggle={vi.fn()}
        references={{ circles: [], line: null }}
        split={false}
      />,
    )
    expect(container.querySelector("line")).toBeNull()
  })

  it("renders nothing when entries is empty", () => {
    const { container } = render(
      <MapLegend title="t" unit="MW" entries={[]} onToggle={vi.fn()} references={references} split={false} />,
    )
    expect(container.firstChild).toBeNull()
  })

  it("split false renders circles, not paths, for the size references", () => {
    const { container } = render(
      <MapLegend title="t" unit="MW" entries={entries} onToggle={vi.fn()} references={references} split={false} />,
    )
    expect(container.querySelectorAll("circle")).toHaveLength(2)
    expect(container.querySelectorAll("path")).toHaveLength(0)
  })

  it("split true renders upper semicircle paths instead of circles, at the same radii", () => {
    const { container } = render(
      <MapLegend title="t" unit="MW" entries={entries} onToggle={vi.fn()} references={references} split />,
    )
    expect(container.querySelectorAll("circle")).toHaveLength(0)
    const paths = container.querySelectorAll("path")
    expect(paths).toHaveLength(2)
    // Each arc spans from 3 o'clock to 9 o'clock at its reference radius,
    // matching halfWedgeAngles's upper-half convention in glyphs.ts.
    expect(paths[0].getAttribute("d")).toBe("M 0 36 A 36 36 0 0 1 72 36")
    expect(paths[1].getAttribute("d")).toBe("M 18 36 A 18 18 0 0 1 54 36")
    expect(screen.getByText("900 MW")).toBeInTheDocument()
    expect(screen.getByText("200 MW")).toBeInTheDocument()
  })

  it("split true keeps the line reference unchanged", () => {
    const { container } = render(
      <MapLegend title="t" unit="MW" entries={entries} onToggle={vi.fn()} references={references} split />,
    )
    const line = container.querySelector("line")
    expect(line).not.toBeNull()
    expect(line!.getAttribute("stroke-width")).toBe("8")
    expect(screen.getByText("500 MW")).toBeInTheDocument()
  })
})

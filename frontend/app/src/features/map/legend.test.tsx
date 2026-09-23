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

function renderLegend(overrides: Partial<Parameters<typeof MapLegend>[0]> = {}) {
  return render(
    <MapLegend
      title="t"
      unit="MW"
      entries={entries}
      onToggle={vi.fn()}
      references={references}
      split={false}
      maxRadiusPx={36}
      colorbars={[]}
      {...overrides}
    />,
  )
}

describe("MapLegend", () => {
  it("renders title, unit and entry names", () => {
    renderLegend({ title: "Optimal capacity" })
    expect(screen.getByText("Optimal capacity")).toBeInTheDocument()
    expect(screen.getByText("MW")).toBeInTheDocument()
    expect(screen.getByText("Wind")).toBeInTheDocument()
    expect(screen.getByText("Solar")).toBeInTheDocument()
  })

  it("fires onToggle with the carrier when a row is clicked", () => {
    const onToggle = vi.fn()
    renderLegend({ onToggle })
    screen.getByText("Wind").closest("button")!.click()
    expect(onToggle).toHaveBeenCalledWith("wind")
  })

  it("dims a hidden entry", () => {
    renderLegend()
    const windButton = screen.getByText("Wind").closest("button")!
    const solarButton = screen.getByText("Solar").closest("button")!
    expect(solarButton.className).not.toBe(windButton.className)
  })

  it("nests both reference circles bottom-aligned in one cell", () => {
    const { container } = renderLegend()
    const circles = container.querySelectorAll("circle")
    expect(circles).toHaveLength(2)
    const svgs = new Set(Array.from(circles).map((c) => c.closest("svg")))
    expect(svgs.size).toBe(1)
    const radii = Array.from(circles).map((c) => Number(c.getAttribute("r")))
    expect(radii).toEqual([36, 18])
    // Bottom-aligned on the shared baseline at y = 79: cy = baseline - r.
    const centers = Array.from(circles).map((c) => Number(c.getAttribute("cy")))
    expect(centers).toEqual([43, 61])
    expect(screen.getByText("900 MW")).toBeInTheDocument()
    expect(screen.getByText("200 MW")).toBeInTheDocument()
  })

  it("keeps the cell height fixed by maxRadiusPx when the drawn radii shrink", () => {
    const small = {
      circles: [
        { value: 500, radiusPx: 20 },
        { value: 100, radiusPx: 10 },
      ],
      line: null,
    }
    const big = renderLegend()
    const bigSvg = big.container.querySelector("circle")!.closest("svg")!
    const bigHeight = bigSvg.getAttribute("height")
    big.unmount()
    const { container } = renderLegend({ references: small })
    const smallSvg = container.querySelector("circle")!.closest("svg")!
    expect(smallSvg.getAttribute("height")).toBe(bigHeight)
  })

  it("renders the reference line at its width when present", () => {
    const { container } = renderLegend()
    const line = container.querySelector("svg[data-slot=line-reference] line")
    expect(line).not.toBeNull()
    expect(line!.getAttribute("stroke-width")).toBe("8")
    expect(screen.getByText("500 MW")).toBeInTheDocument()
  })

  it("formats the reference line with lineUnit when it differs from the circle unit", () => {
    renderLegend({ lineUnit: "currency" })
    // Circles keep the bus unit (MW formatting).
    expect(screen.getByText("900 MW")).toBeInTheDocument()
    expect(screen.getByText("200 MW")).toBeInTheDocument()
    // The line uses lineUnit (currency formatting drops the "MW" suffix).
    expect(screen.queryByText("500 MW")).not.toBeInTheDocument()
    expect(screen.getByText("500")).toBeInTheDocument()
  })

  it("falls back to unit for the line when lineUnit is not given", () => {
    renderLegend()
    expect(screen.getByText("500 MW")).toBeInTheDocument()
  })

  it("renders no line when references.line is null", () => {
    const { container } = renderLegend({ references: { circles: references.circles, line: null } })
    expect(container.querySelector("svg[data-slot=line-reference]")).toBeNull()
  })

  it("renders no card content when nothing is encoded (no entries, no references)", () => {
    const { container } = renderLegend({ entries: [], references: { circles: [], line: null } })
    expect(container.firstChild).toBeNull()
  })

  it("keeps a circle reference visible even with no carrier entries (mono size)", () => {
    const { container } = renderLegend({ entries: [] })
    expect(container.firstChild).not.toBeNull()
    expect(container.querySelectorAll("circle")).toHaveLength(2)
  })

  it("caps entries at 12 and renders a muted, non-interactive +N more row for the rest", () => {
    const many = Array.from({ length: 13 }, (_, i) => ({
      carrier: `c${i}`,
      name: `Carrier ${i}`,
      color: "#000000",
      hidden: false,
    }))
    renderLegend({ entries: many })
    expect(screen.getByText("Carrier 0")).toBeInTheDocument()
    expect(screen.getByText("Carrier 11")).toBeInTheDocument()
    expect(screen.queryByText("Carrier 12")).not.toBeInTheDocument()
    expect(screen.getByText("+1 more")).toBeInTheDocument()
    expect(screen.getByText("+1 more").closest("button")).toBeNull()
  })

  it("keeps visible entries interactive when the list is capped", () => {
    const many = Array.from({ length: 13 }, (_, i) => ({
      carrier: `c${i}`,
      name: `Carrier ${i}`,
      color: "#000000",
      hidden: false,
    }))
    const onToggle = vi.fn()
    renderLegend({ entries: many, onToggle })
    screen.getByText("Carrier 0").closest("button")!.click()
    expect(onToggle).toHaveBeenCalledWith("c0")
  })

  it("split false renders circles, not paths, for the size references", () => {
    const { container } = renderLegend()
    expect(container.querySelectorAll("circle")).toHaveLength(2)
    expect(container.querySelectorAll("path")).toHaveLength(0)
  })

  it("split true renders nested upper semicircles sitting on the baseline", () => {
    const { container } = renderLegend({ split: true })
    expect(container.querySelectorAll("circle")).toHaveLength(0)
    const paths = container.querySelectorAll("path")
    expect(paths).toHaveLength(2)
    // Each arc spans flat-side-down on the baseline at y = 43, matching
    // halfWedgeAngles's upper-half convention in glyphs.ts.
    expect(paths[0].getAttribute("d")).toBe("M 1 43 A 36 36 0 0 1 73 43")
    expect(paths[1].getAttribute("d")).toBe("M 19 43 A 18 18 0 0 1 55 43")
    expect(screen.getByText("900 MW")).toBeInTheDocument()
    expect(screen.getByText("200 MW")).toBeInTheDocument()
  })

  it("split true keeps the line reference unchanged", () => {
    const { container } = renderLegend({ split: true })
    const line = container.querySelector("svg[data-slot=line-reference] line")
    expect(line).not.toBeNull()
    expect(line!.getAttribute("stroke-width")).toBe("8")
    expect(screen.getByText("500 MW")).toBeInTheDocument()
  })

  it("renders a single colorbar with label, gradient style and formatted min/max", () => {
    const { container } = renderLegend({
      entries: [],
      references: { circles: [], line: null },
      colorbars: [
        { label: "Capacity", unit: "MW", min: 0, max: 100, gradient: "linear-gradient(to right, rgb(0,0,0), rgb(255,255,255))" },
      ],
    })
    expect(screen.getByText("Capacity")).toBeInTheDocument()
    const bar = container.querySelector("[data-slot=colorbar-gradient]") as HTMLElement
    expect(bar).not.toBeNull()
    expect(bar.style.background).toBe("linear-gradient(to right, rgb(0, 0, 0), rgb(255, 255, 255))")
    expect(screen.getByText("0 MW")).toBeInTheDocument()
    expect(screen.getByText("100 MW")).toBeInTheDocument()
  })

  it("renders two colorbars in array order", () => {
    renderLegend({
      entries: [],
      references: { circles: [], line: null },
      colorbars: [
        { label: "Capacity", unit: "MW", min: 0, max: 100, gradient: "linear-gradient(to right, red, blue)" },
        { label: "Price", unit: "currency", min: 1, max: 2, gradient: "linear-gradient(to right, green, yellow)" },
      ],
    })
    const labels = screen.getAllByText(/Capacity|Price/).map((el) => el.textContent)
    expect(labels).toEqual(["Capacity", "Price"])
  })

  it("renders no colorbar and returns null when entries, references and colorbars are all empty", () => {
    const { container } = renderLegend({
      entries: [],
      references: { circles: [], line: null },
      colorbars: [],
    })
    expect(container.firstChild).toBeNull()
  })

  it("formats colorbar min/max with unit-aware scaling", () => {
    renderLegend({
      entries: [],
      references: { circles: [], line: null },
      colorbars: [
        { label: "Capacity", unit: "MW", min: 0, max: 12500, gradient: "linear-gradient(to right, red, blue)" },
      ],
    })
    expect(screen.getByText("12.5 GW")).toBeInTheDocument()
  })
})
